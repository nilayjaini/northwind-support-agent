// Shapes mirror the backend event stream (app/agent/graph.py -> routes/chat.py).
// Keep this file in sync with `_final_event` and the `emit({...})` calls in graph.py.

export interface Citation {
  source: string;
  score: number;
  snippet: string;
}

export interface ToolEvent {
  name: string;
  status: "running" | "ok" | "error";
  args?: Record<string, unknown>;
  result?: unknown;
  latency_ms?: number;
  error?: string | null;
}

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  provider?: string;
  model?: string;
}

/** One LLM call's prompt, captured server-side for the drawer. Contents are
 *  truncated previews — the backend never ships the raw unbounded context. */
export interface PromptTrace {
  node: string;
  model: string;
  provider: string;
  messages: { role: string; content: string; chars: string }[];
  tools_offered: string[];
}

/** A non-fatal event worth showing in the drawer: a retry, a provider failover,
 *  a step-cap notice or a recoverable error. */
export interface TurnNotice {
  kind: "retry" | "notice" | "error";
  text: string;
}

// One completed turn's trace — the unit the observability drawer renders.
export interface Trace {
  message: string;
  answer: string;
  grounded: boolean;
  escalated: boolean;
  degraded: boolean;
  degradedReason?: string | null;
  maxScore: number;
  citations: Citation[];
  tools: ToolEvent[];
  prompts: PromptTrace[];
  notices: TurnNotice[];
  usage: Usage;
  latencyMs: number;
  serverLatencyMs?: number;
}

export type ChatRole = "user" | "assistant";

export interface ChatMessage {
  role: ChatRole;
  content: string;
  trace?: Trace; // attached to assistant turns
}

// Discriminated union of stream events emitted by the backend.
export type StreamEvent =
  | { type: "step"; node: string; status: string; error?: string }
  | { type: "retrieval"; citations: Citation[]; max_score: number; grounded: boolean; latency_ms: number }
  | { type: "prompt"; node: string; model: string; messages: PromptTrace["messages"]; tools_offered: string[] }
  | { type: "tool.start"; name: string; args: Record<string, unknown> }
  | { type: "tool.end"; name: string; status: "ok" | "error"; result: unknown; latency_ms: number; error: string | null }
  | { type: "escalation"; reason: string }
  | { type: "token"; text: string }
  // Emitted when a partially streamed answer must be discarded: the model decided to
  // call a tool after narrating, or a transient failure triggered a retry.
  | { type: "token.reset" }
  | { type: "retry"; attempt: number; error: string; node: string }
  | { type: "notice"; text: string }
  | { type: "error"; error: string; recoverable: boolean }
  | {
      type: "final";
      answer: string;
      escalated: boolean;
      grounded: boolean;
      max_score: number;
      citations: Citation[];
      tool_events: ToolEvent[];
      prompt_traces: PromptTrace[];
      degraded: boolean;
      degraded_reason: string | null;
      latency_ms: number;
      usage: Usage;
    };
