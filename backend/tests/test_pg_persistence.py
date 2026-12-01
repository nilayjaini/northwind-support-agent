"""Postgres persistence integration tests.

Skipped automatically unless Postgres is reachable:

    docker compose up -d
    pytest -q

Why these exist, and not just the in-memory tests: the two backends are only
interchangeable if they behave identically, and the Postgres one carries real SQL that
the in-memory dict version cannot exercise. In particular `replace_voice_messages`
deletes only the TRAILING run of voice rows using a window function — the kind of
query that is easy to write, easy to believe, and wrong. The parity tests below assert
both backends give the same answers for the same calls.
"""
from __future__ import annotations
import asyncio
import os
import uuid

import pytest
import pytest_asyncio

from app.persistence import MemoryPersistence, PgPersistence, new_ticket_ref

# The pool binds to the loop that created it, so fixture and tests share one loop.
pytestmark = pytest.mark.asyncio(loop_scope="module")

DSN = os.getenv("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/support")


async def _pg_available() -> bool:
    try:
        import asyncpg
        con = await asyncio.wait_for(asyncpg.connect(DSN), timeout=3)
    except Exception:
        return False
    await con.close()
    return True


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def pg():
    if not await _pg_available():
        pytest.skip("Postgres not reachable — run `docker compose up -d`")
    store = PgPersistence(DSN)
    await store.init()
    yield store
    # Clean up after ourselves. These tests share the database the local demo uses, so
    # without this the operator console fills up with `test-…` conversations and
    # `@pgtest.io` customers — and a reviewer sees the junk, not the demo.
    pool = await store._ensure()
    async with pool.acquire() as con:
        await con.execute("DELETE FROM messages WHERE session_id LIKE 'test-%';")
        await con.execute("DELETE FROM turn_traces WHERE session_id LIKE 'test-%';")
        await con.execute("DELETE FROM conversations WHERE session_id LIKE 'test-%';")
        await con.execute("DELETE FROM tickets WHERE session_id LIKE 'test-%';")
        await con.execute("DELETE FROM customers WHERE email LIKE '%@pgtest.io';")


def _sid() -> str:
    """A unique session per test, so these can run against a database that already has
    data in it without interfering with it or with each other."""
    return f"test-{uuid.uuid4().hex[:12]}"


async def test_tables_are_created_idempotently(pg):
    await pg.init()
    await pg.init()
    assert (await pg.stats())["backend"] == "postgres"


async def test_message_round_trip_and_conversation_index(pg):
    sid = _sid()
    await pg.record_message(sid, "user", "hi", "chat")
    await pg.record_message(sid, "assistant", "hello", "chat")

    assert [(m["role"], m["content"]) for m in await pg.messages(sid)] == [
        ("user", "hi"), ("assistant", "hello")]
    conv = next(c for c in await pg.list_conversations(500) if c["session_id"] == sid)
    assert conv["message_count"] == 2
    assert list(conv["channels"]) == ["chat"]


async def test_channels_accumulate_without_duplicating(pg):
    sid = _sid()
    for _ in range(3):
        await pg.record_message(sid, "user", "typed", "chat")
    await pg.replace_voice_messages(sid, [{"role": "user", "content": "spoken"}])
    conv = next(c for c in await pg.list_conversations(500) if c["session_id"] == sid)
    assert sorted(conv["channels"]) == ["chat", "voice"], "array must be a set, not a log"


async def test_trailing_voice_run_is_replaced_not_appended(pg):
    sid = _sid()
    await pg.replace_voice_messages(sid, [{"role": "user", "content": "one"}])
    await pg.replace_voice_messages(sid, [{"role": "user", "content": "one"},
                                          {"role": "assistant", "content": "two"}])
    assert [m["content"] for m in await pg.messages(sid)] == ["one", "two"]


async def test_an_earlier_call_followed_by_typing_is_preserved(pg):
    """The window-function DELETE must stop at the first non-voice row scanning back.
    If it deletes every voice row instead, the first call vanishes from the record."""
    sid = _sid()
    await pg.replace_voice_messages(sid, [{"role": "user", "content": "first call"}])
    await pg.record_message(sid, "user", "typed after hanging up", "chat")
    await pg.replace_voice_messages(sid, [{"role": "user", "content": "second call"}])
    assert [m["content"] for m in await pg.messages(sid)] == [
        "first call", "typed after hanging up", "second call"]


