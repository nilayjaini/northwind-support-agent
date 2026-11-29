"use client";
import { useState } from "react";
import type { ChatMessage, PromptTrace, ToolEvent, Trace } from "@/lib/types";

const fmtMs = (ms?: number) => (ms == null ? "—" : ms < 1 ? "<1ms" : `${ms}ms`);

/** Pretty-print a tool payload, bounded so one huge result can't blow out the panel. */
function json(value: unknown, max = 600): string {
  let text: string;
  try {
    text = JSON.stringify(value, null, 2) ?? String(value);
  } catch {
    text = String(value);
  }
  return text.length > max ? `${text.slice(0, max)}\n… (${text.length - max} more chars)` : text;
}

function Stat({ label, value, tone }: { label: string; value: string; tone?: "warn" }) {
  return (
    <div className="min-w-0 rounded-lg border border-ink-700 bg-ink-800 px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-ink-400">{label}</div>
      <div
        className={`mt-0.5 truncate font-mono text-sm ${tone === "warn" ? "text-amber-300" : "text-ink-200"}`}
      >
        {value}
      </div>
    </div>
  );
}

function Section({ title, count, children }: { title: string; count?: number; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="mb-1 flex items-baseline gap-1.5 text-[10px] uppercase tracking-wide text-ink-400">
        <span>{title}</span>
        {count != null && <span className="font-mono text-ink-500">{count}</span>}
      </div>
      <div className="min-w-0 space-y-1">{children}</div>
    </div>
  );
}

const ROLE_TONE: Record<string, string> = {
  system: "text-violet-300",
  user: "text-sky-300",
  assistant: "text-emerald-300",
  tool: "text-amber-300",
};

/** One LLM call's prompt, exactly as sent (truncated server-side). This is the
 *  "prompt traces" surface: what the model saw, the tools it was offered, and the
 *  model it ran on. */
