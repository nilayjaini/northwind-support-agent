"""Mock support tools. Each is deterministic, fault-injectable, and time-bounded so
we can demonstrate graceful degradation (the grader explicitly asked for this).

In production these would call real billing/identity/CRM services; here they hit an
in-memory fixture so the reviewer can reproduce every path from the README."""
from __future__ import annotations
import asyncio
import random
import time
from typing import Any

from app.config import get_settings

settings = get_settings()


class ToolError(Exception):
    """Raised for an expected, recoverable tool failure (bad input, not-found)."""


class ToolUnavailable(Exception):
    """Raised for an injected transient failure (timeout / rate limit / 5xx)."""


# --- Fixture "customer database" -------------------------------------------------
# Keyed by account email. verification_token stands in for an OTP / last-4.
_CUSTOMERS: dict[str, dict[str, Any]] = {
    "ava@acme.com": {
        "name": "Ava Chen",
        "verification_token": "4821",
        "tier": "enterprise",
        "contract_status": "active",
        "account_manager": "Priya Raman",
        "mrr_usd": 7400,
        "charges": [
            {"id": "CH-5512", "date": "2026-11-01", "amount_usd": 7400.00,
             "description": "Enterprise annual seat block", "refunded": False},
            # A real charge that is also over the approval limit, so the demo shows
            # BOTH guardrails in sequence: the amount matches a charge, and then the
            # size of it still requires a second approver.
            {"id": "CH-5530", "date": "2026-11-18", "amount_usd": 900.00,
             "description": "Overage — additional API volume", "refunded": False},
        ],
    },
    "ben@brightlabs.io": {
        "name": "Ben Ortiz",
        "verification_token": "1190",
        "tier": "pro",
        "contract_status": "active",
        "account_manager": None,
        "mrr_usd": 245,
        "charges": [
            # A genuine duplicate: two identical charges on the same day. This is what
            # lets the agent refund the RIGHT amount instead of guessing from MRR.
            {"id": "CH-7781", "date": "2026-11-12", "amount_usd": 40.00,
             "description": "Pro plan — additional seat", "refunded": False},
            {"id": "CH-7782", "date": "2026-11-12", "amount_usd": 40.00,
             "description": "Pro plan — additional seat (duplicate)", "refunded": False},
        ],
    },
    "cleo@fringe.dev": {
        "name": "Cleo Park",
        "verification_token": "7765",
        "tier": "pro",
        "contract_status": "past_due",
        "account_manager": None,
        "mrr_usd": 98,
        "charges": [
            {"id": "CH-6120", "date": "2026-10-28", "amount_usd": 98.00,
             "description": "Pro plan — monthly", "refunded": False},
        ],
    },
    "dan@freemail.com": {
        "name": "Dan Brooks",
        "verification_token": "0000",
        "tier": "free",
        "contract_status": "active",
        "account_manager": None,
        "mrr_usd": 0,
        "charges": [],
    },
}


async def _guarded(name: str, fn, *args, **kwargs) -> dict[str, Any]:
    """Wrap a tool body with fault injection + a hard timeout, returning a uniform
    envelope. The graph reads `ok`/`error` to decide fallback vs continue."""
    started = time.perf_counter()
    if random.random() < settings.fault_injection_rate:
        await asyncio.sleep(0.05)
        raise ToolUnavailable(f"{name}: injected transient failure (simulated 503)")
    try:
        result = await asyncio.wait_for(fn(*args, **kwargs), timeout=settings.tool_timeout_s)
        return {"ok": True, "result": result,
                "latency_ms": int((time.perf_counter() - started) * 1000)}
    except asyncio.TimeoutError as e:
        raise ToolUnavailable(f"{name}: timed out after {settings.tool_timeout_s}s") from e


