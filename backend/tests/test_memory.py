"""Shared session-memory tests — the chat ↔ voice continuity contract.

The regression here is real and was visible in the UI: the Realtime API transcribes
caller audio asynchronously, so a per-turn write for "thanks, bye" landed BEFORE the
question that opened the call. Voice turns are now synced as one ordered list."""
from __future__ import annotations

import pytest

from app.memory import SessionMemory

pytestmark = pytest.mark.asyncio


async def test_history_hides_the_channel_tag_from_the_provider():
    """`channel` is ours; the chat completions API rejects unknown message keys."""
    m = SessionMemory()
    await m.append("s", "user", "hi")
    assert await m.history("s") == [{"role": "user", "content": "hi"}]
    assert (await m.history_with_channel("s"))[0]["channel"] == "chat"


async def test_voice_sync_preserves_client_order():
    m = SessionMemory()
    await m.sync_voice("s", [
        {"role": "user", "content": "I need a refund on my last charge"},
        {"role": "assistant", "content": "Sure — can I verify your identity?"},
        {"role": "user", "content": "Thanks. Bye."},
    ])
    assert [t["content"] for t in await m.history("s")] == [
        "I need a refund on my last charge",
        "Sure — can I verify your identity?",
        "Thanks. Bye.",
    ]


async def test_resyncing_a_call_replaces_rather_than_duplicates():
    """The client pushes the full transcript after every turn, so this must be
    idempotent or the conversation would grow quadratically."""
    m = SessionMemory()
    await m.sync_voice("s", [{"role": "user", "content": "one"}])
    await m.sync_voice("s", [{"role": "user", "content": "one"},
                             {"role": "assistant", "content": "two"}])
    await m.sync_voice("s", [{"role": "user", "content": "one"},
                             {"role": "assistant", "content": "two"},
                             {"role": "user", "content": "three"}])
    assert [t["content"] for t in await m.history("s")] == ["one", "two", "three"]


async def test_voice_sync_keeps_earlier_chat_turns():
    m = SessionMemory()
    await m.append("s", "user", "typed question")
    await m.append("s", "assistant", "typed answer")
    await m.sync_voice("s", [{"role": "user", "content": "spoken follow-up"}])
    assert [t["content"] for t in await m.history("s")] == [
        "typed question", "typed answer", "spoken follow-up"]


async def test_a_second_call_does_not_erase_the_first():
    """Only the TRAILING run of voice turns belongs to the current call."""
    m = SessionMemory()
    await m.sync_voice("s", [{"role": "user", "content": "call one"}])
    await m.append("s", "user", "typed between calls")
    await m.sync_voice("s", [{"role": "user", "content": "call two"}])
    assert [t["content"] for t in await m.history("s")] == [
        "call one", "typed between calls", "call two"]


async def test_sync_drops_blank_and_unknown_roles():
    m = SessionMemory()
    await m.sync_voice("s", [
        {"role": "user", "content": "   "},
        {"role": "system", "content": "nope"},
        {"role": "assistant", "content": "kept"},
    ])
    assert [t["content"] for t in await m.history("s")] == ["kept"]


async def test_window_is_bounded_so_prompts_stay_cheap():
    m = SessionMemory(max_turns=4)
    for i in range(10):
        await m.append("s", "user", f"m{i}")
    history = await m.history("s")
    assert len(history) == 4
    assert history[-1]["content"] == "m9"


async def test_sessions_are_isolated():
    m = SessionMemory()
    await m.append("a", "user", "secret-a")
    await m.append("b", "user", "secret-b")
    assert [t["content"] for t in await m.history("a")] == ["secret-a"]
    await m.clear("a")
    assert await m.history("a") == []
    assert [t["content"] for t in await m.history("b")] == ["secret-b"]
