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
    # Returned so the drawer can show the voice session's prompt as a prompt trace,
    # the same way chat turns surface theirs.
    instructions_preview: str = ""
    tools_offered: list[str] = []


class VoiceTurn(BaseModel):
    role: str
    text: str


class VoiceToolCall(BaseModel):
    name: str
    status: str = "ok"
    args: dict = {}
    result: object = None
    latency_ms: int = 0
    error: str | None = None


class RealtimeTraceRequest(BaseModel):
    """One completed voice turn, for the observability drawer. The client sends it
    because only the client sees the Realtime data channel — the audio and the usage
    block never pass through our server."""
    session_id: str
    user_text: str = ""
    agent_text: str = ""
    usage: dict = {}                      # verbatim response.done.usage
    tools: list[VoiceToolCall] = []
    citations: list[dict] = []
    max_score: float = 0.0
    grounded: bool = False
    latency_ms: int = 0
    interrupted: bool = False
    instructions_preview: str = ""        # the voice session prompt (first turn only)
    tools_offered: list[str] = []


class RealtimeTranscriptRequest(BaseModel):
    """The call's full ordered transcript. Sent whole rather than per turn, because
    only the client knows the true conversation order (see routes/realtime.py)."""
    session_id: str
    turns: list[VoiceTurn] = []