function PromptBlock({ prompt, index }: { prompt: PromptTrace; index: number }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="min-w-0 overflow-hidden rounded border border-ink-700 bg-ink-800">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left font-mono text-[11px] hover:bg-ink-700/40"
      >
        <span className="shrink-0 text-ink-300">
          {open ? "▾" : "▸"} call {index + 1}
          <span className="ml-1.5 text-ink-500">{prompt.messages.length} msgs</span>
        </span>
        <span className="truncate text-right text-ink-400">{prompt.model}</span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-ink-700 px-2 py-2">
          {prompt.tools_offered.length > 0 && (
            <div className="break-words font-mono text-[10px] leading-relaxed text-ink-400">
              <span className="text-ink-500">tools offered:</span> {prompt.tools_offered.join(", ")}
            </div>
          )}
          {prompt.messages.map((m, i) => (
            <div key={i} className="min-w-0">
              <div className={`font-mono text-[10px] uppercase ${ROLE_TONE[m.role] ?? "text-ink-400"}`}>
                {m.role}
                <span className="ml-1 text-ink-500">{m.chars} chars</span>
              </div>
              <pre className="mt-0.5 max-h-48 overflow-y-auto whitespace-pre-wrap break-all rounded bg-ink-900/70 p-1.5 font-mono text-[10px] leading-relaxed text-ink-300">
                {m.content}
              </pre>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ToolBlock({ tool }: { tool: ToolEvent }) {
  const [open, setOpen] = useState(false);
  const failed = tool.status === "error";
  return (
    <div className="min-w-0 overflow-hidden rounded border border-ink-700 bg-ink-800">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left font-mono text-[11px] hover:bg-ink-700/40"
      >
        <span className={`min-w-0 truncate ${failed ? "text-rose-300" : "text-emerald-300"}`}>
          {open ? "▾" : "▸"} {failed ? "✕" : "✓"} {tool.name}
        </span>
        <span className="shrink-0 text-ink-400">{fmtMs(tool.latency_ms)}</span>
      </button>
      {open && (
        <div className="space-y-1.5 border-t border-ink-700 px-2 py-2">
          {tool.args && Object.keys(tool.args).length > 0 && (
            <div className="min-w-0">
              <div className="font-mono text-[10px] uppercase text-ink-500">args</div>
              <pre className="mt-0.5 whitespace-pre-wrap break-all rounded bg-ink-900/70 p-1.5 font-mono text-[10px] leading-relaxed text-ink-300">
                {json(tool.args)}
              </pre>
            </div>
          )}
          <div className="min-w-0">
            <div className="font-mono text-[10px] uppercase text-ink-500">
              {failed ? "error" : "result"}
            </div>
            <pre
              className={`mt-0.5 max-h-56 overflow-y-auto whitespace-pre-wrap break-all rounded bg-ink-900/70 p-1.5 font-mono text-[10px] leading-relaxed ${
                failed ? "text-rose-300" : "text-ink-300"
              }`}
            >
              {failed ? tool.error ?? json(tool.result) : json(tool.result)}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}

function TraceCard({ trace, index }: { trace: Trace; index: number }) {
  const [open, setOpen] = useState(index === 0);
  const totalTokens = trace.usage.prompt_tokens + trace.usage.completion_tokens;

  return (
    <div className="min-w-0 overflow-hidden rounded-lg border border-ink-700 bg-ink-900">
      <button
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-start justify-between gap-2 px-3 py-2 text-left text-xs hover:bg-ink-800/60"
      >
        <span className="min-w-0 flex-1 truncate text-ink-300">{trace.message}</span>
        <span className="shrink-0 font-mono text-[11px] text-ink-400">
          {fmtMs(trace.serverLatencyMs ?? trace.latencyMs)} · ${trace.usage.cost_usd.toFixed(5)}
        </span>
      </button>

      {open && (
        <div className="min-w-0 space-y-3 border-t border-ink-700 px-3 py-3 text-xs">
          <div className="flex flex-wrap gap-1.5">
            <span
              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                trace.channel === "voice"
                  ? "bg-sky-500/15 text-sky-300"
                  : "bg-ink-700 text-ink-300"
              }`}
            >
              {trace.channel === "voice" ? "🎙 voice" : "⌨ chat"}
            </span>
            <span
              className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                trace.grounded
                  ? "bg-emerald-500/15 text-emerald-300"
                  : "bg-amber-500/15 text-amber-300"
              }`}
            >
              {trace.grounded ? "grounded" : "low-confidence"} · {trace.maxScore.toFixed(3)}
            </span>
            {trace.escalated && (
              <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                escalated
              </span>
            )}
            {trace.degraded && (
              <span className="rounded bg-rose-500/15 px-1.5 py-0.5 font-mono text-[10px] text-rose-300">
                degraded
              </span>
            )}
          </div>

          {trace.tools.length > 0 && (
            <Section title="Tool calls" count={trace.tools.length}>
              {trace.tools.map((t, i) => (
                <ToolBlock key={i} tool={t} />
              ))}
            </Section>
          )}

          {trace.prompts.length > 0 && (
            <Section title="Prompt traces" count={trace.prompts.length}>
              {trace.prompts.map((p, i) => (
                <PromptBlock key={i} prompt={p} index={i} />
              ))}
            </Section>
          )}

          {trace.notices.length > 0 && (
            <Section title="Resilience" count={trace.notices.length}>
              {trace.notices.map((n, i) => (
                <div
                  key={i}
                  className={`break-words rounded border border-ink-700 bg-ink-800 p-2 font-mono text-[10px] leading-relaxed ${
                    n.kind === "error" ? "text-rose-300" : "text-amber-300"
                  }`}
                >
                  [{n.kind}] {n.text}
                </div>
              ))}
            </Section>
          )}

          {trace.citations.length > 0 && (
            <Section title="Retrieved context" count={trace.citations.length}>
              {trace.citations.map((c, i) => (
                <div key={i} className="min-w-0 rounded border border-ink-700 bg-ink-800 p-2">
                  <div className="flex items-baseline justify-between gap-2 font-mono text-[10px]">
                    <span className="min-w-0 truncate text-accent-soft">{c.source}</span>
                    <span className="shrink-0 text-ink-400">{c.score.toFixed(3)}</span>
                  </div>
                  <p className="mt-1 line-clamp-3 break-words text-[11px] leading-relaxed text-ink-400">
                    {c.snippet}
                  </p>
                </div>
              ))}
            </Section>
          )}

          <Section title="Usage">
            <div className="grid grid-cols-2 gap-1.5 font-mono text-[10px] text-ink-300">
              <div className="rounded bg-ink-800 px-2 py-1">in {trace.usage.prompt_tokens}</div>
              <div className="rounded bg-ink-800 px-2 py-1">out {trace.usage.completion_tokens}</div>
              <div className="rounded bg-ink-800 px-2 py-1">{totalTokens} tok</div>
              <div className="rounded bg-ink-800 px-2 py-1">${trace.usage.cost_usd.toFixed(6)}</div>
              <div className="col-span-2 truncate rounded bg-ink-800 px-2 py-1 text-ink-400">
                {trace.usage.provider ?? "openai"}/{trace.usage.model ?? "—"}
              </div>
            </div>

            {/* Realtime bills audio ~4x text output, so the split is the answer to
                "why did that turn cost so much". */}
            {trace.usage.realtime_tokens && (
              <div className="mt-1.5 rounded border border-ink-700 bg-ink-800 p-2">
                <div className="mb-1 font-mono text-[10px] uppercase text-ink-500">
                  audio vs text
                </div>
                <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 font-mono text-[10px] text-ink-300">
                  <div>audio in: {trace.usage.realtime_tokens.audio_in}</div>
                  <div>audio out: {trace.usage.realtime_tokens.audio_out}</div>
                  <div>text in: {trace.usage.realtime_tokens.text_in}</div>
                  <div>text out: {trace.usage.realtime_tokens.text_out}</div>
                  {trace.usage.realtime_tokens.cached_in > 0 && (
                    <div className="col-span-2 text-emerald-300">
                      cached in: {trace.usage.realtime_tokens.cached_in}
                    </div>
                  )}
                </div>
                {trace.usage.cost_breakdown && (
                  <div className="mt-1.5 space-y-0.5 border-t border-ink-700 pt-1.5 font-mono text-[10px]">
                    {Object.entries(trace.usage.cost_breakdown)
                      .sort((a, b) => b[1] - a[1])
                      .map(([k, v]) => (
                        <div key={k} className="flex justify-between gap-2">
                          <span className="text-ink-400">{k.replace(/_/g, " ")}</span>
                          <span className="text-ink-300">${v.toFixed(6)}</span>
                        </div>
                      ))}
                  </div>
                )}
              </div>
            )}
          </Section>

          {trace.degradedReason && (
            <div className="break-words rounded border border-rose-500/30 bg-rose-500/10 p-2 font-mono text-[10px] leading-relaxed text-rose-300">
              {trace.degradedReason}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function ObservabilityDrawer({
  open,
  onClose,
  messages,
  voiceTraces = [],
}: {
  open: boolean;
  onClose: () => void;
  messages: ChatMessage[];
  /** Voice turns are priced from the Realtime usage block in the browser, so they
   *  arrive separately from chat traces — but render through the same path. */
  voiceTraces?: Trace[];
}) {
  const chatTraces = messages.filter((m) => m.trace).map((m) => m.trace!) as Trace[];
  const traces = [...chatTraces, ...voiceTraces];
  const totals = traces.reduce(
    (acc, t) => ({
      tokens: acc.tokens + t.usage.prompt_tokens + t.usage.completion_tokens,
      cost: acc.cost + t.usage.cost_usd,
      esc: acc.esc + (t.escalated ? 1 : 0),
      deg: acc.deg + (t.degraded ? 1 : 0),
      tools: acc.tools + t.tools.length,
      voice: acc.voice + (t.channel === "voice" ? 1 : 0),
    }),
    { tokens: 0, cost: 0, esc: 0, deg: 0, tools: 0, voice: 0 },
  );

  return (
    // A flex sibling, not an overlay: opening it narrows the conversation rather than
    // covering the composer. `overflow-hidden` + a fixed-width inner panel keeps the
    // content from reflowing while the width animates.
    <aside
      aria-hidden={!open}
      className={`h-full shrink-0 overflow-hidden border-ink-700 bg-ink-950 transition-[width] duration-300 ease-out ${
        open ? "w-[min(400px,88vw)] border-l" : "w-0"
      }`}
    >
      <div className="flex h-full w-[min(400px,88vw)] flex-col">
        <div className="flex shrink-0 items-center justify-between border-b border-ink-700 px-4 py-2.5">
          <h2 className="text-sm font-semibold text-ink-200">Observability</h2>
          <button
            onClick={onClose}
            className="rounded p-1 text-ink-400 transition hover:bg-ink-800 hover:text-ink-200"
            aria-label="Close observability drawer"
          >
            ✕
          </button>
        </div>

        <div className="grid shrink-0 grid-cols-2 gap-2 p-3">
          <Stat label="Turns" value={String(traces.length)} />
          <Stat label="Tokens" value={totals.tokens.toLocaleString()} />
          <Stat label="Est. cost" value={`$${totals.cost.toFixed(5)}`} />
          <Stat label="Tool calls" value={String(totals.tools)} />
          {totals.voice > 0 && (
            <div className="col-span-2">
              <Stat
                label="Channels"
                value={`${traces.length - totals.voice} chat · ${totals.voice} voice`}
              />
            </div>
          )}
          {(totals.esc > 0 || totals.deg > 0) && (
            <div className="col-span-2">
              <Stat
                label="Escalations / degraded"
                value={`${totals.esc} escalated · ${totals.deg} degraded`}
                tone="warn"
              />
            </div>
          )}
        </div>

        <div className="min-h-0 flex-1 space-y-2 overflow-y-auto overflow-x-hidden px-3 pb-6">
          {traces.length === 0 ? (
            <p className="px-2 pt-8 text-center text-xs leading-relaxed text-ink-400">
              Send a message or start a voice call to see prompt traces, tool calls,
              retrieved context, latency, tokens and estimated cost — newest first.
              Voice turns are priced from the Realtime usage block, with the audio/text
              split broken out.
            </p>
          ) : (
            [...traces].reverse().map((t, i) => <TraceCard key={traces.length - i} trace={t} index={i} />)
          )}
        </div>
      </div>
    </aside>
  );
}
