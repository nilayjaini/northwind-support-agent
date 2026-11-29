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
    session_id: str | None = Field(None, description="Attributes the call to a session trace.")


class RealtimeSessionRequest(BaseModel):
    session_id: str = Field(..., description="Same id as chat, so voice inherits the transcript.")


class RealtimeSessionResponse(BaseModel):
    client_secret: str
    model: str
    voice: str
    expires_at: int
    seeded_turns: int = 0


class VoiceTurn(BaseModel):
    role: str
    text: str


class RealtimeTranscriptRequest(BaseModel):
    """The call's full ordered transcript. Sent whole rather than per turn, because
    only the client knows the true conversation order (see routes/realtime.py)."""
    session_id: str
    turns: list[VoiceTurn] = []
