"""Typed agent state threaded through the LangGraph. Everything the UI needs to
render step status, traces and cost is accumulated here and streamed out.

IMPORTANT: every key a node returns MUST be declared here. LangGraph filters node
output against this schema and silently drops unknown keys — an undeclared control
key (e.g. the pending tool calls) breaks the agent/tools loop in a way that only
surfaces later as a provider 400. `tests/test_graph.py` guards that invariant."""
from __future__ import annotations
from typing import Annotated, Any, Literal, TypedDict
from operator import add


class ToolEvent(TypedDict):
    name: str
    status: Literal["running", "ok", "error"]
    args: dict[str, Any]
    result: Any
    latency_ms: int
    error: str | None


class Citation(TypedDict):
    source: str
    score: float
    snippet: str


class PromptTrace(TypedDict):
    """One LLM call's prompt, captured for the observability drawer."""
    node: str
    model: str
    provider: str
    messages: list[dict[str, str]]     # truncated previews, never raw secrets
    tools_offered: list[str]


class AgentState(TypedDict, total=False):
    # --- Conversation ---
    session_id: str
    user_message: str
    messages: list[dict[str, Any]]          # running provider-format message list

    # --- Retrieval ---
    citations: list[Citation]
    max_score: float
    grounded: bool                          # cleared the confidence threshold?
    action_intent: bool                     # this turn is about the caller's account
    continuation: bool                      # this turn answers a question we just asked

    # --- Orchestration ---
    # Control key: tool calls the model just requested, consumed by the tools node.
    # Declared here so LangGraph propagates it (see module docstring).
    pending_tool_calls: list[dict[str, Any]]
    # Accumulated across nodes with `add` so the trail is append-only.
    tool_events: Annotated[list[ToolEvent], add]
    prompt_traces: Annotated[list[PromptTrace], add]
    agent_turns: int                        # LLM turns taken this request

    # --- Outcome ---
    answer: str
    escalated: bool
    escalation_reason: str | None
    escalation_kind: str | None             # out_of_scope | security_incident | ...
    escalation_message: str | None          # customer-facing wording for that kind
    ticket_ref: str | None                  # handoff reference, minted by escalate()

    # --- Observability ---
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    provider: str
    model: str
    degraded: bool                          # did we fall back after a failure?
    degraded_reason: str | None
