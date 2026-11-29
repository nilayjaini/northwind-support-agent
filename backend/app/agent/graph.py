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
import time
from typing import Any

from langgraph.graph import StateGraph, END

from app.config import get_settings
from app.agent.state import AgentState
from app.agent.tools import TOOLS, TOOL_SPECS, ToolError, ToolUnavailable
from app.llm import stream_turn
from app.rag.store import get_store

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
- For any account-specific request (billing, refunds, access, seats, callbacks) follow
  this verification chain IN ORDER, and do not skip a step:
    1. verify_identity          — never act on an unverified account
    2. check_subscription_tier  — what the customer is entitled to
    3. check_contract_status    — whether the account is in good standing
    4. get_tier_docs            — the guide for THAT tier, so your answer matches their plan
    5. execute_action           — only once steps 1-4 support it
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
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": f"Retrieved support policies:\n{context}"},
        *state.get("messages", []),
    ]


# --- Nodes -----------------------------------------------------------------------
async def retrieve(state: AgentState) -> dict:
    t0 = time.perf_counter()
    await emit({"type": "step", "node": "retrieve", "status": "running"})
    try:
        hits = await get_store().search(state["user_message"])
    except Exception as e:  # retrieval is best-effort; a dead index must not 500 the turn
        await emit({"type": "step", "node": "retrieve", "status": "error", "error": str(e)[:200]})
        return {"citations": [], "max_score": 0.0, "grounded": False,
                "degraded": True, "degraded_reason": f"retrieval unavailable: {type(e).__name__}"}
    max_score = hits[0]["score"] if hits else 0.0
    grounded = max_score >= settings.confidence_threshold
    await emit({"type": "retrieval", "citations": hits, "max_score": max_score,
                "grounded": grounded, "latency_ms": int((time.perf_counter() - t0) * 1000)})
    return {"citations": hits, "max_score": max_score, "grounded": grounded}


def route(state: AgentState) -> str:
    """Confidence gate. Below the threshold the question is out of scope for our
    policy corpus, so we escalate rather than let the model improvise."""
    return "agent" if state.get("grounded") else "escalate"


async def escalate(state: AgentState) -> dict:
    reason = (f"Retrieval confidence {state.get('max_score', 0):.2f} below "
              f"threshold {settings.confidence_threshold:.2f} (out of scope).")
    msg = ("I don't have a grounded answer for that in our support policies, so I'm "
           "escalating you to a human specialist who can help. You'll keep this session.")
    await emit({"type": "step", "node": "escalate", "status": "running"})
    await emit({"type": "escalation", "reason": reason})
    for word in msg.split(" "):
        await emit({"type": "token", "text": word + " "})
    return {"escalated": True, "escalation_reason": reason, "answer": msg.strip()}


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
                out = await TOOLS[fn](**args)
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
