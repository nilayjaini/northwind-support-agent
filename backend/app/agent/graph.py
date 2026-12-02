"""The orchestration graph (LangGraph StateGraph).

Flow:
    retrieve ──► route ──┬─► escalate ─► END          (low confidence / out of scope)
                         └─► agent ⇄ tools ─► END     (tool-calling reasoning loop)

`agent` is a single *streaming* OpenAI turn: it either emits answer tokens (final) or
accumulates tool-call deltas (→ tools), never both as a billed double call. `tools`
executes the mock support tools and loops back until the model stops asking for tools
or the step cap forces a final answer with tools disabled.

Every node emits UI events (step, retrieval, prompt, tool.start/end, token, final)
through an asyncio.Queue so the SSE route can stream live status, transcripts and cost
without the graph knowing anything about HTTP.

A hand-rolled state machine was allowed by the brief; LangGraph is used because it makes
the control flow, the escalation edge and the step cap explicit and inspectable."""
from __future__ import annotations
import asyncio
import contextvars
import json
import logging
import re
import time
from typing import Any

from langgraph.graph import StateGraph, END

from app.config import get_settings
from app.agent.state import AgentState
from app.agent.tools import TOOLS, TOOL_SPECS, SESSION_AWARE, ToolError, ToolUnavailable
from app.persistence import get_persistence, new_ticket_ref
from app.llm import stream_turn
from app.rag.store import get_store

log = logging.getLogger("support.graph")

settings = get_settings()

MAX_TOOL_STEPS = 6          # hard cap on tool executions per request
MAX_AGENT_TURNS = 8         # hard cap on LLM turns per request (belt and braces)

# Customer-facing text for the worst case: both providers unreachable.
HARD_FAILURE_ANSWER = (
    "I'm having trouble reaching our systems right now, so I don't want to guess at an "
    "answer. I've logged this and a human specialist will pick it up — your conversation "
    "and anything you've already told me are saved."
)

# Event sink: nodes emit UI events here; the route drains it. contextvar keeps it
# per-request so concurrent sessions never cross streams.
_emit_q: contextvars.ContextVar[asyncio.Queue] = contextvars.ContextVar("emit_q")


async def emit(event: dict[str, Any]) -> None:
    q = _emit_q.get(None)
    if q is not None:
        await q.put(event)


SYSTEM_PROMPT = """You are Northwind's customer-support agent. You are grounded, cautious, and action-oriented.

Rules:
- Answer ONLY from the retrieved support policies provided in context. If the policies do
  not cover the question, say so and escalate — never invent policy.
- If a lookup comes back "No account found", the caller is new. Ask for their full
  name and email, then call register_customer. Give them the verification token and the
  ticket reference exactly as the tool returned them, and tell them to keep the token
  for future contacts. Never invent a token, and never call register_customer for an
  email that already has an account — issuing a fresh token to whoever types a known
  address is account takeover.
- For any account-specific request (billing, refunds, access, seats, callbacks) follow
  this verification chain IN ORDER, and do not skip a step:
    1. verify_identity          — never act on an unverified account
    2. check_subscription_tier  — what the customer is entitled to
    3. check_contract_status    — whether the account is in good standing
    4. get_tier_docs            — the guide for THAT tier, so your answer matches their plan
    5. get_recent_charges       — BEFORE any refund, to find the actual charge
    6. execute_action           — only once the steps above support it
- NEVER invent a refund amount. It must match a charge from get_recent_charges. If the
  customer didn't name an amount, call get_recent_charges and either use the matching
  charge or ask them which one they mean. An account's MRR is not a refund amount.
  You may call steps 2-4 together in one turn. Cite the tier guide when it changes the
  outcome (for example, a free account that cannot be refunded).
- Use execute_action for the actual change (issue_refund / schedule_callback / reset_access).
  Respect the guardrails the tool enforces; if it returns pending_secondary_approval or an
  error, explain that to the customer rather than retrying blindly.
- If a tool is unavailable, say plainly what you could not check and what happens next.
  Never pretend an action succeeded.
- Escalate to a human for: security incidents, contract/MSA changes, refunds over the
  approval limit, failed verification, or anything out of scope.
- Keep replies concise and specific. Cite the policy you relied on."""

