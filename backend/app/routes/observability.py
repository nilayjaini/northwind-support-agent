"""Observability + session endpoints for the drawer and session controls."""
from __future__ import annotations
from fastapi import APIRouter

from app.observability import TRACES
from app.memory import MEMORY

router = APIRouter(tags=["observability"])


@router.get("/sessions/{session_id}/traces")
async def traces(session_id: str):
    return {"traces": TRACES.recent(session_id), "totals": TRACES.totals(session_id)}


@router.get("/sessions/{session_id}/history")
async def history(session_id: str):
    return {"history": await MEMORY.history(session_id)}


@router.post("/sessions/{session_id}/reset")
async def reset(session_id: str):
    await MEMORY.clear(session_id)
    return {"ok": True}
