"use client";
import { useEffect, useRef } from "react";
import { Waveform } from "./Waveform";
import type { VoiceTurn } from "@/lib/useVoice";
import type { VoiceStatus, VoiceToolEvent } from "@/lib/voice";

const TOOL_LABEL: Record<string, string> = {
  verify_identity: "Verify identity",
  check_subscription_tier: "Check tier",
  check_contract_status: "Check contract",
  get_tier_docs: "Tier docs",
  execute_action: "Execute action",
  search_support_policies: "Search policies",
};

const STATUS: Record<VoiceStatus, { label: string; tone: string }> = {
  idle: { label: "Off", tone: "text-ink-400" },
  connecting: { label: "Connecting…", tone: "text-amber-300" },
  listening: { label: "Listening", tone: "text-accent-soft" },
  thinking: { label: "Thinking…", tone: "text-amber-300" },
  speaking: { label: "Speaking", tone: "text-emerald-300" },
  error: { label: "Error", tone: "text-rose-300" },
};

export function VoicePanel({
  status,
  turns,
  tools,
  levels,
  error,
  interruptions,
  onStop,
}: {
  status: VoiceStatus;
  turns: VoiceTurn[];
  tools: VoiceToolEvent[];
  levels: { mic: number; agent: number };
  error: string | null;
  interruptions: number;
  onStop: () => void;
}) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  const s = STATUS[status];
  const live = status !== "idle" && status !== "error";

  return (
    <div className="mx-auto w-full max-w-3xl">
      <div className="overflow-hidden rounded-2xl border border-ink-700 bg-ink-900">
        <div className="flex items-center justify-between gap-3 border-b border-ink-700 px-4 py-2.5">
          <div className="flex min-w-0 items-center gap-2">
            <span
              className={`inline-block h-2 w-2 shrink-0 rounded-full ${
                status === "speaking"
                  ? "bg-emerald-400"
                  : status === "listening"
                    ? "bg-accent animate-pulseDot"
                    : status === "error"
                      ? "bg-rose-400"
                      : "bg-amber-400 animate-pulseDot"
              }`}
            />
            <span className={`text-xs font-medium ${s.tone}`}>{s.label}</span>
            {interruptions > 0 && (
              <span
                className="rounded-full border border-ink-600 bg-ink-800 px-2 py-0.5 font-mono text-[10px] text-ink-300"
                title="Times you spoke over the agent and it yielded"
              >
                {interruptions} interruption{interruptions > 1 ? "s" : ""}
              </span>
            )}
          </div>
          <button
            onClick={onStop}
            className="shrink-0 rounded-lg border border-ink-700 px-2.5 py-1 text-xs text-ink-300 transition hover:border-rose-500/60 hover:text-rose-300"
          >
            End call
          </button>
        </div>

        <div className="px-4 pt-3">
          <Waveform mic={levels.mic} agent={levels.agent} active={live} />
          <div className="flex justify-center gap-4 pb-1 text-[10px] text-ink-500">
            <span className="flex items-center gap-1">
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-accent-soft" /> you
            </span>
            <span className="flex items-center gap-1">
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-400" /> agent
            </span>
          </div>
        </div>

        {tools.length > 0 && (
          <div className="flex flex-wrap gap-1.5 border-t border-ink-700 px-4 py-2">
            {tools.map((t, i) => (
              <span
                key={`${t.name}-${i}`}
                title={t.error ?? undefined}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] ${
                  t.status === "error"
                    ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                    : t.status === "running"
                      ? "border-ink-600 bg-ink-800 text-ink-300"
                      : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                }`}
              >
                <span
                  className={`inline-block h-1.5 w-1.5 rounded-full ${
                    t.status === "running"
                      ? "bg-accent-soft animate-pulseDot"
                      : t.status === "error"
                        ? "bg-rose-400"
                        : "bg-emerald-400"
                  }`}
                />
                {TOOL_LABEL[t.name] ?? t.name}
                {t.latencyMs != null && <span className="text-ink-400">{t.latencyMs}ms</span>}
              </span>
            ))}
          </div>
        )}

        <div className="max-h-56 overflow-y-auto border-t border-ink-700 px-4 py-3">
          {turns.length === 0 ? (
            <p className="py-3 text-center text-xs text-ink-400">
              {status === "connecting"
                ? "Opening the line…"
                : "Start talking — try “I need a refund on my last charge.” Interrupt any time."}
            </p>
          ) : (
            <div className="space-y-2">
              {turns.map((t) => (
                <div key={t.id} className="flex gap-2 text-sm">
                  <span
                    className={`shrink-0 font-mono text-[10px] uppercase leading-5 ${
                      t.role === "user" ? "text-accent-soft" : "text-emerald-300"
                    }`}
                  >
                    {t.role === "user" ? "you" : "agent"}
                  </span>
                  <p
                    className={`min-w-0 break-words leading-relaxed ${
                      t.done ? "text-ink-200" : "text-ink-300"
                    }`}
                  >
                    {t.text}
                    {!t.done && <span className="ml-0.5 animate-pulseDot text-ink-400">▍</span>}
                  </p>
                </div>
              ))}
              <div ref={endRef} />
            </div>
          )}
        </div>

        {error && (
          <div className="break-words border-t border-rose-500/30 bg-rose-500/10 px-4 py-2 font-mono text-[11px] text-rose-300">
            {error}
          </div>
        )}
      </div>
      <p className="mt-1.5 text-center text-[10px] text-ink-500">
        Voice and chat share one session — the agent already knows what you typed, and
        anything you say here carries back.
      </p>
    </div>
  );
}
