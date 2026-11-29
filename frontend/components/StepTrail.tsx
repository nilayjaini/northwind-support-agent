"use client";
import type { LiveState } from "@/lib/useChat";

const NODE_LABEL: Record<string, string> = {
  retrieve: "Searching policies",
  agent: "Reasoning",
  tools: "Running tools",
  respond: "Writing answer",
  escalate: "Escalating",
};

const TOOL_LABEL: Record<string, string> = {
  verify_identity: "Verify identity",
  check_subscription_tier: "Check tier",
  check_contract_status: "Check contract",
  get_tier_docs: "Tier docs",
  execute_action: "Execute action",
  search_support_policies: "Search policies",
};

function Dot({ status }: { status: string }) {
  const color =
    status === "ok" ? "bg-emerald-400" : status === "error" ? "bg-rose-400" : "bg-accent-soft animate-pulseDot";
  return <span className={`inline-block h-1.5 w-1.5 rounded-full ${color}`} />;
}

/** Live step chips shown under the in-flight assistant turn. */
export function StepTrail({ live, streaming }: { live: LiveState; streaming: boolean }) {
  if (!streaming && live.tools.length === 0 && !live.retrieval) return null;

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {live.retrieval && (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-ink-600 bg-ink-800 px-2.5 py-1">
          <Dot status="ok" />
          {live.retrieval.grounded ? "Grounded" : "Low confidence"} · {live.retrieval.maxScore.toFixed(2)}
        </span>
      )}
      {live.tools.map((t, i) => (
        <span
          key={`${t.name}-${i}`}
          className="inline-flex items-center gap-1.5 rounded-full border border-ink-600 bg-ink-800 px-2.5 py-1"
          title={t.error ?? JSON.stringify(t.result ?? {})}
        >
          <Dot status={t.status} />
          {TOOL_LABEL[t.name] ?? t.name}
          {typeof t.latency_ms === "number" && <span className="text-ink-400">{t.latency_ms}ms</span>}
        </span>
      ))}
      {live.escalationReason && (
        <span
          className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-amber-300"
          title={live.escalationReason}
        >
          <Dot status="ok" />
          Escalating to human
        </span>
      )}
      {live.notice && (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-amber-300">
          <Dot status="running" />
          {live.notice}
        </span>
      )}
      {streaming && live.node && live.tools.every((t) => t.status !== "running") && (
        <span className="inline-flex items-center gap-1.5 rounded-full border border-ink-600 bg-ink-800 px-2.5 py-1">
          <Dot status="running" />
          {NODE_LABEL[live.node] ?? live.node}
        </span>
      )}
    </div>
  );
}
