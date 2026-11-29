"use client";
import type { ChatMessage } from "@/lib/types";

function Badge({
  children,
  tone,
  title,
}: {
  children: React.ReactNode;
  tone: "amber" | "violet" | "slate";
  title?: string;
}) {
  const map = {
    amber: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    violet: "border-accent/30 bg-accent/10 text-accent-soft",
    slate: "border-ink-600 bg-ink-800 text-ink-300",
  } as const;
  return (
    <span
      title={title}
      className={`whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] ${map[tone]}`}
    >
      {children}
    </span>
  );
}

/** Turn the server's degraded_reason into a short, honest chip label. */
function degradedLabel(reason?: string | null): string {
  if (!reason) return "fallback used";
  if (/injected|tool|unavailable|timed out/i.test(reason)) return "tool unavailable";
  if (/secondary provider|fallback/i.test(reason)) return "provider failover";
  if (/retrieval/i.test(reason)) return "retrieval unavailable";
  if (/stream ended/i.test(reason)) return "connection lost";
  return "fallback used";
}

export function Message({ msg }: { msg: ChatMessage }) {
  const isUser = msg.role === "user";
  const trace = msg.trace;
  const showMeta = trace && (trace.escalated || trace.degraded || trace.tools.length > 0);

  return (
    <div className={`flex w-full min-w-0 ${isUser ? "justify-end" : "justify-start"}`}>
      {/* w-fit keeps short replies compact; max-w caps long ones and prevents overflow. */}
      <div className={`flex min-w-0 flex-col ${isUser ? "items-end" : "items-start"} max-w-[88%]`}>
        <div
          className={
            isUser
              ? "w-fit max-w-full rounded-2xl rounded-br-md bg-accent px-4 py-2.5 text-sm text-white"
              : "w-fit max-w-full rounded-2xl rounded-bl-md border border-ink-700 bg-ink-800 px-4 py-3 text-sm leading-relaxed text-ink-200"
          }
        >
          <p className="whitespace-pre-wrap break-words">{msg.content}</p>
        </div>

        {showMeta && (
          <div className="mt-1.5 flex max-w-full flex-wrap items-center gap-1.5 px-1">
            {trace.escalated && (
              <Badge tone="amber" title="Routed to a human specialist">
                Escalated to human
              </Badge>
            )}
            {trace.degraded && (
              <Badge
                tone="amber"
                title={trace.degradedReason ?? "a step failed and the agent degraded gracefully"}
              >
                Degraded · {degradedLabel(trace.degradedReason)}
              </Badge>
            )}
            {trace.tools.length > 0 && (
              <Badge
                tone="violet"
                title={trace.tools.map((t) => `${t.name} (${t.status})`).join(", ")}
              >
                {trace.tools.length} tool{trace.tools.length > 1 ? "s" : ""}
              </Badge>
            )}
            {trace.citations[0] && (
              <Badge
                tone="slate"
                title={`Top match ${trace.citations[0].score.toFixed(3)} — open Observability for the full context`}
              >
                {trace.citations[0].source}
              </Badge>
            )}
            <span className="whitespace-nowrap font-mono text-[11px] text-ink-400">
              {trace.serverLatencyMs ?? trace.latencyMs}ms ·{" "}
              {trace.usage.prompt_tokens + trace.usage.completion_tokens} tok · $
              {trace.usage.cost_usd.toFixed(5)}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
