/**
 * Pure accumulator for one assistant turn.
 *
 * The stream→UI reduction lives here rather than inline in the React hook so it can
 * be tested headlessly against real backend payloads. The bug that shipped to the
 * browser (zero events parsed) survived because the only "tests" were curl pipelines
 * that never ran the client code — so the client code is now a unit under test.
 *
 * `useChat` owns React state; this owns what a turn *means*.
 */
import type { Citation, PromptTrace, ToolEvent, Trace, TurnNotice, StreamEvent, Usage } from "./types";

export const LOST_STREAM_ANSWER =
  "⚠️ The connection to the agent dropped mid-answer. Nothing was charged to your account. Please try again.";

const ZERO_USAGE: Usage = { prompt_tokens: 0, completion_tokens: 0, cost_usd: 0 };

/** What the live step-trail renders while the turn is in flight. */
export interface LiveView {
  node: string | null;
  retrieval: { grounded: boolean; maxScore: number; latencyMs: number } | null;
  tools: ToolEvent[];
  escalationReason: string | null;
  notice: string | null;
}

export const EMPTY_LIVE: LiveView = {
  node: null, retrieval: null, tools: [], escalationReason: null, notice: null,
};

export class TurnAccumulator {
  text = "";
  live: LiveView = { ...EMPTY_LIVE, tools: [] };
  private citations: Citation[] = [];
  private prompts: PromptTrace[] = [];
  private notices: TurnNotice[] = [];
  private final: Extract<StreamEvent, { type: "final" }> | null = null;
  private errorText: string | null = null;

  constructor(private readonly message: string) {}

  get sawFinal(): boolean {
    return this.final !== null;
  }

  get error(): string | null {
    return this.errorText;
  }

  /** Fold one stream event in. Returns true if the visible answer text changed. */
  apply(ev: StreamEvent): boolean {
    switch (ev.type) {
      case "step":
        this.live = { ...this.live, node: ev.node };
        return false;

      case "retrieval":
        this.citations = ev.citations;
        this.live = {
          ...this.live,
          retrieval: { grounded: ev.grounded, maxScore: ev.max_score, latencyMs: ev.latency_ms },
        };
        return false;

      case "prompt":
        this.prompts = [...this.prompts, {
          node: ev.node, model: ev.model, provider: "openai",
          messages: ev.messages, tools_offered: ev.tools_offered,
        }];
        return false;

      case "tool.start":
        this.live = {
          ...this.live,
          tools: [...this.live.tools, { name: ev.name, status: "running", args: ev.args }],
        };
        return false;

      case "tool.end": {
        // Tools resolve FIFO: the graph runs them in request order, so the first
        // `tool.end` for a name settles the EARLIEST still-running call with that
        // name. Matching the latest instead would mis-pair results when the model
        // requests the same tool twice in one turn.
        let matched = false;
        const tools = this.live.tools.map((t) => {
          if (!matched && t.name === ev.name && t.status === "running") {
            matched = true;
            return { ...t, status: ev.status, result: ev.result, latency_ms: ev.latency_ms, error: ev.error };
          }
          return t;
        });
        this.live = { ...this.live, tools };
        return false;
      }

      case "escalation":
        this.live = { ...this.live, escalationReason: ev.reason };
        return false;

      case "token":
        this.text += ev.text;
        return true;

      case "token.reset":
        // The partial answer is void: the model chose a tool after narrating, or a
        // transient failure forced a retry. Clear it rather than strand half a sentence.
        this.text = "";
        return true;

      case "retry":
        this.notices = [...this.notices, { kind: "retry", text: `Attempt ${ev.attempt} on ${ev.node}: ${ev.error}` }];
        this.live = { ...this.live, notice: `Upstream hiccup — retrying (attempt ${ev.attempt})…` };
        return false;

      case "notice":
        this.notices = [...this.notices, { kind: "notice", text: ev.text }];
        this.live = { ...this.live, notice: ev.text };
        return false;

      case "error":
        this.notices = [...this.notices, { kind: "error", text: ev.error }];
        this.errorText = ev.error;
        return false;

      case "final":
        this.final = ev;
        return false;

      default:
        return false;
    }
  }

  /**
   * Build the trace to commit to the transcript.
   *
   * `outcome` distinguishes a clean finish from the two ways a turn can end early:
   * the user pressing stop, and the transport dying. A turn is never silently dropped.
   */
  build(outcome: "complete" | "aborted" | "lost", latencyMs: number): Trace {
    const f = this.final;
    if (f) {
      return {
        message: this.message,
        answer: f.answer || this.text || LOST_STREAM_ANSWER,
        grounded: f.grounded ?? this.live.retrieval?.grounded ?? false,
        escalated: f.escalated,
        degraded: f.degraded,
        degradedReason: f.degraded_reason,
        maxScore: f.max_score ?? this.live.retrieval?.maxScore ?? 0,
        citations: f.citations?.length ? f.citations : this.citations,
        tools: f.tool_events?.length ? f.tool_events : this.live.tools,
        prompts: f.prompt_traces?.length ? f.prompt_traces : this.prompts,
        notices: this.notices,
        usage: f.usage ?? ZERO_USAGE,
        latencyMs,
        serverLatencyMs: f.latency_ms,
      };
    }

    const aborted = outcome === "aborted";
    return {
      message: this.message,
      answer: aborted ? `${this.text} …(stopped)`.trim() : this.text || LOST_STREAM_ANSWER,
      grounded: this.live.retrieval?.grounded ?? false,
      escalated: false,
      degraded: !aborted,
      degradedReason: aborted ? null : "stream ended without a final event",
      maxScore: this.live.retrieval?.maxScore ?? 0,
      citations: this.citations,
      tools: this.live.tools,
      prompts: this.prompts,
      notices: this.notices,
      usage: ZERO_USAGE,
      latencyMs,
    };
  }
}
