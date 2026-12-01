"""Streaming chat endpoint. Runs the LangGraph agent and streams every UI event
(prompt, retrieval, step status, tool.start/end, answer tokens, final) as SSE.
Persists the turn to session memory and the observability trace store.

The route owns no agent logic — it is a pure adapter from the graph's event queue to
Server-Sent Events, which is what lets voice reuse the identical brain."""
from __future__ import annotations
import json
import logging

from fastapi import APIRouter
from sse_starlette.sse import EventSourceResponse

from app.schemas import ChatRequest
from app.agent.graph import stream_run
from app.memory import MEMORY
from app.observability import TRACES
from app.persistence import get_persistence

log = logging.getLogger("support.chat")
router = APIRouter(tags=["chat"])


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    # History is read BEFORE the user turn is appended, so the graph receives the
    # prior context exactly once (the current message is added by the graph itself).
    history = await MEMORY.history(req.session_id)
    await MEMORY.append(req.session_id, "user", req.message)
    db = get_persistence()
    try:
        await db.record_message(req.session_id, "user", req.message, "chat")
    except Exception as e:  # noqa: BLE001 - see the note in the finally block below
        log.warning("persisting user message failed: %s", e)

    async def event_gen():
        final = None
        try:
            async for event in stream_run(req.session_id, req.message, history):
                if event.get("type") == "final":
                    final = event
                yield {"event": event.get("type", "message"), "data": json.dumps(event)}
        except Exception as e:  # noqa: BLE001 - never leave the client on a dead socket
            log.exception("chat stream failed")
            yield {"event": "error",
                   "data": json.dumps({"type": "error", "error": f"{type(e).__name__}: {e}"[:300],
                                       "recoverable": False})}
        finally:
            if final:
                answer = final.get("answer", "")
                await MEMORY.append(req.session_id, "assistant", answer)
                trace = {
                    "message": req.message,
                    "answer": final.get("answer", ""),
                    "grounded": final.get("grounded", False),
                    "max_score": final.get("max_score", 0.0),
                    "escalated": final.get("escalated", False),
                    "degraded": final.get("degraded", False),
                    "degraded_reason": final.get("degraded_reason"),
                    "tool_events": final.get("tool_events", []),
                    "prompt_traces": final.get("prompt_traces", []),
                    "citations": final.get("citations", []),
                    "latency_ms": final.get("latency_ms", 0),
                    "usage": final.get("usage", {}),
                    "ticket_ref": final.get("ticket_ref"),
                }
                TRACES.record(req.session_id, trace)
                # Durable copy. Wrapped because a persistence outage must not turn a
                # successful answer into a failed request — the customer already has
                # their reply; losing the audit row is the lesser harm, and it is
                # logged so it is not silent.
                try:
                    await db.record_message(req.session_id, "assistant", answer, "chat")
                    await db.record_trace(req.session_id, trace, "chat")
                except Exception as e:  # noqa: BLE001
                    log.warning("persisting chat turn failed: %s", e)
            yield {"event": "done", "data": "{}"}

    return EventSourceResponse(event_gen())