async def test_voice_replace_on_an_empty_session_is_safe(pg):
    sid = _sid()
    await pg.replace_voice_messages(sid, [])
    assert await pg.messages(sid) == []


async def test_customers_upsert_and_jsonb_charges_survive(pg):
    email = f"{uuid.uuid4().hex[:8]}@pgtest.io"
    charges = [{"id": "CH-1", "date": "2026-11-01", "amount_usd": 40.0,
                "description": "seat", "refunded": False}]
    await pg.upsert_customer(email=email, name="Pg Tester", verification_token="1234",
                             tier="pro", contract_status="active", account_manager=None,
                             mrr_usd=40, charges=charges, source="self_registered")
    got = await pg.get_customer(email)
    assert got["name"] == "Pg Tester"
    assert got["mrr_usd"] == 40.0 and isinstance(got["mrr_usd"], float), "Decimal coerced"
    assert got["charges"] == charges, "jsonb must round-trip unchanged"

    # Upsert again with the charge refunded — this is what execute_action does.
    await pg.upsert_customer(**{**got, "charges": [{**charges[0], "refunded": True}]})
    assert (await pg.get_customer(email))["charges"][0]["refunded"] is True


async def test_case_insensitive_customer_lookup(pg):
    email = f"{uuid.uuid4().hex[:8]}@pgtest.io"
    await pg.upsert_customer(email=email.upper(), name="Caps", verification_token="1111")
    assert (await pg.get_customer(f"  {email.upper()}  "))["name"] == "Caps"


async def test_attaching_a_customer_does_not_clobber_channels(pg):
    sid = _sid()
    await pg.record_message(sid, "user", "typed", "chat")
    await pg.attach_customer(sid, "ben@brightlabs.io")
    conv = next(c for c in await pg.list_conversations(500) if c["session_id"] == sid)
    assert conv["customer_email"] == "ben@brightlabs.io"
    assert list(conv["channels"]) == ["chat"], "attach passes channel='' — must be a no-op"


async def test_traces_come_back_in_order_with_their_channel(pg):
    sid = _sid()
    await pg.record_trace(sid, {"answer": "a"}, "chat")
    await pg.record_trace(sid, {"answer": "b"}, "voice")
    traces = await pg.traces(sid)
    assert [t["channel"] for t in traces] == ["chat", "voice"], "oldest first"
    assert traces[1]["trace"]["answer"] == "b"


async def test_trace_limit_returns_the_most_recent_still_oldest_first(pg):
    sid = _sid()
    for i in range(5):
        await pg.record_trace(sid, {"n": i}, "chat")
    traces = await pg.traces(sid, limit=3)
    assert [t["trace"]["n"] for t in traces] == [2, 3, 4]


async def test_tickets_round_trip(pg):
    sid, ref = _sid(), new_ticket_ref()
    await pg.create_ticket(ref, sid, "ben@brightlabs.io", "Double charge", "refund_approval")
    assert any(t["ref"] == ref and t["kind"] == "refund_approval"
               for t in await pg.list_tickets(500))


# --- Parity: the two backends must not disagree ----------------------------------
async def test_both_backends_agree_on_the_voice_replace_rule(pg):
    """The real guard. If these two ever diverge, the local demo and the deployed app
    tell different stories about the same conversation."""
    sid = _sid()
    mem = MemoryPersistence()
    script = [
        ("voice", [{"role": "user", "content": "call one"}]),
        ("chat", "typed between"),
        ("voice", [{"role": "user", "content": "call two a"},
                   {"role": "assistant", "content": "call two b"}]),
        ("voice", [{"role": "user", "content": "call two a"},
                   {"role": "assistant", "content": "call two b"},
                   {"role": "user", "content": "call two c"}]),
    ]
    for kind, payload in script:
        for store, key in ((pg, sid), (mem, "m")):
            if kind == "voice":
                await store.replace_voice_messages(key, payload)
            else:
                await store.record_message(key, "user", payload, "chat")

    assert [(m["role"], m["content"], m["channel"]) for m in await pg.messages(sid)] == \
           [(m["role"], m["content"], m["channel"]) for m in await mem.messages("m")]
