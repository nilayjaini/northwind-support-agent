"""Tool-layer tests: guardrails, business errors, and transient-failure handling.
No API key required — the tools run against the in-memory fixture."""
import pytest

from app.config import get_settings
from app.agent import tools
from app.agent.tools import (
    verify_identity, check_subscription_tier, check_contract_status,
    execute_action, ToolError, ToolUnavailable,
)

pytestmark = pytest.mark.asyncio
settings = get_settings()


async def test_verify_identity_success():
    out = await verify_identity("ava@acme.com", "4821")
    assert out["ok"] and out["result"]["verified"] is True
    assert out["result"]["name"] == "Ava Chen"


async def test_verify_identity_wrong_token():
    out = await verify_identity("ava@acme.com", "0000")
    assert out["result"]["verified"] is False


async def test_verify_identity_unknown_account():
    with pytest.raises(ToolError):
        await verify_identity("nobody@nowhere.com", "1234")


async def test_tier_and_contract_lookup():
    tier = await check_subscription_tier("ben@brightlabs.io")
    assert tier["result"]["tier"] == "pro"
    contract = await check_contract_status("cleo@fringe.dev")
    assert contract["result"]["contract_status"] == "past_due"


async def test_refund_blocked_on_free_tier():
    with pytest.raises(ToolError):
        await execute_action("issue_refund", "dan@freemail.com", 20)


async def test_refund_blocked_when_not_active():
    # cleo is past_due → refund must be refused by the guardrail.
    with pytest.raises(ToolError):
        await execute_action("issue_refund", "cleo@fringe.dev", 20)


async def test_refund_requires_secondary_approval_over_limit():
    # $900 matches a real charge (CH-5530), so it clears the amount guardrail and is
    # then stopped by the approval limit — both guardrails, in order.
    out = await execute_action("issue_refund", "ava@acme.com", 900)
    assert out["result"]["status"] == "pending_secondary_approval"
    assert out["result"]["amount_usd"] == 900


async def test_refund_completes_within_limit():
    out = await execute_action("issue_refund", "ben@brightlabs.io", 40)
    assert out["result"]["status"] == "completed"
    assert out["result"]["confirmation"].startswith("RF-")


async def test_fault_injection_raises_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "fault_injection_rate", 1.0)
    with pytest.raises(ToolUnavailable):
        await verify_identity("ava@acme.com", "4821")
    monkeypatch.setattr(settings, "fault_injection_rate", 0.0)