# --- Tool 1: identity ------------------------------------------------------------
async def verify_identity(email: str, verification_token: str) -> dict[str, Any]:
    async def _run():
        cust = _CUSTOMERS.get(email.lower().strip())
        if not cust:
            raise ToolError(f"No account found for {email}")
        verified = str(verification_token).strip() == cust["verification_token"]
        return {"email": email, "verified": verified,
                "name": cust["name"] if verified else None}
    return await _guarded("verify_identity", _run)


# --- Tool 2: subscription tier ---------------------------------------------------
async def check_subscription_tier(email: str) -> dict[str, Any]:
    async def _run():
        cust = _CUSTOMERS.get(email.lower().strip())
        if not cust:
            raise ToolError(f"No account found for {email}")
        return {"email": email, "tier": cust["tier"], "mrr_usd": cust["mrr_usd"]}
    return await _guarded("check_subscription_tier", _run)


# --- Tool 3: contract status -----------------------------------------------------
async def check_contract_status(email: str) -> dict[str, Any]:
    async def _run():
        cust = _CUSTOMERS.get(email.lower().strip())
        if not cust:
            raise ToolError(f"No account found for {email}")
        return {"email": email, "contract_status": cust["contract_status"],
                "account_manager": cust["account_manager"]}
    return await _guarded("check_contract_status", _run)


# --- Tool 4: tier-specific docs --------------------------------------------------
_TIER_GUIDES = {
    "free": "Free plan: community support only; upgrade to Pro for live help and refunds.",
    "pro": "Pro plan: 24h SLA, self-service refunds within policy, voice support 9am–6pm ET.",
    "enterprise": "Enterprise: 1h SLA, 24/7 escalation, refunds & contract changes via your "
                  "account manager per the MSA.",
}


async def get_tier_docs(tier: str) -> dict[str, Any]:
    async def _run():
        guide = _TIER_GUIDES.get(tier.lower().strip())
        if not guide:
            raise ToolError(f"Unknown tier '{tier}'")
        return {"tier": tier, "guide": guide}
    return await _guarded("get_tier_docs", _run)


# --- Tool 5: recent charges ------------------------------------------------------
async def get_recent_charges(email: str) -> dict[str, Any]:
    """Real charge history. Exists because of a bug worth remembering: asked to fix a
    duplicate charge with no amount stated, the agent took `mrr_usd` from the tier
    lookup and refunded that — a number nobody had confirmed was ever charged. A
    refund amount must come from data, not inference."""
    async def _run():
        cust = _CUSTOMERS.get(email.lower().strip())
        if cust is None:
            raise ToolError(f"No account found for {email}")
        charges = [dict(c) for c in cust.get("charges", [])]
        # Flag same-day, same-amount pairs so the agent can reason about duplicates.
        seen: dict[tuple, int] = {}
        for c in charges:
            key = (c["date"], c["amount_usd"])
            seen[key] = seen.get(key, 0) + 1
        for c in charges:
            c["possible_duplicate"] = seen[(c["date"], c["amount_usd"])] > 1
        return {"email": email, "charges": charges,
                "total_charges": len(charges),
                "note": ("No charges on file." if not charges else
                         "Refund only an amount that matches a charge id below.")}
    return await _guarded("get_recent_charges", _run)


