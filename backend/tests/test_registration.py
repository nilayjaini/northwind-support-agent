"""Registration tests.

The directory used to be four hardcoded accounts, so a caller who wasn't one of them
hit a dead end — the single thing that made the demo feel scripted. `register_customer`
closes that, and it is the only tool that MINTS a credential, so it gets the most
adversarial tests in the suite.
"""
from __future__ import annotations

import pytest

from app.agent.tools import (ToolError, execute_action, register_customer,
                             verify_identity, check_subscription_tier)
from app.persistence import get_persistence


async def test_unknown_caller_gets_an_account_a_token_and_a_ticket():
    out = await register_customer("Nina Patel", "nina@newco.io", session_id="s-reg")
    r = out["result"]
    assert r["status"] == "created"
    assert r["email"] == "nina@newco.io"
    assert len(r["verification_token"]) == 4 and r["verification_token"].isdigit()
    assert r["ticket_ref"].startswith("TKT-")
    assert r["tier"] == "free", "a self-registered account must not start on a paid tier"


async def test_the_issued_token_actually_verifies():
    """A token that doesn't work is worse than no token — the caller is told to keep
    something useless. This asserts the round trip, not just that a string came back."""
    issued = (await register_customer("Nina Patel", "nina@newco.io"))["result"]
    ok = await verify_identity("nina@newco.io", issued["verification_token"])
    assert ok["result"]["verified"] is True
    assert ok["result"]["name"] == "Nina Patel"

    bad = await verify_identity("nina@newco.io", "0001")
    assert bad["result"]["verified"] is False


async def test_registering_an_existing_email_does_not_mint_a_token():
    """Account takeover. If registration re-issues a token for a known address, anyone
    who types a customer's email is handed the exact credential they were supposed to
    prove they already had. This is the single most important assertion in the file."""
    out = await register_customer("Not Ben", "ben@brightlabs.io")
    r = out["result"]
    assert r["status"] == "existing_account"
    assert r["verification_token"] is None

    # And the real account is untouched: the original token still works, the attacker's
    # name was not written over the real one.
    still = await verify_identity("ben@brightlabs.io", "1190")
    assert still["result"]["verified"] is True
    assert still["result"]["name"] == "Ben Ortiz"


async def test_existing_email_match_is_case_and_space_insensitive():
    """An attacker shouldn't get a second account — or a token — by changing the case
    or padding the address."""
    out = await register_customer("Not Ben", "  BEN@BrightLabs.IO  ")
    assert out["result"]["status"] == "existing_account"
    assert out["result"]["verification_token"] is None


@pytest.mark.parametrize("bad", ["not-an-email", "a@b", "", "   ", "no@domain", "@x.io"])
async def test_malformed_emails_are_refused(bad):
    with pytest.raises(ToolError):
        await register_customer("Real Name", bad)


async def test_a_name_is_required():
    with pytest.raises(ToolError):
        await register_customer("", "someone@newco.io")


async def test_new_account_is_free_tier_so_refunds_are_still_refused():
    """Registration must not become a way around the tier guardrails."""
    await register_customer("Nina Patel", "nina@newco.io")
    assert (await check_subscription_tier("nina@newco.io"))["result"]["tier"] == "free"
    with pytest.raises(ToolError) as e:
        await execute_action("issue_refund", "nina@newco.io", 40)
    assert "free" in str(e.value).lower()


async def test_registration_is_visible_to_the_operator():
    """The point of persisting it: a human can see who called in and find the ticket."""
    await register_customer("Nina Patel", "nina@newco.io", session_id="s-vis")
    db = get_persistence()

    customers = await db.list_customers()
    nina = next(c for c in customers if c["email"] == "nina@newco.io")
    assert nina["source"] == "self_registered"
    seeded = [c for c in customers if c["source"] == "fixture"]
    assert len(seeded) == 4, "demo accounts stay distinguishable from real callers"

    tickets = await db.list_tickets()
    assert any(t["customer_email"] == "nina@newco.io"
               and t["kind"] == "registration" for t in tickets)

    # The conversation is linked to the account, which is what lets the console show
    # whose transcript it is.
    convs = {c["session_id"]: c for c in await db.list_conversations()}
    assert convs["s-vis"]["customer_email"] == "nina@newco.io"


async def test_verification_links_an_existing_account_to_the_conversation():
    await verify_identity("ben@brightlabs.io", "1190", session_id="s-link")
    convs = {c["session_id"]: c for c in await get_persistence().list_conversations()}
    assert convs["s-link"]["customer_email"] == "ben@brightlabs.io"


async def test_a_failed_verification_does_not_link_the_account():
    """Otherwise a wrong token still reveals, in the console, that someone was probing
    that account from this session — and worse, a later tool could trust the link."""
    await verify_identity("ben@brightlabs.io", "9999", session_id="s-nolink")
    convs = {c["session_id"]: c for c in await get_persistence().list_conversations()}
    assert convs.get("s-nolink", {}).get("customer_email") is None
