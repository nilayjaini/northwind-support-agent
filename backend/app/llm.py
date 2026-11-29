"""Provider abstraction for chat + embeddings with retry, timeout and cross-provider
fallback. The rest of the app never imports an SDK directly — swapping models or
providers is a config change, and every call returns usage + cost for the trace drawer.

The agent loop consumes `stream_turn`, which is the only place a token stream, a
tool-call delta, a retry or a provider failover can happen. Keeping all four in one
function is what makes the resilience story auditable."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.config import get_settings

settings = get_settings()

# USD per 1M tokens (prompt, completion). Approximate; keep in sync with provider pricing.
_PRICES = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
    "text-embedding-3-small": (0.02, 0.0),
    "claude-3-5-haiku-latest": (0.80, 4.0),
    "claude-3-5-sonnet-latest": (3.0, 15.0),
}

# Substrings that mark a provider error as worth retrying rather than surfacing.
_TRANSIENT_MARKERS = (
    "rate limit", "rate_limit", "429", "overloaded", "timeout", "timed out",
    "502", "503", "504", "connection", "temporarily unavailable", "apiconnection",
)


# Realtime bills audio and text at very different rates — audio output is ~4x text
# output and ~16x text input — so a single blended number would be badly wrong. The
# API returns the split in `response.done.usage`, and we price each part separately.
# USD per 1M tokens. Keep in sync with openai.com/api/pricing.
_REALTIME_PRICES = {
    "gpt-realtime": {
        "text_in": 4.00, "text_in_cached": 0.40,
        "audio_in": 32.00, "audio_in_cached": 0.40,
        "text_out": 16.00, "audio_out": 64.00,
    },
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pin, pout = _PRICES.get(model, (0.0, 0.0))
    return (prompt_tokens * pin + completion_tokens * pout) / 1_000_000


def estimate_realtime_cost(model: str, usage: dict) -> dict:
    """Price one Realtime turn from the usage block the API returns.

    Returns the cost plus the breakdown, because 'why did that cost so much' is the
    first question anyone asks about a voice agent — and the answer is nearly always
    audio output tokens."""
    rates = _REALTIME_PRICES.get(model) or _REALTIME_PRICES["gpt-realtime"]
    ind = usage.get("input_token_details") or {}
    outd = usage.get("output_token_details") or {}
    cached = ind.get("cached_tokens_details") or {}

    cached_text = cached.get("text_tokens", 0)
    cached_audio = cached.get("audio_tokens", 0)
    # Uncached portions are billed at the full rate.
    text_in = max(0, ind.get("text_tokens", 0) - cached_text)
    audio_in = max(0, ind.get("audio_tokens", 0) - cached_audio)
    text_out = outd.get("text_tokens", 0)
    audio_out = outd.get("audio_tokens", 0)

    parts = {
        "text_in": text_in * rates["text_in"],
        "text_in_cached": cached_text * rates["text_in_cached"],
        "audio_in": audio_in * rates["audio_in"],
        "audio_in_cached": cached_audio * rates["audio_in_cached"],
        "text_out": text_out * rates["text_out"],
        "audio_out": audio_out * rates["audio_out"],
    }
    total = sum(parts.values()) / 1_000_000
    return {
        "cost_usd": round(total, 6),
        "breakdown": {k: round(v / 1_000_000, 6) for k, v in parts.items() if v},
        "tokens": {"text_in": text_in, "audio_in": audio_in, "cached_in": cached_text + cached_audio,
                   "text_out": text_out, "audio_out": audio_out},
    }


def is_transient(exc: BaseException) -> bool:
    """Classify an exception as retryable. Deliberately string-based as well as
    type-based so it survives SDK upgrades that reshuffle the exception hierarchy."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    name = type(exc).__name__.lower()
    if any(s in name for s in ("timeout", "ratelimit", "connection", "internalserver", "apistatus")):
        # APIStatusError covers 4xx too — fall through to the message check for those.
        if "ratelimit" in name or "timeout" in name or "connection" in name or "internalserver" in name:
            return True
    return any(s in str(exc).lower() for s in _TRANSIENT_MARKERS)


@dataclass
class LLMResult:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    provider: str = ""
    degraded: bool = False          # true if we fell back to the secondary provider
    meta: dict = field(default_factory=dict)


@dataclass
class StreamTurn:
    """One agent turn: either a set of tool calls to run, or a final answer, plus the
    usage/provenance the observability drawer renders."""
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    provider: str = "openai"
    model: str = ""
    degraded: bool = False
    degraded_reason: str | None = None
    attempts: int = 1


async def _with_retries(coro_factory, *, max_retries: int, timeout_s: float):
    """Exponential backoff on timeouts / rate limits / transient 5xx."""
    delay = 0.5
    for attempt in range(max_retries + 1):
        try:
            return await asyncio.wait_for(coro_factory(), timeout=timeout_s)
        except Exception as e:  # noqa: BLE001 - classified by is_transient
            if not is_transient(e) or attempt == max_retries:
                raise
            await asyncio.sleep(delay)
            delay *= 2
    raise RuntimeError("unreachable")  # pragma: no cover


def _openai():
    from openai import AsyncOpenAI
    return AsyncOpenAI(api_key=settings.openai_api_key, max_retries=0)  # we own the retry policy


