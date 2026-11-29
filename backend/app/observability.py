"""Lightweight trace + metrics store feeding the observability drawer. Each completed
turn records its steps, tool calls, latency, token usage and estimated cost. Kept in a
bounded ring buffer per session; a REST endpoint exposes recent traces, and the live
values also stream over SSE during the turn."""
from __future__ import annotations
import time
from collections import defaultdict, deque


class Traces:
    def __init__(self, per_session: int = 50) -> None:
        self._by_session: dict[str, deque] = defaultdict(lambda: deque(maxlen=per_session))

    def record(self, session_id: str, trace: dict) -> None:
        trace = {**trace, "ts": time.time()}
        self._by_session[session_id].append(trace)

    def record_tool(self, session_id: str, event: dict) -> None:
        """Record a standalone tool call (voice has no graph turn to attach it to)."""
        self._by_session[session_id].append(
            {"message": f"[voice] {event['name']}", "channel": "voice",
             "tool_events": [event], "usage": {}, "ts": time.time()})

    def recent(self, session_id: str, limit: int = 20) -> list[dict]:
        return list(self._by_session[session_id])[-limit:]

    def totals(self, session_id: str) -> dict:
        traces = self._by_session.get(session_id, [])
        return {
            "turns": len(traces),
            "prompt_tokens": sum(t.get("usage", {}).get("prompt_tokens", 0) for t in traces),
            "completion_tokens": sum(t.get("usage", {}).get("completion_tokens", 0) for t in traces),
            "cost_usd": round(sum(t.get("usage", {}).get("cost_usd", 0.0) for t in traces), 6),
            "escalations": sum(1 for t in traces if t.get("escalated")),
            "degraded_turns": sum(1 for t in traces if t.get("degraded")),
        }


TRACES = Traces()