_PREVIEW_CHARS = 600

# Deterministic escalation intents, checked BEFORE the model sees the turn.
#
# Why patterns and not the LLM: the support policy says a security report or an
# explicit request for a human must escalate every time. Leaving that to retrieval
# scores failed in testing — "someone hacked my account" scored 0.32, just under the
# grounding threshold, so a genuine security incident was answered with the generic
# "I don't have a grounded answer" line. A safety rule that fires 97% of the time is
# not a safety rule, and this path also costs nothing and adds no latency.
_ESCALATION_INTENTS: list[tuple[str, re.Pattern, str, str]] = [
    (
        "security_incident",
        re.compile(r"\b(hack(ed|ing)?|breach(ed)?|compromis(ed|e)|stolen|phish(ing|ed)?|"
                   r"unauthori[sz]ed|fraud(ulent)?|someone (else )?(is )?(in|accessed|logged)|"
                   r"logins? i don'?t recogni[sz]e|identity theft)\b", re.I),
        "Reported security incident — policy requires immediate human escalation.",
        "That sounds like a possible security incident, and I'm treating it as urgent. "
        "I'm escalating you straight to our security team rather than handling it here. "
        "In the meantime, don't share any codes or passwords with anyone — including me.",
    ),
    (
        "human_requested",
        re.compile(r"\b(speak|talk|connect|transfer|escalate)\s+(to|with|me to)?\s*"
                   r"(a |an )?(human|person|agent|manager|supervisor|someone real)\b|"
                   r"\b(real person|human being)\b", re.I),
        "Customer explicitly asked for a human.",
        "Of course — I'm handing you to a human specialist now. Everything from this "
        "conversation goes with you, so you won't need to repeat yourself.",
    ),
    (
        "repeat_contact",
        re.compile(r"\b((second|third|fourth|\d+(st|nd|rd|th))\s+time|again and again|"
                   r"nobody (has )?(helped|responded)|no one (has )?(helped|responded)|"
                   r"still (not|haven'?t been) (fixed|resolved|helped))\b", re.I),
        "Repeat contact with an unresolved issue — policy routes to a human.",
        "I'm sorry — you shouldn't have had to chase this. I'm escalating you to a "
        "specialist who can see the full history and take ownership of it.",
    ),
]


def detect_escalation_intent(message: str) -> tuple[str, str, str] | None:
    """Return (kind, reason, customer_message) when policy mandates escalation."""
    for kind, pattern, reason, reply in _ESCALATION_INTENTS:
        if pattern.search(message):
            return kind, reason, reply
    return None


# Signals that a turn is an ACCOUNT REQUEST rather than a policy question.
#
# Why this is needed, from a failure on a live run: a brand-new caller said "I was
# charged for something I did not order. My email is …". Retrieval scored 0.31 — the
# policy corpus has nothing about *this* customer — so the grounding gate escalated
# before the agent could run a single tool. Registration was unreachable, and so was
# every naturally-phrased billing request; only questions worded like the policy docs
# got service.
#
# The grounding gate exists to stop the model inventing POLICY. It was being used to
# decide whether to serve the customer at all, which is a different question. An
# account request goes to the agent even on weak retrieval: the tools enforce identity,
# tier, contract and amount guardrails themselves, and the prompt still forbids stating
# uncited policy.
_ACTION_INTENT = re.compile(
    r"(?:[^@\s]+@[^@\s.]+\.[^@\s]{2,})"                 # an email address
    r"|\b(refund|charged?|charge|billed?|billing|invoice|payment|double[- ]charge"
    r"|duplicate charge|cancel|subscription|upgrade|downgrade|seat|plan"
    r"|my (account|plan|tier|card|access)|reset (my )?(access|password)"
    r"|call ?back|register|sign ?up|create an account|new account|open an account"
    r"|verification token|my token|ticket number|reference number)\b",
    re.I)


def detect_action_intent(message: str) -> bool:
    """True when the turn is about THIS customer's account, not about policy."""
    return bool(_ACTION_INTENT.search(message or ""))


