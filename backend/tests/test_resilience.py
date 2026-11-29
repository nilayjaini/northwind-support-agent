"""Resilience tests for the provider layer: classification, retry/backoff, and the
cross-provider failover. All offline — the SDK calls are stubbed.

The brief asks for graceful fallback on 'upstream LLM timeouts, rate limits, or
simulated tool failures'. These tests pin each of those behaviours."""
from __future__ import annotations
import asyncio

import pytest

from app import llm
from app.llm import StreamTurn, is_transient, stream_turn

pytestmark = pytest.mark.asyncio

_REAL_SLEEP = asyncio.sleep


async def _no_backoff(*_a, **_k):
    """Skip real backoff delays so the retry tests stay fast."""
    await _REAL_SLEEP(0)


@pytest.fixture
def fast_backoff(monkeypatch):
    monkeypatch.setattr(llm.asyncio, "sleep", _no_backoff)


# --- Classification ---------------------------------------------------------------
@pytest.mark.parametrize("exc,expected", [
    (asyncio.TimeoutError(), True),
    (ConnectionError("connection reset"), True),
    (RuntimeError("Error code: 429 - rate limit exceeded"), True),
    (RuntimeError("Error code: 503 - service unavailable"), True),
    (RuntimeError("The server is overloaded"), True),
    (RuntimeError("Error code: 400 - invalid_request_error"), False),
    (RuntimeError("Error code: 401 - invalid api key"), False),
    (ValueError("bad schema"), False),
])
async def test_transient_classification(exc, expected):
    """A 4xx we caused must NOT be retried — retrying a 400 just burns latency."""
    assert is_transient(exc) is expected


# --- Retry ladder -----------------------------------------------------------------
async def test_retries_then_succeeds(monkeypatch, fast_backoff):
    calls = {"n": 0}

    async def flaky(messages, *, model, temperature, tools, on_token):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("Error code: 429 - rate limit")
        return StreamTurn(content="recovered")

    monkeypatch.setattr(llm, "_openai_stream_turn", flaky)
    monkeypatch.setattr(llm.settings, "llm_max_retries", 2)

    retries: list[int] = []

    async def on_retry(attempt, err):
        retries.append(attempt)

    turn = await stream_turn([{"role": "user", "content": "hi"}], on_retry=on_retry)
    assert turn.content == "recovered"
    assert turn.attempts == 3
    assert retries == [1, 2]


async def test_non_transient_error_is_not_retried(monkeypatch):
    calls = {"n": 0}

    async def bad_request(messages, *, model, temperature, tools, on_token):
        calls["n"] += 1
        raise RuntimeError("Error code: 400 - invalid_request_error")

    monkeypatch.setattr(llm, "_openai_stream_turn", bad_request)
    monkeypatch.setattr(llm.settings, "anthropic_api_key", "")
    with pytest.raises(RuntimeError):
        await stream_turn([{"role": "user", "content": "hi"}])
    assert calls["n"] == 1, "a 400 must fail fast, not retry"


# --- Cross-provider failover -------------------------------------------------------
async def test_fails_over_to_secondary_provider(monkeypatch, fast_backoff):
    async def dead(messages, *, model, temperature, tools, on_token):
        raise RuntimeError("Error code: 503 - service unavailable")

    async def anthropic(messages, *, temperature):
        return StreamTurn(content="answered on fallback", provider="anthropic", degraded=True)

    monkeypatch.setattr(llm, "_openai_stream_turn", dead)
    monkeypatch.setattr(llm, "_anthropic_text_turn", anthropic)
    monkeypatch.setattr(llm.settings, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(llm.settings, "llm_max_retries", 1)

    turn = await stream_turn([{"role": "user", "content": "hi"}])
    assert turn.provider == "anthropic"
    assert turn.degraded is True
    assert "primary provider failed" in (turn.degraded_reason or "")


async def test_no_fallback_key_raises_so_graph_can_degrade(monkeypatch, fast_backoff):
    async def dead(messages, *, model, temperature, tools, on_token):
        raise RuntimeError("Error code: 503 - service unavailable")

    monkeypatch.setattr(llm, "_openai_stream_turn", dead)
    monkeypatch.setattr(llm.settings, "anthropic_api_key", "")
    monkeypatch.setattr(llm.settings, "llm_max_retries", 1)
    with pytest.raises(RuntimeError):
        await stream_turn([{"role": "user", "content": "hi"}])


# --- Fallback prompt translation ---------------------------------------------------
async def test_fallback_flattens_tool_results_into_the_prompt(monkeypatch):
    """The secondary provider doesn't re-run tool calling, so any tool output already
    gathered must survive into its prompt — otherwise the fallback answer loses the
    work the primary provider already did."""
    captured = {}

    class _FakeMessages:
        async def create(self, **kw):
            captured.update(kw)

            class _R:
                content = [type("B", (), {"type": "text", "text": "ok"})()]
                usage = type("U", (), {"input_tokens": 10, "output_tokens": 5})()
            return _R()

    class _FakeClient:
        messages = _FakeMessages()

    import anthropic
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: _FakeClient())

    await llm._anthropic_text_turn([
        {"role": "system", "content": "SYSTEM RULES"},
        {"role": "user", "content": "refund me"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"verified": true}'},
    ], temperature=0.2)

    assert "SYSTEM RULES" in captured["system"]
    flattened = [m["content"] for m in captured["messages"]]
    assert any("verified" in c for c in flattened), "tool result lost on failover"
    # An assistant turn with no text content must not be sent as an empty message.
    assert all(c.strip() for c in flattened)
