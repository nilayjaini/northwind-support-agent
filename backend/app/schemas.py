"""Request/response models for the API layer."""
from __future__ import annotations
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    session_id: str = Field(..., description="Stable id shared between chat and voice.")
    message: str


class ToolCallRequest(BaseModel):
    """Used by the Realtime voice client to execute a tool through the same backend
    registry the chat agent uses."""
    name: str
    arguments: dict = {}


class RealtimeSessionResponse(BaseModel):
    client_secret: str
    model: str
    voice: str
    expires_at: int
