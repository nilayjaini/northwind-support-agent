"""Session memory, shared by chat and voice. Keyed by session_id, so a conversation
started by typing continues by voice and back — the brief's 'seamless session memory
carried across chat and voice'.

Ordering note (a real bug this fixed): the Realtime API transcribes the caller's audio
*asynchronously*, so `input_audio_transcription.completed` can arrive AFTER the
assistant has already answered. Appending voice turns as their events landed therefore
scrambled the transcript — a closing "thank you, bye" surfaced above the question that
started the call. Voice turns are now synced as one ordered list from the client, which
owns the true conversation order, via `sync_voice`.

In-memory + lock here for a single-instance demo. For multi-instance production, swap
the dict for Redis or a Postgres table behind the same async interface — no caller
changes."""
from __future__ import annotations
import asyncio
import time
from collections import defaultdict
from typing import Literal

Channel = Literal["chat", "voice"]


class SessionMemory:
    def __init__(self, max_turns: int = 40) -> None:
        self._turns: dict[str, list[dict]] = defaultdict(list)
        self._updated: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._max_turns = max_turns

    @staticmethod
    def _clean(turns: list[dict]) -> list[dict]:
        """Provider-safe view: role/content only. The `channel` tag is ours, and an
        unexpected key makes the chat completions API reject the request."""
        return [{"role": t["role"], "content": t["content"]} for t in turns]

    async def history(self, session_id: str) -> list[dict]:
        async with self._lock:
            return self._clean(self._turns.get(session_id, []))

    async def history_with_channel(self, session_id: str) -> list[dict]:
        async with self._lock:
            return [dict(t) for t in self._turns.get(session_id, [])]

    async def append(self, session_id: str, role: str, content: str,
                     channel: Channel = "chat") -> None:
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
        async with self._lock:
            self._turns.pop(session_id, None)
            self._updated.pop(session_id, None)


MEMORY = SessionMemory()