# A question we asked that was fishing for identifying information. Deliberately
# narrow: "anything else I can help with?" must NOT match, or an out-of-scope question
# asked straight after it would stop escalating.
_ASKED_FOR_DETAILS = re.compile(
    r"\b(name|e-?mail|address|verification token|token|account|reference|ticket)\b",
    re.I)


def detect_continuation(messages: list[dict]) -> bool:
    """True when this turn is the answer to a question the agent just asked.

    Found in production, and it broke the headline flow. An unknown caller gives their
    email, `verify_identity` fails, the agent asks for their full name — and the reply
    ("My name is Test Caller") carries no email and no billing word, so action intent
    is false and the policy corpus has nothing like it. Retrieval scored 0.26, the
    router escalated, and registration became unreachable in the one phrasing a real
    caller would use. The agent asked a question and then refused to hear the answer.

    The router grades each message as if it arrived cold. A reply is not a standalone
    request and must not be graded as one, so look at what we last said: if we asked
    for identifying details, whatever comes back is that answer.
    """
    for m in reversed(messages[:-1]):          # skip the current user turn
        if m.get("role") != "assistant":
            continue
        text = m.get("content") or ""
        if not isinstance(text, str) or not text.strip():
            continue                            # tool-call turns carry no prose
        return "?" in text and bool(_ASKED_FOR_DETAILS.search(text))
    return False


def _redact(messages: list[dict]) -> list[dict[str, str]]:
    """Truncated, serialisable copy of the prompt for the observability drawer.
    Previews only — we never ship a raw key or an unbounded context blob to the client."""
    out = []
    for m in messages:
        content = m.get("content") or ""
        if not isinstance(content, str):
            content = json.dumps(content)
        if m.get("tool_calls"):
            names = ", ".join(tc["function"]["name"] for tc in m["tool_calls"])
            content = (content + f"\n→ requested tools: {names}").strip()
        out.append({
            "role": m.get("role", "?"),
            "content": content[:_PREVIEW_CHARS] + ("…" if len(content) > _PREVIEW_CHARS else ""),
            "chars": str(len(content)),
        })
    return out


def _build_prompt(state: AgentState) -> list[dict]:
    context = "\n\n".join(f"[{c['source']}] {c['snippet']}" for c in state.get("citations", []))
    prompt = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": f"Retrieved support policies:\n{context}"},
    ]
    # Reached the agent on an account request despite weak retrieval. Say so, so the
    # model uses tools and asks questions instead of filling the gap with invented
    # policy — the exact risk the grounding gate was protecting against.
    if not state.get("grounded"):
        prompt.append({"role": "system", "content":
                       "NOTE: retrieval was weak for this turn, so the policies above may "
                       "not cover it. Handle the account request with tools and plain "
                       "questions. Do NOT state any policy, limit, timeframe or entitlement "
                       "you cannot cite from the text above — if the answer depends on "
                       "policy you don't have, say so and escalate."})
    return [*prompt, *state.get("messages", [])]


# --- Nodes -----------------------------------------------------------------------
async def retrieve(state: AgentState) -> dict:
    t0 = time.perf_counter()
    await emit({"type": "step", "node": "retrieve", "status": "running"})

    # Safety routing is checked up front: a security report must escalate whether or
    # not the policy corpus happens to retrieve well for it.
    intent = detect_escalation_intent(state["user_message"])
    intent_patch = {
        "action_intent": detect_action_intent(state["user_message"]),
        "continuation": detect_continuation(state.get("messages") or []),
    }
    if intent:
        kind, reason, reply = intent
        intent_patch |= {"escalation_kind": kind, "escalation_reason": reason,
                         "escalation_message": reply}
    try:
        hits = await get_store().search(state["user_message"])
    except Exception as e:  # retrieval is best-effort; a dead index must not 500 the turn
        await emit({"type": "step", "node": "retrieve", "status": "error", "error": str(e)[:200]})
        return {**intent_patch, "citations": [], "max_score": 0.0, "grounded": False,
                "degraded": True, "degraded_reason": f"retrieval unavailable: {type(e).__name__}"}
    max_score = hits[0]["score"] if hits else 0.0
    grounded = max_score >= settings.confidence_threshold
    await emit({"type": "retrieval", "citations": hits, "max_score": max_score,
                "grounded": grounded, "latency_ms": int((time.perf_counter() - t0) * 1000)})
    return {**intent_patch, "citations": hits, "max_score": max_score, "grounded": grounded}


