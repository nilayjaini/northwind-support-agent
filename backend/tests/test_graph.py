"""Orchestration tests for the agent graph.

These are the tests whose absence let a real bug ship: `pending_tool_calls` was not
declared on AgentState, so LangGraph silently dropped it, the tools node ran zero
tools, and the next LLM turn sent an assistant tool-call message with no tool replies
— a provider 400 that killed the SSE stream with no error on screen.

Everything here runs offline: the LLM is stubbed, so the loop, the state contract, the
escalation gate and the error boundary are verified deterministically and for free."""
from __future__ import annotations
import json
import typing

import pytest

from app.agent import graph as G
from app.agent.state import AgentState
from app.llm import StreamTurn

pytestmark = pytest.mark.asyncio


def _call(name: str, args: dict, cid: str = "call_1") -> dict:
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _stub_turns(*turns: StreamTurn):
    """Replace the LLM with a scripted sequence of turns, recording the messages each
    turn was given so we can assert on the conversation the provider would have seen."""
    seen: list[list[dict]] = []
    seq = list(turns)

    async def fake(messages, *, temperature=0.2, tools=None, on_token=None, on_retry=None):
        seen.append([dict(m) for m in messages])
        turn = seq.pop(0)
        if on_token and turn.content and not turn.tool_calls:
            await on_token(turn.content)
        return turn

    return fake, seen


async def _run(monkeypatch, *, hits, turns) -> tuple[list[dict], list[list[dict]]]:
    """Run the graph end to end with retrieval and the LLM stubbed."""
    class _Store:
        async def search(self, q, k=4):
            return hits

    monkeypatch.setattr(G, "get_store", lambda: _Store())
    fake, seen = _stub_turns(*turns)
    monkeypatch.setattr(G, "stream_turn", fake)
    events = [e async for e in G.stream_run("t", "hello", [])]
    return events, seen


HIT = [{"source": "policy.md", "score": 0.9, "snippet": "Refunds within 30 days."}]


# --- The regression this suite exists for ----------------------------------------
async def test_state_schema_declares_every_key_nodes_return():
    """LangGraph drops undeclared keys. Any control key a node returns must be on
    AgentState or the loop breaks silently."""
    declared = set(typing.get_type_hints(AgentState).keys())
    for key in ("pending_tool_calls", "tool_events", "messages", "answer",
                "prompt_traces", "agent_turns", "degraded", "degraded_reason"):
        assert key in declared, f"{key} missing from AgentState — LangGraph will drop it"


async def test_tool_calls_survive_state_and_execute(monkeypatch):
    events, seen = await _run(
        monkeypatch, hits=HIT,
        turns=[StreamTurn(tool_calls=[_call("verify_identity",
                                            {"email": "ava@acme.com", "verification_token": "4821"})]),
               StreamTurn(content="You're verified.")])

    starts = [e for e in events if e["type"] == "tool.start"]
    ends = [e for e in events if e["type"] == "tool.end"]
    assert [s["name"] for s in starts] == ["verify_identity"], "tool never executed"
    assert ends[0]["status"] == "ok"
    assert ends[0]["result"]["verified"] is True

    # The second LLM turn must see a tool reply for every tool_call_id, or the
    # provider rejects the request with a 400 (the original production bug).
    second = seen[1]
    assistant = [m for m in second if m.get("tool_calls")]
    tool_replies = {m["tool_call_id"] for m in second if m.get("role") == "tool"}
    assert assistant, "assistant tool-call turn missing from history"
    for m in assistant:
        for tc in m["tool_calls"]:
            assert tc["id"] in tool_replies, f"no tool reply for {tc['id']}"


async def test_multi_step_chain_runs_in_order(monkeypatch):
    events, _ = await _run(
        monkeypatch, hits=HIT,
        turns=[StreamTurn(tool_calls=[_call("verify_identity",
                                            {"email": "ava@acme.com", "verification_token": "4821"}, "c1")]),
               StreamTurn(tool_calls=[_call("check_subscription_tier", {"email": "ava@acme.com"}, "c2")]),
               StreamTurn(tool_calls=[_call("check_contract_status", {"email": "ava@acme.com"}, "c3")]),
               StreamTurn(content="All set.")])
    assert [e["name"] for e in events if e["type"] == "tool.start"] == [
        "verify_identity", "check_subscription_tier", "check_contract_status"]
    final = [e for e in events if e["type"] == "final"][0]
    assert len(final["tool_events"]) == 3
    assert final["answer"] == "All set."