# --- Streaming agent turn --------------------------------------------------------
async def _openai_stream_turn(messages, *, model, temperature, tools,
                              on_token: Callable[[str], Awaitable[None]] | None) -> StreamTurn:
    """Stream one OpenAI turn, accumulating tool-call deltas and emitting content
    tokens as they arrive. Returns the assembled turn."""
    client = _openai()
    kwargs: dict[str, Any] = {
        "model": model, "messages": messages, "temperature": temperature,
        "stream": True, "stream_options": {"include_usage": True},
    }
    if tools:
        kwargs["tools"] = [{"type": "function", "function": t} for t in tools]

    stream = await asyncio.wait_for(client.chat.completions.create(**kwargs),
                                    timeout=settings.llm_timeout_s)
    content = ""
    calls: dict[int, dict] = {}
    pt = ct = 0
    try:
        async for chunk in stream:
            if chunk.usage:
                pt, ct = chunk.usage.prompt_tokens, chunk.usage.completion_tokens
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content += delta.content
                if on_token:
                    await on_token(delta.content)
            for tc in (delta.tool_calls or []):
                slot = calls.setdefault(tc.index, {"id": "", "type": "function",
                                                   "function": {"name": "", "arguments": ""}})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function:
                    if tc.function.name:
                        slot["function"]["name"] += tc.function.name
                    if tc.function.arguments:
                        slot["function"]["arguments"] += tc.function.arguments
    finally:
        await stream.close()

    return StreamTurn(content=content,
                      tool_calls=[calls[i] for i in sorted(calls)],
                      prompt_tokens=pt, completion_tokens=ct,
                      cost_usd=estimate_cost(model, pt, ct),
                      provider="openai", model=model)


async def _anthropic_text_turn(messages, *, temperature) -> StreamTurn:
    """Fallback synthesis on the secondary provider.

    Trade-off (documented in the README): the fallback does NOT re-run tool calling.
    Any tool results already gathered are flattened into the prompt as context, so the
    customer still gets a grounded, informed answer instead of an error page. Tool
    *execution* stays on the primary provider, where the schemas are exercised."""
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=0)
    model = settings.anthropic_model

    system = "\n\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
    convo: list[dict[str, str]] = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            convo.append({"role": "user", "content": m.get("content") or ""})
        elif role == "assistant" and (m.get("content") or "").strip():
            convo.append({"role": "assistant", "content": m["content"]})
        elif role == "tool":
            # Flatten tool output into the conversation so the fallback stays informed.
            convo.append({"role": "user", "content": f"[tool result] {m.get('content') or ''}"})
    if not convo:
        convo = [{"role": "user", "content": "Please help with the customer's request."}]

    resp = await _with_retries(
        lambda: client.messages.create(model=model, system=system or "You are a support agent.",
                                       messages=convo, max_tokens=1024, temperature=temperature),
        max_retries=settings.llm_max_retries, timeout_s=settings.llm_timeout_s)
    text = "".join(b.text for b in resp.content if b.type == "text")
    pt, ct = resp.usage.input_tokens, resp.usage.output_tokens
    return StreamTurn(content=text, prompt_tokens=pt, completion_tokens=ct,
                      cost_usd=estimate_cost(model, pt, ct),
                      provider="anthropic", model=model, degraded=True)


async def stream_turn(messages, *, temperature: float = 0.2, tools=None,
                      on_token: Callable[[str], Awaitable[None]] | None = None,
                      on_retry: Callable[[int, str], Awaitable[None]] | None = None) -> StreamTurn:
    """Run one agent turn with the full resilience ladder:

        attempt 1..N on the primary provider (exponential backoff on 429/timeout/5xx)
        └─► if all attempts fail: secondary provider, text-only synthesis (degraded)
            └─► if that fails too: raise, and the graph renders a safe fallback answer

    `on_retry` lets the caller tell the UI to discard partially streamed tokens before
    the next attempt, so a retry never leaves half a sentence on screen."""
    last: Exception | None = None
    for attempt in range(settings.llm_max_retries + 1):
        try:
            turn = await _openai_stream_turn(messages, model=settings.chat_model,
                                             temperature=temperature, tools=tools,
                                             on_token=on_token)
            turn.attempts = attempt + 1
            return turn
        except Exception as e:  # noqa: BLE001
            last = e
            if not is_transient(e) or attempt == settings.llm_max_retries:
                break
            if on_retry:
                await on_retry(attempt + 1, str(e)[:200])
            await asyncio.sleep(0.5 * (2 ** attempt))

    if settings.anthropic_api_key:
        if on_retry:
            await on_retry(settings.llm_max_retries + 1, "failing over to secondary provider")
        turn = await _anthropic_text_turn(messages, temperature=temperature)
        turn.degraded_reason = f"primary provider failed ({type(last).__name__}); answered on fallback"
        return turn

    raise last if last else RuntimeError("stream_turn failed")


# --- Non-streaming helper (kept for evals / scripts) ------------------------------
async def chat(messages, *, temperature: float = 0.2, tools=None) -> LLMResult:
    turn = await stream_turn(messages, temperature=temperature, tools=tools)
    return LLMResult(text=turn.content, model=turn.model, provider=turn.provider,
                     prompt_tokens=turn.prompt_tokens, completion_tokens=turn.completion_tokens,
                     cost_usd=turn.cost_usd, degraded=turn.degraded,
                     meta={"tool_calls": turn.tool_calls})


async def embed_texts(texts: list[str]) -> list[list[float]]:
    client = _openai()
    resp = await _with_retries(
        lambda: client.embeddings.create(model=settings.embed_model, input=texts),
        max_retries=settings.llm_max_retries, timeout_s=settings.llm_timeout_s)
    return [d.embedding for d in resp.data]