def route(state: AgentState) -> str:
    """Three gates, in order.

    1. Policy-mandated escalation (security, human requested, repeat contact) — a
       deterministic check that fires regardless of retrieval score.
    2. Good retrieval — answer it.
    3. Weak retrieval. This used to escalate unconditionally, which quietly refused
       service to every naturally-phrased account request: "I was charged for
       something I did not order" retrieves at 0.31, because the policy corpus has
       nothing about one specific customer's charges. An account request goes to the
       agent anyway — the tools enforce identity, tier, contract and amount rules on
       their own, and _build_prompt tells the model not to state uncited policy.
    4. Weak retrieval, and the turn is the answer to a question we just asked. A reply
       graded as if it arrived cold scores near zero — "My name is Test Caller" looks
       like nothing in the policy corpus — so the agent asked for a name and then
       escalated the caller for giving one. Found on the deployed service.

    Only a turn that is none of these is genuinely out of scope.
    """
    if state.get("escalation_kind"):
        return "escalate"
    if state.get("grounded"):
        return "agent"
    if state.get("action_intent") or state.get("continuation"):
        return "agent"
    return "escalate"


async def escalate(state: AgentState) -> dict:
    """Hand off to a human. The wording matters: telling someone reporting a breach
    that we 'don't have a grounded answer' reads as indifference, so a policy-mandated
    escalation carries its own message."""
    kind = state.get("escalation_kind")
    if kind:
        reason = state.get("escalation_reason") or f"Policy escalation: {kind}"
        msg = state.get("escalation_message") or ""
    else:
        reason = (f"Retrieval confidence {state.get('max_score', 0):.2f} below "
                  f"threshold {settings.confidence_threshold:.2f} (out of scope).")
        msg = ("I don't have a grounded answer for that in our support policies, so I'm "
               "escalating you to a human specialist who can help. You'll keep this session.")
    await emit({"type": "step", "node": "escalate", "status": "running"})

    # Every escalation gets a reference the customer can quote and a human can look up.
    # Minted here, not by the model: a handoff reference that the LLM might forget to
    # create — or might make up — is worse than none at all.
    ticket_ref = None
    try:
        ticket = await get_persistence().create_ticket(
            new_ticket_ref(), state.get("session_id"), None,
            (state.get("user_message") or "Escalation")[:200], kind or "out_of_scope")
        ticket_ref = ticket["ref"]
        msg = f"{msg.strip()} Your reference is {ticket_ref} — quote it and the next "
        msg += "person will see this whole conversation."
    except Exception as e:  # noqa: BLE001 - bookkeeping must never block the handoff
        log.warning("escalation ticket could not be created: %s", e)

    await emit({"type": "escalation", "reason": reason,
                "kind": kind or "out_of_scope", "ticket_ref": ticket_ref})
    for word in msg.split(" "):
        await emit({"type": "token", "text": word + " "})
    return {"escalated": True, "escalation_reason": reason,
            "escalation_kind": kind or "out_of_scope", "ticket_ref": ticket_ref,
            "answer": msg.strip()}


