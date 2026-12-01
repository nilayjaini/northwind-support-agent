"""Admin console API: the operator's view of what the agent actually did.

Why it exists: session memory worked, but nothing was readable afterwards, so from the
outside the agent looked like it had no memory at all. These endpoints expose the
durable record — conversations, full transcripts, per-turn traces, the customer
directory and open tickets.

ON THE AUTH, PLAINLY
--------------------
This is a single shared bearer token from the environment. That is *gating for a demo*,
not authentication. It has no users, no rotation, no revocation, no rate limiting, and
no audit of who read what. Real support consoles need SSO, per-agent identity and
read-audit, because a transcript archive is one of the most sensitive stores a company
has. What is here is chosen to fail safe:

  * No default token. If ADMIN_TOKEN is empty, every route below 404s — a deploy that
    forgets to set it exposes nothing rather than everything.
  * Constant-time comparison, so the token can't be recovered by timing.
  * A wrong token gets 404, not 401: an unauthenticated caller cannot even confirm the
    console exists.
  * The token is never logged, echoed, or included in a response.
"""
from __future__ import annotations
import hmac

from fastapi import APIRouter, Header, HTTPException

from app.config import get_settings
from app.persistence import get_persistence
from app.memory import MEMORY

settings = get_settings()
router = APIRouter(prefix="/admin", tags=["admin"])

# Deliberately indistinguishable from a route that doesn't exist.
_HIDDEN = HTTPException(status_code=404, detail="Not Found")


def _authorize(authorization: str | None) -> None:
    expected = (settings.admin_token or "").strip()
    if not expected:
        raise _HIDDEN
    # Strict: exactly one accepted format, `Authorization: Bearer <token>`. Lenient
    # parsing (accepting a bare token, or any scheme) means more than one way in to
    # reason about, and auth is the wrong place to be accommodating.
    header = (authorization or "").strip()
    scheme, _, supplied = header.partition(" ")
    if scheme != "Bearer" or not supplied.strip():
        raise _HIDDEN
    if not hmac.compare_digest(supplied.strip(), expected):
        raise _HIDDEN


@router.get("/stats")
async def stats(authorization: str | None = Header(None)):
    _authorize(authorization)
    return await get_persistence().stats()


@router.get("/conversations")
async def conversations(limit: int = 100, authorization: str | None = Header(None)):
    """Index of every conversation, newest activity first."""
    _authorize(authorization)
    return {"conversations": await get_persistence().list_conversations(limit)}


@router.get("/conversations/{session_id}")
async def conversation(session_id: str, authorization: str | None = Header(None)):
    """One conversation in full: the ordered transcript across both channels, plus the
    trace for each turn (tools, latency, tokens, cost, grounding score)."""
    _authorize(authorization)
    db = get_persistence()
    return {
        "session_id": session_id,
        "messages": await db.messages(session_id),
        "traces": await db.traces(session_id),
        # The live prompt window, to show what the model will actually see next —
        # which is bounded, and so is not always the whole transcript above.
        "active_window": await MEMORY.history_with_channel(session_id),
    }


@router.get("/customers")
async def customers(limit: int = 200, authorization: str | None = Header(None)):
    """The directory. `source` separates the four seeded demo accounts from people who
    registered themselves during a conversation."""
    _authorize(authorization)
    return {"customers": await get_persistence().list_customers(limit)}


@router.get("/tickets")
async def tickets(limit: int = 100, authorization: str | None = Header(None)):
    _authorize(authorization)
    return {"tickets": await get_persistence().list_tickets(limit)}
