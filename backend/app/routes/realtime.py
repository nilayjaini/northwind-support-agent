"""Realtime voice endpoints.

/realtime/session mints a short-lived ephemeral token so the browser can open a WebRTC
session to OpenAI Realtime directly — the real API key never leaves the server. The
Realtime session is configured with the SAME tools as chat (plus a policy-search tool),
so voice grounds and acts through the same backend logic.

/agent/tool is the bridge: when the Realtime model calls a function in the browser, the
client relays it here, we execute it against the shared registry (identical to chat),
and the result goes back into the voice turn. One brain, two interfaces."""
from __future__ import annotations
import time

import httpx
from fastapi import APIRouter, HTTPException

from app.config import get_settings
from app.schemas import ToolCallRequest, RealtimeSessionResponse
from app.agent.tools import TOOLS, TOOL_SPECS, ToolError, ToolUnavailable
from app.agent.graph import SYSTEM_PROMPT
from app.rag.store import get_store
from app.memory import MEMORY

settings = get_settings()
router = APIRouter(tags=["realtime"])

# Realtime wants flat function specs ({type, name, description, parameters}); chat uses
# the nested Chat Completions shape. Same capabilities, two serializations.
_SEARCH_SPEC = {
    "type": "function", "name": "search_support_policies",
    "description": "Search Northwind support policies to ground an answer. Call this before answering any policy question.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                   "required": ["query"]},
}
_VOICE_TOOLS = [_SEARCH_SPEC] + [{"type": "function", **t} for t in TOOL_SPECS]

VOICE_INSTRUCTIONS = (
    SYSTEM_PROMPT
    + "\n\nYou are speaking out loud. Keep answers short and natural. Always call "
      "search_support_policies before answering a policy question, and verify_identity "
      "before any account action. If the user interrupts, stop and listen."
)


@router.post("/realtime/session", response_model=RealtimeSessionResponse)
async def realtime_session():
    if not settings.openai_api_key:
        raise HTTPException(503, "OPENAI_API_KEY not configured")
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            "https://api.openai.com/v1/realtime/sessions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}",
                     "Content-Type": "application/json"},
            json={"model": settings.realtime_model, "voice": settings.realtime_voice,
                  "modalities": ["audio", "text"], "instructions": VOICE_INSTRUCTIONS,
                  "tools": _VOICE_TOOLS, "tool_choice": "auto",
                  "input_audio_transcription": {"model": "whisper-1"}})
    if r.status_code >= 400:
        raise HTTPException(502, f"Realtime session mint failed: {r.text}")
    data = r.json()
    return RealtimeSessionResponse(
        client_secret=data["client_secret"]["value"], model=settings.realtime_model,
        voice=settings.realtime_voice, expires_at=data["client_secret"]["expires_at"])


@router.post("/agent/tool")
async def run_tool(req: ToolCallRequest):
    """Execute one tool for the voice client against the shared registry."""
    started = time.perf_counter()
    try:
        if req.name == "search_support_policies":
            hits = await get_store().search(req.arguments.get("query", ""))
            max_score = hits[0]["score"] if hits else 0.0
            result = {"citations": hits, "max_score": max_score,
                      "grounded": max_score >= settings.confidence_threshold}
        elif req.name in TOOLS:
            out = await TOOLS[req.name](**req.arguments)
            result = out.get("result", out)
        else:
            raise HTTPException(400, f"Unknown tool '{req.name}'")
        status, error = "ok", None
    except ToolUnavailable as e:
        result, status, error = None, "error", str(e)      # transient → client degrades
    except ToolError as e:
        result, status, error = {"error": str(e)}, "error", str(e)
    return {"name": req.name, "status": status, "result": result, "error": error,
            "latency_ms": int((time.perf_counter() - started) * 1000)}