async def agent(state: AgentState) -> dict:
    """One streaming LLM turn with tool access.

    Emits answer tokens live. If the model asks for tools instead, the partial content
    is retracted from the UI (`token.reset`) and the calls are handed to the tools node."""
    await emit({"type": "step", "node": "agent", "status": "running"})

    steps = len(state.get("tool_events", []))
    turns = state.get("agent_turns", 0)
    # Step cap: once hit, re-run with tools disabled so the model must conclude.
    force_final = steps >= MAX_TOOL_STEPS or turns >= MAX_AGENT_TURNS - 1
    offered = None if force_final else TOOL_SPECS
    if force_final and steps >= MAX_TOOL_STEPS:
        await emit({"type": "notice",
                    "text": f"Tool step cap ({MAX_TOOL_STEPS}) reached — summarising with what we have."})

    messages = _build_prompt(state)
    await emit({"type": "prompt", "node": "agent", "model": settings.chat_model,
                "messages": _redact(messages),
                "tools_offered": [t["name"] for t in (offered or [])]})

    emitted = {"any": False}

    async def on_token(text: str) -> None:
        emitted["any"] = True
        await emit({"type": "token", "text": text})

    async def on_retry(attempt: int, err: str) -> None:
        # Discard anything already painted so a retry never leaves half a sentence.
        if emitted["any"]:
            await emit({"type": "token.reset"})
            emitted["any"] = False
        await emit({"type": "retry", "attempt": attempt, "error": err, "node": "agent"})

    turn = await stream_turn(messages, temperature=0.2, tools=offered,
                             on_token=on_token, on_retry=on_retry)

    patch: dict = {
        "agent_turns": turns + 1,
        "prompt_tokens": state.get("prompt_tokens", 0) + turn.prompt_tokens,
        "completion_tokens": state.get("completion_tokens", 0) + turn.completion_tokens,
        "cost_usd": state.get("cost_usd", 0.0) + turn.cost_usd,
        "provider": turn.provider,
        "model": turn.model,
        "prompt_traces": [{"node": "agent", "model": turn.model, "provider": turn.provider,
                           "messages": _redact(messages),
                           "tools_offered": [t["name"] for t in (offered or [])]}],
    }
    if turn.degraded:
        patch["degraded"] = True
        patch["degraded_reason"] = turn.degraded_reason or "fell back to secondary provider"

    if turn.tool_calls:
        if emitted["any"]:
            # Model narrated before deciding to call tools — retract the preamble.
            await emit({"type": "token.reset"})
        patch["messages"] = state.get("messages", []) + [{
            "role": "assistant", "content": turn.content or None,
            "tool_calls": turn.tool_calls}]
        patch["pending_tool_calls"] = turn.tool_calls
    else:
        patch["messages"] = state.get("messages", []) + [
            {"role": "assistant", "content": turn.content}]
        patch["answer"] = turn.content
        patch["pending_tool_calls"] = []
        if not emitted["any"] and turn.content:
            # Fallback provider doesn't stream — paint the answer so the UI still fills.
            await emit({"type": "token", "text": turn.content})
    return patch


async def run_tools(state: AgentState) -> dict:
    """Execute the requested tools, streaming start/end per call. A tool failure is
    reported back to the model as a tool message so it can adapt, never raised."""
    events: list = []
    tool_messages: list = []
    degraded = False
    degraded_reason: str | None = None

    for tc in state.get("pending_tool_calls", []):
        fn = tc["function"]["name"]
        try:
            args = json.loads(tc["function"]["arguments"] or "{}")
        except json.JSONDecodeError:
            args = {}
        await emit({"type": "tool.start", "name": fn, "args": args})
        t0 = time.perf_counter()

        if fn not in TOOLS:
            status, result, err = "error", {"error": f"unknown tool '{fn}'"}, f"unknown tool '{fn}'"
        else:
            try:
                call_args = dict(args)
                if fn in SESSION_AWARE:
                    # Server-injected. Popped first so a model that hallucinates a
                    # session_id cannot bind or read another conversation's account.
                    call_args.pop("session_id", None)
                    call_args["session_id"] = state.get("session_id")
                out = await TOOLS[fn](**call_args)
                status, result, err = "ok", out.get("result", out), None
            except ToolUnavailable as e:        # transient → degrade gracefully
                status, result, err = "error", {"error": str(e), "retryable": True}, str(e)
                degraded, degraded_reason = True, str(e)
            except ToolError as e:              # expected business error → tell the model
                status, result, err = "error", {"error": str(e)}, str(e)
            except TypeError as e:              # model sent the wrong arguments
                status, result, err = "error", {"error": f"bad arguments: {e}"}, f"bad arguments: {e}"

        latency = int((time.perf_counter() - t0) * 1000)
        events.append({"name": fn, "status": status, "args": args, "result": result,
                       "latency_ms": latency, "error": err})
        await emit({"type": "tool.end", "name": fn, "status": status,
                    "result": result, "latency_ms": latency, "error": err})
        tool_messages.append({"role": "tool", "tool_call_id": tc["id"],
                              "content": json.dumps(result)})

    patch: dict = {
        "tool_events": events,
        "messages": state.get("messages", []) + tool_messages,
        "pending_tool_calls": [],
    }
    if degraded:
        patch["degraded"] = True
        patch["degraded_reason"] = degraded_reason
    return patch


