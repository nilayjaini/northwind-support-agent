"""Session memory, shared by chat and voice. Keyed by session_id, so a conversation
started by typing continues by voice and back — the brief's 'seamless session memory
carried across chat and voice'.

In-memory + lock here for a single-instance demo. For multi-instance production, swap
the dict for Redis or a Postgres table behind the same async interface — no caller changes."""
from __future__ import annotations
import asyncio
import time
from collections import defaultdict


class SessionMemory:
    def __init__(self, max_turns: int = 20) -> None:
        self._turns: dict[str, list[dict]] = defaultdict(list)
        self._updated: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._max_turns = max_turns

    async def history(self, session_id: str) -> list[dict]:
        async with self._lock:
            return list(self._turns.get(session_id, []))

    async def append(self, session_id: str, role: str, content: str) -> None:
        async with self._lock:
            self._turns[session_id].append({"role": role, "content": content})
            # Keep a bounded window so prompts stay cheap; the tail carries recency.
            self._turns[session_id] = self._turns[session_id][-self._max_turns:]
            self._updated[session_id] = time.time()

    async def clear(self, session_id: str) -> None:
        async with self._lock:
            self._turns.pop(session_id, None)
            self._updated.pop(session_id, None)


MEMORY = SessionMemory()
