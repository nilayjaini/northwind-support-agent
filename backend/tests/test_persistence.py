"""Persistence tests.

Session memory worked, but the only copy lived in a process dictionary: a container
restart erased every conversation, and nothing was readable afterwards — so from the
outside the agent looked like it had no memory at all. These tests pin the durable
record and, in particular, that the in-process prompt window REHYDRATES from it.
"""
from __future__ import annotations

from app.memory import SessionMemory
from app.persistence import (MemoryPersistence, new_ticket_ref,
                             new_verification_token, get_persistence)


async def test_messages_and_conversation_index_are_recorded():
    db = get_persistence()
    await db.record_message("s1", "user", "hi", "chat")
    await db.record_message("s1", "assistant", "hello", "chat")

    msgs = await db.messages("s1")
    assert [(m["role"], m["content"]) for m in msgs] == [
        ("user", "hi"), ("assistant", "hello")]

    conv = next(c for c in await db.list_conversations() if c["session_id"] == "s1")
    assert conv["message_count"] == 2
    assert list(conv["channels"]) == ["chat"]


async def test_both_channels_are_tracked_on_one_conversation():
    db = get_persistence()
    await db.record_message("s2", "user", "typed", "chat")
    await db.replace_voice_messages("s2", [{"role": "user", "content": "spoken"}])
    conv = next(c for c in await db.list_conversations() if c["session_id"] == "s2")
    assert set(conv["channels"]) == {"chat", "voice"}


async def test_resyncing_a_call_overwrites_rather_than_duplicates():
    """The client pushes the WHOLE transcript after every turn, because only it knows
    the true order of asynchronously-transcribed audio. That is only safe if repeat
    syncs are idempotent."""
    db = get_persistence()
    await db.replace_voice_messages("s3", [{"role": "user", "content": "one"}])
    await db.replace_voice_messages("s3", [{"role": "user", "content": "one"},
                                           {"role": "assistant", "content": "two"}])
    msgs = await db.messages("s3")
    assert [m["content"] for m in msgs] == ["one", "two"]


async def test_a_resync_keeps_an_earlier_call_that_typed_messages_followed():
    """Only the TRAILING run of voice messages may be replaced. A completed call that
    the customer then typed after is history, not the current call."""
    db = get_persistence()
    await db.replace_voice_messages("s4", [{"role": "user", "content": "first call"}])
    await db.record_message("s4", "user", "typed after hanging up", "chat")
    await db.replace_voice_messages("s4", [{"role": "user", "content": "second call"}])

    assert [m["content"] for m in await db.messages("s4")] == [
        "first call", "typed after hanging up", "second call"]


async def test_the_prompt_window_rehydrates_from_the_durable_record():
    """The restart test. A fresh SessionMemory is what a rebooted container has: an
    empty dict. It must come back with the conversation, or 'memory' is a lie the
    moment the process dies."""
    db = get_persistence()
    await db.record_message("s5", "user", "my account is past due", "chat")
    await db.record_message("s5", "assistant", "I can see that", "chat")

    rebooted = SessionMemory()
    assert await rebooted.history("s5") == [
        {"role": "user", "content": "my account is past due"},
        {"role": "assistant", "content": "I can see that"}]

    # And the channel tags survive, so a mixed chat/voice session still reads correctly.
    await db.replace_voice_messages("s5", [{"role": "user", "content": "calling now"}])
    rebooted2 = SessionMemory()
    assert [t["channel"] for t in await rebooted2.history_with_channel("s5")] == [
        "chat", "chat", "voice"]


async def test_hydration_happens_once_and_does_not_duplicate_turns():
    db = get_persistence()
    await db.record_message("s6", "user", "hi", "chat")
    mem = SessionMemory()
    await mem.history("s6")
    await mem.append("s6", "assistant", "hello")
    await mem.history("s6")
    assert len(await mem.history("s6")) == 2


async def test_a_persistence_outage_degrades_to_an_empty_window_not_an_error():
    """An unreachable datastore must not take the chat endpoint down with it."""
    class Broken(MemoryPersistence):
        async def messages(self, session_id):
            raise RuntimeError("connection refused")

    from app import persistence
    persistence.set_persistence(Broken())
    mem = SessionMemory()
    assert await mem.history("s7") == []
    await mem.append("s7", "user", "still works")
    assert len(await mem.history("s7")) == 1


async def test_clearing_a_session_keeps_the_support_record():
    """'New session' in the UI starts a fresh conversation. It must not destroy the
    record of the previous one — that record is the point of the console."""
    db = get_persistence()
    await db.record_message("s8", "user", "something worth keeping", "chat")
    mem = SessionMemory()
    await mem.history("s8")
    await mem.clear("s8")
    assert len(await db.messages("s8")) == 1


async def test_traces_round_trip_with_their_channel():
    db = get_persistence()
    await db.record_trace("s9", {"answer": "a", "usage": {"cost_usd": 0.01}}, "chat")
    await db.record_trace("s9", {"answer": "b", "usage": {"cost_usd": 0.02}}, "voice")
    traces = await db.traces("s9")
    assert [t["channel"] for t in traces] == ["chat", "voice"]
    assert traces[1]["trace"]["answer"] == "b"


async def test_tickets_and_stats():
    db = get_persistence()
    await db.create_ticket(new_ticket_ref(), "s10", "x@y.io", "Broken thing", "general")
    stats = await db.stats()
    assert stats["tickets"] == 1
    assert stats["customers"] == 4 and stats["self_registered"] == 0
    assert stats["backend"] == "memory"


def test_reference_numbers_avoid_characters_that_mishear():
    """These get read aloud on a call and typed back. O/0, I/1 and S/5 are a defect,
    not a cosmetic choice."""
    refs = "".join(new_ticket_ref() for _ in range(200))
    assert not (set(refs) & set("OIS015"))
    assert all(new_verification_token().isdigit() for _ in range(50))
