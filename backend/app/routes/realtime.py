"""Realtime voice endpoints.

Design: the browser talks WebRTC directly to OpenAI Realtime, because routing audio
through our own server would add a hop of latency to every packet for no benefit. The
API key never leaves the backend — `/realtime/session` mints a short-lived ephemeral
token (`ek_...`) instead.

The voice session is configured with the SAME tool registry as chat (plus a policy
search tool, since voice has no retrieve node in front of it), and is seeded with the
chat transcript. `/agent/tool` executes tools against the shared registry and
`/realtime/turn` writes voice turns back into the same session memory — so a
conversation started by typing continues by talking and back. One brain, two
interfaces.

API note: this targets the GA Realtime API (`POST /v1/realtime/client_secrets`, model
`gpt-realtime`). The older `/v1/realtime/sessions` endpoint now 404s."""
from __future__ import annotations
import logging
import time

import httpx
from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.schemas import (ToolCallRequest, RealtimeSessionRequest,
                         RealtimeSessionResponse, RealtimeTranscriptRequest,
                         RealtimeTraceRequest)
from app.agent.tools import TOOLS, TOOL_SPECS, SESSION_AWARE, ToolError, ToolUnavailable
from app.agent.graph import SYSTEM_PROMPT
from app.llm import estimate_realtime_cost
from app.rag.store import get_store
from app.memory import MEMORY
from app.observability import TRACES
from app.persistence import get_persistence

log = logging.getLogger("support.realtime")

settings = get_settings()
router = APIRouter(tags=["realtime"])

CLIENT_SECRETS_URL = "https://api.openai.com/v1/realtime/client_secrets"
# Bound what we echo back to the browser; the drawer shows a preview, not a blob.
PROMPT_PREVIEW_CHARS = 2000

# Realtime wants flat function specs ({type, name, description, parameters}); Chat
# Completions nests them under "function". Same capabilities, two serialisations.
_SEARCH_SPEC = {
    "type": "function",
    "name": "search_support_policies",
    "description": ("Search Northwind's support policies to ground an answer. Call this "
                    "BEFORE answering any policy question. If the top score is below the "
                    "grounding threshold, say you don't know and escalate."),
    "parameters": {"type": "object",
                   "properties": {"query": {"type": "string"}},
                   "required": ["query"]},
}
VOICE_TOOLS = [_SEARCH_SPEC] + [{"type": "function", **t} for t in TOOL_SPECS]

# Domain hint for the speech-to-text decoder. Short on purpose: a long prompt biases
# the transcript toward the prompt's own wording.
TRANSCRIBE_PROMPT = (
    "Customer support call. The caller may spell out an email address letter by letter, "
    "e.g. 'ben at brightlabs dot io', 'ava at acme dot com', 'cleo at fringe dot dev'. "
    "They may read a four-digit verification token such as 1190 or 4821, and dollar "
    "amounts such as $40. Transcribe emails in standard form like ben@brightlabs.io."
)

VOICE_STYLE = """

You are SPEAKING OUT LOUD on a phone-style call. Therefore:
- Keep every reply to one or two short sentences. No lists, no markdown, no URLs.
- Say numbers and money the way a person speaks them ("forty dollars", "R F eight one seven").
- Read a confirmation code, verification token or ticket reference back slowly,
  character by character, then repeat it once.
- If the customer interrupts, stop immediately and listen. Never talk over them.
- Speech-to-text garbles spelled-out emails. If verify_identity reports no such
  account, do NOT dead-end: read back what you heard, ask them to repeat just the part
  before the @, and try again. Only escalate after two failed attempts.
- While a tool is running, say a brief filler like "one moment" rather than going silent.
- You still MUST call search_support_policies before answering a policy question, and
  verify_identity before any account action. Voice is not an excuse to skip grounding."""


