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

log = logging.getLogger("support.chat")
router = APIRouter(tags=["chat"])


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest):
    # History is read BEFORE the user turn is appended, so the graph receives the
    # prior context exactly once (the current message is added by the graph itself).
    history = await MEMORY.history(req.session_id)
    await MEMORY.append(req.session_id, "user", req.message)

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
                await MEMORY.append(req.session_id, "assistant", final.get("answer", ""))
                TRACES.record(req.session_id, {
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
                })
            yield {"event": "done", "data": "{}"}

    return EventSourceResponse(event_gen())