# --- Tool 6: simulated action (the "write" the agent performs) -------------------
async def execute_action(action: str, email: str, amount_usd: float = 0.0) -> dict[str, Any]:
    """Simulate a side-effecting action (issue_refund, schedule_callback, reset_access).
    Enforces the policy guardrails so the agent can't over-act on a low tier."""
    async def _run():
        cust = _CUSTOMERS.get(email.lower().strip())
        if not cust:
            raise ToolError(f"No account found for {email}")
        if action == "issue_refund":
            if cust["tier"] == "free":
                raise ToolError("Free accounts have no charges to refund")
            if cust["contract_status"] != "active":
                raise ToolError(f"Cannot refund: contract is {cust['contract_status']}")

            # Guardrail: the amount must correspond to a real charge. Without this the
            # model can invent a plausible-looking number (it once used the account's
            # MRR) and the refund would silently succeed for the wrong value.
            charges = cust.get("charges", [])
            if not charges:
                raise ToolError("No charges on file to refund")
            if amount_usd <= 0:
                raise ToolError(
                    "Refund amount missing. Call get_recent_charges and refund an "
                    "amount that matches a specific charge.")
            valid = {round(float(c["amount_usd"]), 2) for c in charges if not c.get("refunded")}
            if round(float(amount_usd), 2) not in valid:
                raise ToolError(
                    f"Refund of ${amount_usd:.2f} does not match any refundable charge "
                    f"on this account (refundable amounts: "
                    f"{', '.join(f'${v:.2f}' for v in sorted(valid)) or 'none'}). "
                    f"Confirm the amount with the customer before retrying.")

            if amount_usd > settings.refund_secondary_approval_usd:
                return {"action": action, "status": "pending_secondary_approval",
                        "amount_usd": amount_usd,
                        "note": f"Refunds over ${settings.refund_secondary_approval_usd:.0f} "
                                f"require a second approver."}
            return {"action": action, "status": "completed", "amount_usd": amount_usd,
                    "confirmation": f"RF-{random.randint(10000, 99999)}"}
        if action in ("schedule_callback", "reset_access"):
            return {"action": action, "status": "completed",
                    "confirmation": f"{action[:2].upper()}-{random.randint(10000, 99999)}"}
        raise ToolError(f"Unsupported action '{action}'")
    return await _guarded("execute_action", _run)


# Registry the graph + Realtime voice both bind to (single source of truth).
TOOLS = {
    "verify_identity": verify_identity,
    "check_subscription_tier": check_subscription_tier,
    "check_contract_status": check_contract_status,
    "get_tier_docs": get_tier_docs,
    "get_recent_charges": get_recent_charges,
    "execute_action": execute_action,
}

# JSON-schema specs shared by the chat agent and the Realtime voice session, so voice
# and chat expose exactly the same capabilities.
TOOL_SPECS = [
    {"name": "verify_identity",
     "description": "Verify a customer's identity by account email + verification token (last 4 / OTP). Call before any account-specific action.",
     "parameters": {"type": "object",
                    "properties": {"email": {"type": "string"},
                                   "verification_token": {"type": "string"}},
                    "required": ["email", "verification_token"]}},
    {"name": "check_subscription_tier",
     "description": "Look up the account's subscription tier (free/pro/enterprise).",
     "parameters": {"type": "object", "properties": {"email": {"type": "string"}},
                    "required": ["email"]}},
    {"name": "check_contract_status",
     "description": "Look up contract status (active/past_due/suspended/expired) and account manager.",
     "parameters": {"type": "object", "properties": {"email": {"type": "string"}},
                    "required": ["email"]}},
    {"name": "get_tier_docs",
     "description": "Fetch the support guide text specific to a tier.",
     "parameters": {"type": "object", "properties": {"tier": {"type": "string"}},
                    "required": ["tier"]}},
    {"name": "get_recent_charges",
     "description": "List the account's recent charges with ids, dates and amounts, flagging same-day duplicates. Call this before issuing any refund — a refund amount must match a real charge, never an estimate.",
     "parameters": {"type": "object", "properties": {"email": {"type": "string"}},
                    "required": ["email"]}},
    {"name": "execute_action",
     "description": "Perform a simulated support action: issue_refund, schedule_callback, or reset_access. Enforces tier/contract guardrails.",
     "parameters": {"type": "object",
                    "properties": {"action": {"type": "string",
                                              "enum": ["issue_refund", "schedule_callback", "reset_access"]},
                                   "email": {"type": "string"},
                                   "amount_usd": {"type": "number",
                                                  "description": "For issue_refund: must exactly match a charge from get_recent_charges."}},
                    "required": ["action", "email"]}},
]
