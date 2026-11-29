"""Guardrail tests: the two failures free-text probing exposed.

1. Asked to "fix a double charge" with no amount stated, the agent took the account's
   MRR from the tier lookup and refunded THAT — a number nobody had confirmed was ever
   charged. A refund amount must come from data, not inference.

2. "Someone hacked my account" retrieved at 0.32, just under the grounding threshold,
   so a genuine security report got the generic "I don't have a grounded answer" reply.
   A safety rule that depends on a similarity score is not a safety rule."""
from __future__ import annotations

import pytest

from app.agent.graph import detect_escalation_intent
from app.agent.tools import ToolError, execute_action, get_recent_charges

# No module-level asyncio mark: this file mixes async tool tests with sync pattern
# tests, and pytest.ini runs asyncio in auto mode, so async tests are collected
# without it. A blanket mark would warn on every sync test here.


# --- Refund amounts must match a real charge -------------------------------------
async def test_refund_rejects_an_amount_with_no_matching_charge():
    """The original bug: $245 was the account's MRR, not a charge."""
    with pytest.raises(ToolError) as e:
        await execute_action("issue_refund", "ben@brightlabs.io", 245)
    assert "does not match any refundable charge" in str(e.value)
    assert "$40.00" in str(e.value), "the error must name the valid amounts"


async def test_refund_accepts_an_amount_matching_a_charge():
    out = await execute_action("issue_refund", "ben@brightlabs.io", 40)
    assert out["result"]["status"] == "completed"


async def test_refund_without_an_amount_is_refused_not_guessed():
    with pytest.raises(ToolError) as e:
        await execute_action("issue_refund", "ben@brightlabs.io", 0)
    assert "amount missing" in str(e.value).lower()


async def test_refund_refused_when_no_charges_exist():
    with pytest.raises(ToolError):
        await execute_action("issue_refund", "dan@freemail.com", 10)


async def test_charge_lookup_flags_same_day_duplicates():
    out = await get_recent_charges("ben@brightlabs.io")
    charges = out["result"]["charges"]
    assert len(charges) == 2
    assert all(c["possible_duplicate"] for c in charges)
    assert {c["amount_usd"] for c in charges} == {40.00}


async def test_charge_lookup_rejects_unknown_account():
    with pytest.raises(ToolError):
        await get_recent_charges("nobody@nowhere.com")


async def test_secondary_approval_still_applies_to_a_valid_charge():
    """ava's single charge is $7400 — a real charge, but far over the approval limit."""
    out = await execute_action("issue_refund", "ava@acme.com", 7400)
    assert out["result"]["status"] == "pending_secondary_approval"


# --- Safety escalation is deterministic, not score-dependent ----------------------
@pytest.mark.parametrize("message,kind", [
    ("I think someone hacked my account", "security_incident"),
    ("there are logins I don't recognise", "security_incident"),
    ("my card was stolen", "security_incident"),
    ("I got a phishing email pretending to be you", "security_incident"),
    ("this looks like unauthorized access", "security_incident"),
    ("let me talk to a human", "human_requested"),
    ("can you transfer me to an agent?", "human_requested"),
    ("I want to speak with a manager", "human_requested"),
    ("this is the third time I've contacted support", "repeat_contact"),
    ("nobody has helped me", "repeat_contact"),
])
def test_policy_mandated_escalations_are_detected(message, kind):
    found = detect_escalation_intent(message)
    assert found is not None, f"missed escalation intent in {message!r}"
    assert found[0] == kind


@pytest.mark.parametrize("message", [
    "How do refunds work on annual plans?",
    "What's the difference between pro and enterprise?",
    "I'd like a refund on my last charge",
    "Can I add more seats to my plan?",
])
def test_ordinary_questions_are_not_escalated(message):
    """Over-escalation makes the agent useless, so the patterns must stay tight."""
    assert detect_escalation_intent(message) is None


def test_security_escalation_message_is_appropriate():
    kind, reason, reply = detect_escalation_intent("someone hacked my account")
    assert kind == "security_incident"
    # It must not tell a breach victim we "don't have a grounded answer".
    assert "grounded" not in reply.lower()
    assert "security" in reply.lower()
    assert "password" in reply.lower() or "codes" in reply.lower()
