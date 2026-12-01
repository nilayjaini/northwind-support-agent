"""Session memory, shared by chat and voice. Keyed by session_id, so a conversation
started by typing continues by voice and back — the brief's 'seamless session memory
carried across chat and voice'.

Two layers, deliberately:

  * this in-process window — the hot path, bounded to the last N turns so prompts stay
    cheap and a long call doesn't blow up cost;
  * the persistence layer — the durable record of every message.

The window *hydrates* from persistence the first time a session is seen, which is what
makes memory survive a container restart or a browser refresh. Without it the dict was
the only copy: Render restarts the container, and every conversation was gone.

Ordering note (a real bug this fixed): the Realtime API transcribes the caller's audio
*asynchronously*, so `input_audio_transcription.completed` can arrive AFTER the
assistant has already answered. Appending voice turns as their events landed therefore
scrambled the transcript — a closing "thank you, bye" surfaced above the question that
started the call. Voice turns are now synced as one ordered list from the client, which
owns the true conversation order, via `sync_voice`.
"""
from __future__ import annotations
import asyncio
import logging
import time
from collections import defaultdict
from typing import Literal

from app.persistence import get_persistence

log = logging.getLogger("support.memory")

Channel = Literal["chat", "voice"]


class SessionMemory:
    def __init__(self, max_turns: int = 40) -> None:
        self._turns: dict[str, list[dict]] = defaultdict(list)
        self._updated: dict[str, float] = {}
        self._hydrated: set[str] = set()
        self._lock = asyncio.Lock()
        self._max_turns = max_turns

    @staticmethod
    def _clean(turns: list[dict]) -> list[dict]:
        """Provider-safe view: role/content only. The `channel` tag is ours, and an
        unexpected key makes the chat completions API reject the request."""
        return [{"role": t["role"], "content": t["content"]} for t in turns]

    async def _hydrate(self, session_id: str) -> None:
        """Load a session's durable transcript into the window, once per process.

        Called with the lock NOT held — the DB round trip shouldn't block other
        sessions — so the result is merged defensively: if a concurrent writer already
        populated the window, the fresher in-process copy wins."""
        if session_id in self._hydrated:
            return
        try:
            rows = await get_persistence().messages(session_id)
        except Exception as e:  # noqa: BLE001 - a cold cache beats a failed request
            log.warning("memory hydrate failed for %s: %s", session_id, e)
            self._hydrated.add(session_id)
            return
        async with self._lock:
            self._hydrated.add(session_id)
            if self._turns.get(session_id):
                return
            self._turns[session_id] = [
                {"role": r["role"], "content": r["content"],
                 "channel": r.get("channel", "chat")}
                for r in rows if r.get("role") in ("user", "assistant")
            ][-self._max_turns:]

    async def history(self, session_id: str) -> list[dict]:
        await self._hydrate(session_id)
        async with self._lock:
            return self._clean(self._turns.get(session_id, []))

    async def history_with_channel(self, session_id: str) -> list[dict]:
        await self._hydrate(session_id)
        async with self._lock:
            return [dict(t) for t in self._turns.get(session_id, [])]

    async def append(self, session_id: str, role: str, content: str,
                     channel: Channel = "chat") -> None:
        await self._hydrate(session_id)
        async with self._lock:
            self._turns[session_id].append(
                {"role": role, "content": content, "channel": channel})
            # Bounded window so prompts stay cheap; the tail carries recency.
            self._turns[session_id] = self._turns[session_id][-self._max_turns:]
            self._updated[session_id] = time.time()

    async def sync_voice(self, session_id: str, turns: list[dict]) -> int:
        """Replace the current call's turns with the client's ordered transcript.

        Only the *trailing* run of voice turns is dropped, so an earlier call that is
        already followed by typed messages is left untouched. Idempotent: re-syncing
        the same call overwrites rather than duplicating, which is what lets the client
        push the full transcript after every turn without fear."""
        await self._hydrate(session_id)
        async with self._lock:
            existing = self._turns.get(session_id, [])
            end = len(existing)
            while end > 0 and existing[end - 1].get("channel") == "voice":
                end -= 1
            kept = existing[:end]
            fresh = [{"role": t["role"], "content": t["content"], "channel": "voice"}
                     for t in turns
                     if t.get("role") in ("user", "assistant") and (t.get("content") or "").strip()]
            self._turns[session_id] = (kept + fresh)[-self._max_turns:]
            self._updated[session_id] = time.time()
            return len(self._turns[session_id])

    async def clear(self, session_id: str) -> None:
        """Clears the in-process window only. The durable transcript is intentionally
        left in place: "New session" in the UI should start a fresh conversation, not
        destroy the support record of the previous one."""
        async with self._lock:
            self._turns.pop(session_id, None)
            self._updated.pop(session_id, None)
            self._hydrated.discard(session_id)


MEMORY = SessionMemory()