# --- Graph assembly --------------------------------------------------------------
def build_graph():
    g = StateGraph(AgentState)
    g.add_node("retrieve", retrieve)
    g.add_node("agent", agent)
    g.add_node("tools", run_tools)
    g.add_node("escalate", escalate)

    g.set_entry_point("retrieve")
    g.add_conditional_edges("retrieve", route, {"agent": "agent", "escalate": "escalate"})
    g.add_conditional_edges("agent",
                            lambda s: "tools" if s.get("pending_tool_calls") else "end",
                            {"tools": "tools", "end": END})
    g.add_edge("tools", "agent")
    g.add_edge("escalate", END)
    return g.compile()


GRAPH = build_graph()


def _final_event(state: dict, latency_ms: int) -> dict:
    return {
        "type": "final",
        "answer": state.get("answer", ""),
        "escalated": state.get("escalated", False),
        "ticket_ref": state.get("ticket_ref"),
        "grounded": state.get("grounded", False),
        "max_score": state.get("max_score", 0.0),
        "citations": state.get("citations", []),
        "tool_events": state.get("tool_events", []),
        "prompt_traces": state.get("prompt_traces", []),
        "degraded": state.get("degraded", False),
        "degraded_reason": state.get("degraded_reason"),
        "latency_ms": latency_ms,
        "usage": {
            "prompt_tokens": state.get("prompt_tokens", 0),
            "completion_tokens": state.get("completion_tokens", 0),
            "cost_usd": round(state.get("cost_usd", 0.0), 6),
            "provider": state.get("provider", settings.llm_provider),
            "model": state.get("model", settings.chat_model),
        },
    }


async def stream_run(session_id: str, user_message: str, history: list[dict]):
    """Run the graph and yield UI events as they happen, then a terminal 'final' event
    carrying the full answer + observability totals for persistence.

    This is the request's error boundary: whatever the graph throws, the client always
    receives a `final` event, so the UI can never hang on a half-open stream."""
    q: asyncio.Queue = asyncio.Queue()
    token = _emit_q.set(q)
    t0 = time.perf_counter()
    state: AgentState = {
        "session_id": session_id,
        "user_message": user_message,
        "messages": list(history) + [{"role": "user", "content": user_message}],
        "tool_events": [],
        "prompt_traces": [],
    }
    task = asyncio.create_task(GRAPH.ainvoke(state, {"recursion_limit": 25}))
    try:
        while True:
            get = asyncio.create_task(q.get())
            done, _ = await asyncio.wait({get, task}, return_when=asyncio.FIRST_COMPLETED)
            if get in done:
                yield get.result()
                continue
            get.cancel()
            while not q.empty():                   # drain anything buffered
                yield q.get_nowait()
            break

        latency = int((time.perf_counter() - t0) * 1000)
        try:
            final_state = task.result()
        except Exception as e:  # noqa: BLE001 - last line of defence
            # Both providers (or the graph itself) failed. Degrade to a safe, honest
            # answer rather than dropping the stream on the floor.
            await_err = f"{type(e).__name__}: {str(e)[:300]}"
            yield {"type": "error", "error": await_err, "recoverable": False}
            for word in HARD_FAILURE_ANSWER.split(" "):
                yield {"type": "token", "text": word + " "}
            yield _final_event({"answer": HARD_FAILURE_ANSWER, "escalated": True,
                                "degraded": True, "degraded_reason": await_err,
                                "tool_events": [], "citations": [], "prompt_traces": []},
                               latency)
            return

        yield _final_event(final_state, latency)
    finally:
        if not task.done():
            task.cancel()
        _emit_q.reset(token)