async def test_low_confidence_escalates_without_calling_the_model(monkeypatch):
    events, seen = await _run(monkeypatch,
                              hits=[{"source": "p.md", "score": 0.05, "snippet": "x"}],
                              turns=[])
    assert any(e["type"] == "escalation" for e in events)
    final = [e for e in events if e["type"] == "final"][0]
    assert final["escalated"] is True
    assert seen == [], "escalation must not spend an LLM call"


async def test_tool_failure_is_reported_to_the_model_not_raised(monkeypatch):
    events, seen = await _run(
        monkeypatch, hits=HIT,
        turns=[StreamTurn(tool_calls=[_call("verify_identity",
                                            {"email": "ghost@nowhere.com", "verification_token": "1"})]),
               StreamTurn(content="I couldn't find that account.")])
    end = [e for e in events if e["type"] == "tool.end"][0]
    assert end["status"] == "error" and end["error"]
    # The model still gets a tool reply so it can adapt rather than the graph crashing.
    assert any(m.get("role") == "tool" for m in seen[1])
    assert [e for e in events if e["type"] == "final"][0]["answer"]


async def test_transient_tool_failure_marks_turn_degraded(monkeypatch):
    monkeypatch.setattr(G.settings, "fault_injection_rate", 1.0)
    try:
        events, _ = await _run(
            monkeypatch, hits=HIT,
            turns=[StreamTurn(tool_calls=[_call("verify_identity",
                                                {"email": "ava@acme.com", "verification_token": "4821"})]),
                   StreamTurn(content="I couldn't verify you right now.")])
    finally:
        monkeypatch.setattr(G.settings, "fault_injection_rate", 0.0)
    final = [e for e in events if e["type"] == "final"][0]
    assert final["degraded"] is True
    assert "injected" in (final["degraded_reason"] or "")


async def test_step_cap_forces_a_final_answer(monkeypatch):
    """Even if the model asks for tools forever, the loop must terminate."""
    greedy = StreamTurn(tool_calls=[_call("check_subscription_tier", {"email": "ava@acme.com"})])
    turns = [greedy] * G.MAX_TOOL_STEPS + [StreamTurn(content="Summary.")]
    events, _ = await _run(monkeypatch, hits=HIT, turns=turns)
    final = [e for e in events if e["type"] == "final"][0]
    assert final["answer"] == "Summary."
    assert len(final["tool_events"]) <= G.MAX_TOOL_STEPS
    assert any(e["type"] == "notice" for e in events), "step cap should surface a notice"


async def test_partial_tokens_are_retracted_before_tool_calls(monkeypatch):
    """If the model narrates and then decides to call a tool, the UI must be told to
    discard the preamble rather than leaving half a sentence on screen."""
    async def fake(messages, *, temperature=0.2, tools=None, on_token=None, on_retry=None):
        if not hasattr(fake, "done"):
            fake.done = True
            await on_token("Let me check…")
            return StreamTurn(content="Let me check…",
                              tool_calls=[_call("check_subscription_tier", {"email": "ava@acme.com"})])
        return StreamTurn(content="You're on enterprise.")

    class _Store:
        async def search(self, q, k=4):
            return HIT

    monkeypatch.setattr(G, "get_store", lambda: _Store())
    monkeypatch.setattr(G, "stream_turn", fake)
    events = [e async for e in G.stream_run("t", "what tier am I?", [])]
    assert any(e["type"] == "token.reset" for e in events)


# --- Error boundary ---------------------------------------------------------------
async def test_provider_failure_still_yields_a_final_event(monkeypatch):
    """The original failure mode: an exception killed the SSE stream and the UI hung
    with no message at all. The client must always receive `final`."""
    async def boom(*a, **k):
        raise RuntimeError("Error code: 400 - invalid_request_error")

    class _Store:
        async def search(self, q, k=4):
            return HIT

    monkeypatch.setattr(G, "get_store", lambda: _Store())
    monkeypatch.setattr(G, "stream_turn", boom)
    events = [e async for e in G.stream_run("t", "hi", [])]
    types = [e["type"] for e in events]
    assert "error" in types
    assert types[-1] == "final"
    final = events[-1]
    assert final["answer"] == G.HARD_FAILURE_ANSWER
    assert final["degraded"] is True and final["escalated"] is True


async def test_retrieval_failure_degrades_instead_of_500(monkeypatch):
    class _Dead:
        async def search(self, q, k=4):
            raise ConnectionError("vector store unreachable")

    monkeypatch.setattr(G, "get_store", lambda: _Dead())
    fake, _ = _stub_turns()
    monkeypatch.setattr(G, "stream_turn", fake)
    events = [e async for e in G.stream_run("t", "hi", [])]
    final = [e for e in events if e["type"] == "final"][0]
    assert final["escalated"] is True        # no grounding → escalate, never improvise
    assert final["degraded"] is True