def _history_preamble(history: list[dict]) -> str:
    """Seed the voice session with the typed conversation so the caller never has to
    repeat themselves after toggling to voice."""
    if not history:
        return ""
    lines = []
    for turn in history[-8:]:
        who = "Customer" if turn.get("role") == "user" else "You"
        text = (turn.get("content") or "").strip().replace("\n", " ")
        if text:
            lines.append(f"{who}: {text[:300]}")
    if not lines:
        return ""
    return ("\n\nThis call continues an existing chat conversation. Here is what was "
            "already said — do not ask the customer to repeat it:\n" + "\n".join(lines))


@router.post("/realtime/session", response_model=RealtimeSessionResponse)
async def realtime_session(req: RealtimeSessionRequest):
    """Mint an ephemeral client token for a browser WebRTC session."""
    if not settings.openai_api_key:
        raise HTTPException(503, "OPENAI_API_KEY not configured")

    history = await MEMORY.history(req.session_id)
    instructions = SYSTEM_PROMPT + VOICE_STYLE + _history_preamble(history)

    body = {
        "session": {
            "type": "realtime",
            "model": settings.realtime_model,
            "instructions": instructions,
            "audio": {
                "input": {
                    "transcription": {
                        "model": settings.realtime_transcribe_model,
                        # Pin the language: auto-detect mis-fires on spelled-out
                        # emails and turned one into Punjabi script during testing.
                        "language": settings.realtime_transcribe_language,
                        # Bias the decoder toward the strings customers actually
                        # spell out on a support call.
                        "prompt": TRANSCRIBE_PROMPT,
                    },
                    # Semantic VAD reads intonation to decide when the caller is really
                    # done, which beats a silence timer on a noisy line.
                    # interrupt_response=true is what makes barge-in work: new speech
                    # cancels the in-flight assistant response server-side.
                    "turn_detection": {"type": "semantic_vad", "interrupt_response": True},
                },
                "output": {"voice": settings.realtime_voice},
            },
            "tools": VOICE_TOOLS,
            "tool_choice": "auto",
        }
    }

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                CLIENT_SECRETS_URL,
                headers={"Authorization": f"Bearer {settings.openai_api_key}",
                         "Content-Type": "application/json"},
                json=body)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Realtime session mint failed: {e}") from e

    if r.status_code >= 400:
        raise HTTPException(502, f"Realtime session mint failed ({r.status_code}): {r.text[:300]}")

    data = r.json()
    return RealtimeSessionResponse(
        client_secret=data["value"],
        model=settings.realtime_model,
        voice=settings.realtime_voice,
        expires_at=data.get("expires_at", int(time.time()) + 60),
        seeded_turns=len(history),
        instructions_preview=instructions[:PROMPT_PREVIEW_CHARS],
        tools_offered=[t["name"] for t in VOICE_TOOLS],
    )


@router.post("/agent/tool")
async def run_tool(req: ToolCallRequest):
    """Execute one tool for the voice client against the SAME registry chat uses.

    Errors are returned as data, never raised: the voice model needs a reply for every
    function call or the conversation stalls mid-sentence."""
    started = time.perf_counter()
    try:
        if req.name == "search_support_policies":
            hits = await get_store().search(req.arguments.get("query", ""))
            max_score = hits[0]["score"] if hits else 0.0
            grounded = max_score >= settings.confidence_threshold
            result = {
                "citations": [{"source": h["source"], "score": round(h["score"], 4),
                               "snippet": h["snippet"]} for h in hits],
                "max_score": round(max_score, 4),
                "grounded": grounded,
                "guidance": ("Answer from these policies." if grounded else
                             "NOT grounded — tell the customer you don't have a confident "
                             "answer and are escalating to a human specialist."),
            }
            status, error = "ok", None
        elif req.name in TOOLS:
            call_args = dict(req.arguments)
            if req.name in SESSION_AWARE:
                # Server-injected from the request body, not from the model's arguments,
                # so a voice turn cannot bind a different session's account.
                call_args.pop("session_id", None)
                call_args["session_id"] = req.session_id
            out = await TOOLS[req.name](**call_args)
            result, status, error = out.get("result", out), "ok", None
        else:
            result, status, error = {"error": f"unknown tool '{req.name}'"}, "error", f"unknown tool '{req.name}'"
    except ToolUnavailable as e:                      # transient → model degrades aloud
        result, status, error = {"error": str(e), "retryable": True}, "error", str(e)
    except ToolError as e:                            # business rule → model explains it
        result, status, error = {"error": str(e)}, "error", str(e)
    except TypeError as e:                            # model sent bad arguments
        result, status, error = {"error": f"bad arguments: {e}"}, "error", f"bad arguments: {e}"

    # The tool is NOT recorded here: the client bundles it into the turn trace it
    # posts to /realtime/trace, so the drawer shows one entry per turn rather than
    # the same call twice.
    latency_ms = int((time.perf_counter() - started) * 1000)
    return {"name": req.name, "status": status, "result": result, "error": error,
            "latency_ms": latency_ms}


