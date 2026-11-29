import { describe, expect, it } from "vitest";
import { LOST_STREAM_ANSWER, TurnAccumulator } from "./turn";
import type { StreamEvent } from "./types";

const finalEvent = (over: Partial<Extract<StreamEvent, { type: "final" }>> = {}) =>
  ({
    type: "final", answer: "done", escalated: false, grounded: true, max_score: 0.9,
    citations: [], tool_events: [], prompt_traces: [], degraded: false,
    degraded_reason: null, latency_ms: 1200,
    usage: { prompt_tokens: 10, completion_tokens: 5, cost_usd: 0.0001 },
    ...over,
  }) as StreamEvent;

const feed = (events: StreamEvent[], message = "q") => {
  const t = new TurnAccumulator(message);
  for (const e of events) t.apply(e);
  return t;
};

describe("streaming text", () => {
  it("accumulates tokens in order", () => {
    const t = feed([
      { type: "token", text: "Hello" },
      { type: "token", text: " world" },
    ]);
    expect(t.text).toBe("Hello world");
  });

  it("discards a partial answer on token.reset", () => {
    // The model narrated, then decided to call a tool. The preamble must not survive.
    const t = feed([
      { type: "token", text: "Let me check…" },
      { type: "token.reset" },
      { type: "token", text: "You're on Pro." },
    ]);
    expect(t.text).toBe("You're on Pro.");
  });

  it("reports when the visible text changed, so the UI only repaints then", () => {
    const t = new TurnAccumulator("q");
    expect(t.apply({ type: "token", text: "a" })).toBe(true);
    expect(t.apply({ type: "token.reset" })).toBe(true);
    expect(t.apply({ type: "step", node: "agent", status: "running" })).toBe(false);
  });
});

describe("tool trail", () => {
  it("resolves repeated calls to the same tool in order", () => {
    // Two check_subscription_tier calls in one turn: the second result must not
    // overwrite the first, which an index-based match would have done.
    const t = feed([
      { type: "tool.start", name: "check_subscription_tier", args: { email: "a@x.com" } },
      { type: "tool.start", name: "check_subscription_tier", args: { email: "b@x.com" } },
      { type: "tool.end", name: "check_subscription_tier", status: "ok", result: { tier: "pro" }, latency_ms: 5, error: null },
      { type: "tool.end", name: "check_subscription_tier", status: "ok", result: { tier: "free" }, latency_ms: 7, error: null },
    ]);
    expect(t.live.tools.map((x) => (x.result as { tier: string }).tier)).toEqual(["pro", "free"]);
    expect(t.live.tools.every((x) => x.status === "ok")).toBe(true);
  });

  it("keeps a failed tool visible with its error", () => {
    const t = feed([
      { type: "tool.start", name: "verify_identity", args: {} },
      { type: "tool.end", name: "verify_identity", status: "error", result: null, latency_ms: 3, error: "No account found" },
    ]);
    expect(t.live.tools[0].status).toBe("error");
    expect(t.live.tools[0].error).toBe("No account found");
  });
});

describe("committing a turn", () => {
  it("prefers the final event's authoritative payload", () => {
    const t = feed([
      { type: "token", text: "partial" },
      finalEvent({ answer: "authoritative", escalated: true }),
    ]);
    const trace = t.build("complete", 100);
    expect(trace.answer).toBe("authoritative");
    expect(trace.escalated).toBe(true);
    expect(t.sawFinal).toBe(true);
  });

  it("falls back to streamed text if final carries an empty answer", () => {
    const t = feed([{ type: "token", text: "streamed" }, finalEvent({ answer: "" })]);
    expect(t.build("complete", 100).answer).toBe("streamed");
  });

  it("never drops a turn when the transport dies before final", () => {
    // The exact failure the user hit: the stream ended with no `final`.
    const t = feed([{ type: "retrieval", citations: [], max_score: 0.4, grounded: true, latency_ms: 20 }]);
    expect(t.sawFinal).toBe(false);
    const trace = t.build("lost", 5788);
    expect(trace.answer).toBe(LOST_STREAM_ANSWER);
    expect(trace.degraded).toBe(true);
    expect(trace.degradedReason).toMatch(/without a final event/);
  });

  it("marks a user-stopped turn as stopped, not degraded", () => {
    const t = feed([{ type: "token", text: "half an answ" }]);
    const trace = t.build("aborted", 900);
    expect(trace.answer).toBe("half an answ …(stopped)");
    expect(trace.degraded).toBe(false);
  });

  it("carries retries and notices into the trace for the drawer", () => {
    const t = feed([
      { type: "retry", attempt: 1, error: "429 rate limit", node: "agent" },
      { type: "notice", text: "Tool step cap reached" },
      finalEvent(),
    ]);
    const trace = t.build("complete", 100);
    expect(trace.notices.map((n) => n.kind)).toEqual(["retry", "notice"]);
    expect(t.live.notice).toBe("Tool step cap reached");
  });

  it("surfaces a server error event", () => {
    const t = feed([{ type: "error", error: "RuntimeError: 503", recoverable: false }]);
    expect(t.error).toBe("RuntimeError: 503");
    expect(t.build("lost", 10).notices[0].kind).toBe("error");
  });

  it("keeps prompt traces for the observability drawer", () => {
    const prompt = {
      node: "agent", model: "gpt-4o-mini", provider: "openai",
      messages: [{ role: "system", content: "rules", chars: "5" }], tools_offered: ["verify_identity"],
    };
    const t = feed([
      { type: "prompt", node: "agent", model: "gpt-4o-mini", messages: prompt.messages, tools_offered: prompt.tools_offered },
      finalEvent(),
    ]);
    expect(t.build("complete", 100).prompts).toHaveLength(1);
  });

  it("uses live-collected data when final omits it", () => {
    const citations = [{ source: "p.md", score: 0.8, snippet: "x" }];
    const t = feed([
      { type: "retrieval", citations, max_score: 0.8, grounded: true, latency_ms: 10 },
      { type: "tool.start", name: "verify_identity", args: {} },
      { type: "tool.end", name: "verify_identity", status: "ok", result: {}, latency_ms: 2, error: null },
      finalEvent({ citations: [], tool_events: [] }),
    ]);
    const trace = t.build("complete", 100);
    expect(trace.citations).toHaveLength(1);
    expect(trace.tools).toHaveLength(1);
  });

  it("records the escalation reason", () => {
    const t = feed([
      { type: "escalation", reason: "confidence 0.05 below threshold" },
      finalEvent({ escalated: true, answer: "escalating" }),
    ]);
    expect(t.live.escalationReason).toMatch(/below threshold/);
    expect(t.build("complete", 100).escalated).toBe(true);
  });
});