# --- Observability ----------------------------------------------------------------
async def test_prompt_trace_is_captured_for_the_drawer(monkeypatch):
    events, _ = await _run(monkeypatch, hits=HIT, turns=[StreamTurn(content="Hi.")])
    prompts = [e for e in events if e["type"] == "prompt"]
    assert prompts, "no prompt trace emitted"
    roles = [m["role"] for m in prompts[0]["messages"]]
    assert roles[:2] == ["system", "system"]
    assert "verify_identity" in prompts[0]["tools_offered"]
    final = [e for e in events if e["type"] == "final"][0]
    assert final["prompt_traces"], "prompt traces missing from the final event"
    # Previews must be bounded so we never ship an unbounded context blob to a client.
    assert all(len(m["content"]) <= G._PREVIEW_CHARS + 1
               for t in final["prompt_traces"] for m in t["messages"])


async def test_usage_and_cost_accumulate_across_turns(monkeypatch):
    events, _ = await _run(
        monkeypatch, hits=HIT,
        turns=[StreamTurn(tool_calls=[_call("check_subscription_tier", {"email": "ava@acme.com"})],
                          prompt_tokens=100, completion_tokens=20, cost_usd=0.001),
               StreamTurn(content="Enterprise.", prompt_tokens=150, completion_tokens=10,
                          cost_usd=0.002)])
    usage = [e for e in events if e["type"] == "final"][0]["usage"]
    assert usage["prompt_tokens"] == 250
    assert usage["completion_tokens"] == 30
    assert usage["cost_usd"] == pytest.approx(0.003)


# --- Replying to our own question --------------------------------------------------
# Found on the deployed service, not in a test: the agent asked an unknown caller for
# their name and then escalated them for answering. The router grades each message as
# if it arrived cold, and a reply is not a standalone request.

def _asked(text: str) -> list[dict]:
    """History ending in an assistant turn, plus the user's reply."""
    return [{"role": "user", "content": "I was charged twice"},
            {"role": "assistant", "content": text},
            {"role": "user", "content": "My name is Test Caller"}]


def test_a_reply_to_our_request_for_details_is_a_continuation():
    assert G.detect_continuation(
        _asked("I couldn't find an account. What is your full name?")) is True


@pytest.mark.parametrize("asked", [
    "Could you give me your full name so I can register you?",
    "What email address is the account under?",
    "Can you confirm your verification token?",
])
def test_every_identifying_question_counts(asked):
    assert G.detect_continuation(_asked(asked)) is True


@pytest.mark.parametrize("asked", [
    "Is there anything else I can help with?",
    "Your refund has been issued. Anything else?",
])
def test_a_closing_pleasantry_is_not_a_continuation(asked):
    """The narrow part. If "anything else?" counted, the next message would always
    reach the agent and a genuinely out-of-scope question would stop escalating."""
    assert G.detect_continuation(_asked(asked)) is False


def test_a_statement_is_not_a_question():
    assert G.detect_continuation(
        _asked("Your account name is on file.")) is False


def test_the_first_message_of_a_session_is_never_a_continuation():
    assert G.detect_continuation([{"role": "user", "content": "hello"}]) is False
    assert G.detect_continuation([]) is False


def test_a_tool_call_turn_does_not_hide_the_question():
    """Assistant turns that only carry tool calls have empty prose. Those must be
    skipped, not treated as 'the last thing we said'."""
    history = [{"role": "assistant", "content": "What is your full name?"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
               {"role": "user", "content": "Test Caller"}]
    assert G.detect_continuation(history) is True


def test_a_continuation_reaches_the_agent_on_weak_retrieval():
    """The routing consequence: this is the turn that was escalating in production."""
    state = {"grounded": False, "max_score": 0.26,
             "action_intent": False, "continuation": True}
    assert G.route(state) == "agent"


def test_out_of_scope_still_escalates_when_nothing_is_in_flight():
    """The guard on the fix: it must not have opened the door to everything."""
    state = {"grounded": False, "max_score": 0.1,
             "action_intent": False, "continuation": False}
    assert G.route(state) == "escalate"


def test_a_security_escalation_outranks_a_continuation():
    """Gate 1 is unconditional. Someone reporting a breach mid-flow still escalates."""
    state = {"grounded": False, "action_intent": True, "continuation": True,
             "escalation_kind": "security"}
    assert G.route(state) == "escalate"
