"""Edge cases and invariants that the happy-path tests don't reach.

Each of these pins a decision that is *currently correct but silently breakable* — the
kind of property a later refactor can remove without failing anything. A test that only
asserts what the code plainly does is worth little; these assert things that would be
security bugs, data-loss bugs or usability bugs if they stopped being true.
"""
from __future__ import annotations

import asyncio

import pytest

from app import persistence
from app.agent import tools
from app.agent.tools import ToolError
from app.persistence import new_ticket_ref, new_verification_token


def unwrap(envelope: dict) -> dict:
    """Tools return `{ok, result, latency_ms}` — the graph reads `ok` to decide whether
    to fall back. These tests care about the payload."""
    assert envelope["ok"] is True, envelope
    return envelope["result"]


# --- Identity is case- and whitespace-insensitive --------------------------------
# Normalisation lives in the persistence layer (`email.lower().strip()`). Nothing
# tested it, and the consequence of losing it is not a cosmetic duplicate row.

@pytest.mark.parametrize("typed", [
    "ava@acme.com",
    "AVA@ACME.COM",
    "  Ava@Acme.Com  ",
    "aVa@aCmE.cOm",
])
async def test_identity_resolves_however_the_address_was_typed(typed):
    """A caller reading their address aloud, or an agent transcribing it, will not
    reproduce the stored casing. Identity must not depend on it."""
    out = unwrap(await tools.verify_identity(typed, "4821"))
    assert out["verified"] is True, f"{typed!r} failed to resolve to the stored account"


async def test_the_takeover_guard_is_not_bypassable_by_changing_case():
    """The sharp one.

    `register_customer` refuses to mint a token for an existing address, because
    handing a fresh token to whoever types a known email *is* account takeover. That
    guard is an existence check — so if lookup were ever case-sensitive, typing
    `AVA@ACME.COM` would read as "no such account", and the guard would hand over a
    working credential for someone else's account. The bypass would look like a
    successful registration, not like an error.
    """
    out = unwrap(await tools.register_customer("Not Ava", "AVA@ACME.COM"))
    assert out["status"] == "existing_account"
    assert out["verification_token"] is None, "minted a credential for another account"

    # And the real account is untouched: same owner, same token as before.
    still = await persistence.get_persistence().get_customer("ava@acme.com")
    assert still["verification_token"] == "4821"
    assert still["name"] != "Not Ava", "an existing account was overwritten"


# --- Registration input shapes ---------------------------------------------------

@pytest.mark.parametrize("name", ["", "   ", "A", "\n\t "])
async def test_unusable_names_are_refused(name):
    """An account with no usable name is worse than no account: nobody can be
    addressed, and the ticket is unactionable."""
    with pytest.raises(ToolError):
        await tools.register_customer(name, "fresh@new.io")


async def test_a_non_ascii_name_is_stored_as_given():
    """Support customers are not all ASCII. Mangling or rejecting a name here would be
    a straightforward exclusion bug."""
    out = unwrap(await tools.register_customer("Ana Sofía Łukasz 田中", "ana@example.io"))
    assert out["status"] == "created"
    stored = await persistence.get_persistence().get_customer("ana@example.io")
    assert stored["name"] == "Ana Sofía Łukasz 田中"


async def test_an_absurdly_long_name_does_not_break_registration():
    """Nothing truncates, so this asserts it round-trips rather than erroring — a
    transcription glitch should not take out the registration path."""
    long_name = "Nilay " * 400
    out = unwrap(await tools.register_customer(long_name, "long@example.io"))
    assert out["status"] == "created"
    assert out["ticket_ref"].startswith("TKT-")


# --- Reference codes are read aloud on a phone call ------------------------------

def test_reference_codes_exclude_confusable_characters():
    """The alphabet deliberately omits O/0, I/1 and S/5, because these codes are read
    out on voice calls and typed back by hand. Someone re-rolling the alphabet for
    "more entropy" would reintroduce 'is that an O or a zero?' with no test failing.
    """
    confusable = set("O0I1S5")
    codes = [new_ticket_ref() for _ in range(500)]
    offenders = [c for c in codes if confusable & set(c.removeprefix("TKT-"))]
    assert not offenders, f"confusable characters in {offenders[:5]}"