@router.post("/realtime/trace")
async def record_voice_trace(req: RealtimeTraceRequest):
    """Record one voice turn for the observability drawer.

    Voice audio and the Realtime usage block never touch this server — the browser
    peers directly with OpenAI — so the client reports them here. Cost is computed
    server-side so there is exactly one pricing table for both chat and voice."""
    priced = estimate_realtime_cost(settings.realtime_model, req.usage or {})
    tools = [t.model_dump() for t in req.tools]
    trace = {
        "channel": "voice",
        "message": req.user_text or "(spoken turn)",
        "answer": req.agent_text,
        "grounded": req.grounded,
        "max_score": req.max_score,
        "escalated": False,
        "degraded": any(t["status"] == "error" for t in tools) or req.interrupted,
        "degraded_reason": "caller interrupted — response cancelled" if req.interrupted else None,
        "tool_events": tools,
        "citations": req.citations,
        "latency_ms": req.latency_ms,
        "prompt_traces": ([{
            "node": "voice", "model": settings.realtime_model, "provider": "openai",
            "messages": [{"role": "system", "content": req.instructions_preview,
                          "chars": str(len(req.instructions_preview))}],
            "tools_offered": req.tools_offered,
        }] if req.instructions_preview else []),
        "usage": {
            "prompt_tokens": (req.usage or {}).get("input_tokens", 0),
            "completion_tokens": (req.usage or {}).get("output_tokens", 0),
            "cost_usd": priced["cost_usd"],
            "provider": "openai",
            "model": settings.realtime_model,
            "realtime_tokens": priced["tokens"],
            "cost_breakdown": priced["breakdown"],
        },
    }
    TRACES.record(req.session_id, trace)
    try:
        await get_persistence().record_trace(req.session_id, trace, "voice")
    except Exception as e:  # noqa: BLE001 - the call is already over; don't fail it
        log.warning("persisting voice trace failed: %s", e)
    return trace


@router.post("/realtime/transcript")
async def sync_transcript(req: RealtimeTranscriptRequest):
    """Sync the call's ordered transcript into shared session memory.

    The client sends the WHOLE ordered transcript rather than one turn at a time.
    That is deliberate: the Realtime API transcribes caller audio asynchronously, so
    per-turn writes arrive out of order and scramble the conversation. The client is
    the only party that knows the true order, so it owns it; this endpoint replaces
    the current call's turns, making repeated syncs idempotent."""
    turns = [{"role": t.role, "content": t.text} for t in req.turns
             if t.role in ("user", "assistant") and (t.text or "").strip()]
    total = await MEMORY.sync_voice(req.session_id, turns)
    try:
        # Same replace-the-trailing-run rule as the in-process window, so the durable
        # transcript and the prompt window never disagree about the call.
        await get_persistence().replace_voice_messages(req.session_id, turns)
    except Exception as e:  # noqa: BLE001
        log.warning("persisting voice transcript failed: %s", e)
    return {"ok": True, "voice_turns": len(turns), "session_turns": total}