def test_reference_codes_do_not_collide_in_a_realistic_batch():
    """Two tickets sharing a reference means one caller is handed another's handle."""
    codes = [new_ticket_ref() for _ in range(2000)]
    assert len(set(codes)) == len(codes), "ticket references collided"


def test_verification_tokens_are_four_digits():
    """The fixture accounts use 4-digit tokens; a self-registered account that got a
    different shape would be obviously 'the new kind' to anyone probing."""
    for _ in range(200):
        t = new_verification_token()
        assert len(t) == 4 and t.isdigit(), t


# --- Concurrency on a single session ---------------------------------------------

async def test_concurrent_writes_to_one_session_lose_nothing():
    """This app lets chat and voice run against the same session, and a user can
    double-send. Interleaved writes must not drop or duplicate a turn."""
    db = persistence.MemoryPersistence()
    persistence.set_persistence(db)
    await asyncio.gather(*[
        db.record_message("race-1", "user", f"m{i}", "chat") for i in range(50)
    ])

    rows = await db.messages("race-1")
    assert len(rows) == 50
    assert {r["content"] for r in rows} == {f"m{i}" for i in range(50)}


async def test_concurrent_registration_of_one_email_yields_one_account():
    """Two near-simultaneous attempts on one address must not mint two credentials.

    KNOWN LIMITATION, stated rather than hidden. `register_customer` reads
    (`get_customer`) and then writes (`upsert_customer`), and nothing holds a lock
    across the two. On `MemoryPersistence` that gap is not a gap: neither call ever
    truly suspends, so under a single-threaded event loop the pair is effectively
    atomic, and this test passes for a real reason.

    On Postgres it *is* a gap — there is a network round-trip in the middle. Two
    callers racing on the same brand-new address could both see "no account" and both
    mint a token; `email` is the primary key so only one row survives, but the loser is
    told a token that then does not work. The fix is an insert-if-absent
    (`ON CONFLICT DO NOTHING` plus a re-read) rather than an upsert, so that creation
    is decided by the database and not by the application.

    It needs two agents registering the identical unknown address within the same
    few milliseconds, so it is not on the demo path — but it is a real defect and this
    is where it is written down.
    """
    results = await asyncio.gather(
        *[tools.register_customer("Same Person", "dupe@example.io") for _ in range(5)],
        return_exceptions=True,
    )
    ok = [r["result"] for r in results if isinstance(r, dict) and r.get("ok")]
    created = [r for r in ok if r["status"] == "created"]
    rejected = [r for r in ok if r["status"] == "existing_account"]

    assert len(created) == 1, f"minted {len(created)} credentials for one address"
    assert len(rejected) == 4
    assert all(r["verification_token"] is None for r in rejected)

    db = persistence.get_persistence()
    assert (await db.get_customer("dupe@example.io"))["verification_token"] \
        == created[0]["verification_token"], "the issued token is not the stored one"
    assert len(await db.list_tickets()) == 1, "one registration, one ticket"


# --- Session isolation ------------------------------------------------------------

async def test_one_session_cannot_read_another_sessions_transcript():
    """The durable record is keyed by session. A leak here would mean one customer
    being shown another's support conversation."""
    db = persistence.MemoryPersistence()
    persistence.set_persistence(db)
    await db.record_message("sess-a", "user", "my card number is private", "chat")
    await db.record_message("sess-b", "user", "unrelated question", "chat")
    await db.record_trace("sess-a", {"message": "private"}, "chat")

    b_messages = await db.messages("sess-b")
    assert [m["content"] for m in b_messages] == ["unrelated question"]
    assert await db.traces("sess-b") == []

    # And an unknown session is empty rather than a wildcard over everything.
    assert await db.messages("no-such-session") == []
