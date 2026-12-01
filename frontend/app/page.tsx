"use client";
import { useEffect, useRef, useState } from "react";
import { useChat } from "@/lib/useChat";
import { checkHealth } from "@/lib/api";
import { Message } from "@/components/Message";
import { StepTrail } from "@/components/StepTrail";
import { Composer } from "@/components/Composer";
import { ObservabilityDrawer } from "@/components/ObservabilityDrawer";
import { VoicePanel } from "@/components/VoicePanel";
import { useVoice } from "@/lib/useVoice";
import { loadSessionId, newSessionId } from "@/lib/session";

export default function Home() {
  // Resolved in an effect, not during render: localStorage doesn't exist on the
  // server, and reading it in the initial state would cause a hydration mismatch.
  // Until it resolves the hooks below receive "", which they treat as "do nothing".
  const [sessionId, setSessionId] = useState("");
  useEffect(() => setSessionId(loadSessionId() ?? ""), []);
  const { messages, draft, live, isStreaming, error, send, stop, reset, refreshHistory } =
    useChat(sessionId);
  // Voice and chat share one session id. When a call ends we pull the transcript back
  // into the chat view, so the two interfaces are one conversation, not two.
  const voice = useVoice(sessionId, refreshHistory);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [online, setOnline] = useState<boolean | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    checkHealth().then(() => setOnline(true)).catch(() => setOnline(false));
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, draft, live]);

  const turns = messages.filter((m) => m.trace).length + voice.traces.length;

  return (
    // h-dvh (not h-screen) so mobile browser chrome doesn't clip the composer.
    <div className="flex h-dvh flex-col overflow-hidden bg-ink-950">
      <header className="z-10 flex shrink-0 items-center justify-between gap-3 border-b border-ink-700 bg-ink-900 px-4 py-2.5 sm:px-5">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-accent text-sm font-bold text-white">
            N
          </div>
          <div className="min-w-0">
            <h1 className="truncate text-sm font-semibold text-ink-100">Northwind Support</h1>
            <p className="flex items-center gap-1.5 text-[11px] text-ink-400">
              <span
                className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${
                  online === null ? "bg-ink-500" : online ? "bg-emerald-400" : "bg-rose-400"
                }`}
              />
              <span className="truncate">
                {online === null
                  ? "connecting…"
                  : online
                    ? "agent online"
                    : "backend offline — start it on :8000"}
              </span>
            </p>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            onClick={voice.toggle}
            disabled={isStreaming || !sessionId}
            title={voice.active ? "End the voice call" : "Talk to the agent"}
            className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition disabled:opacity-40 ${
              voice.active
                ? "border-emerald-500/50 bg-emerald-500/15 text-emerald-300"
                : "border-ink-700 text-ink-300 hover:border-ink-500"
            }`}
          >
            🎙 <span className="hidden sm:inline">{voice.active ? "End call" : "Voice"}</span>
            {voice.active && (
              <span className="inline-block h-1.5 w-1.5 animate-pulseDot rounded-full bg-emerald-400" />
            )}
          </button>

          {isStreaming ? (
            <button
              onClick={stop}
              className="rounded-lg border border-ink-700 px-2.5 py-1.5 text-xs text-ink-300 transition hover:border-rose-500/60 hover:text-rose-300"
            >
              ■ Stop
            </button>
          ) : (
            <button
              onClick={() => {
                void reset();
                setSessionId(newSessionId());
              }}
              disabled={messages.length === 0}
              title="Start a new conversation. The previous transcript stays in the support record."
              className="rounded-lg border border-ink-700 px-2.5 py-1.5 text-xs text-ink-300 transition hover:border-ink-500 disabled:opacity-40"
            >
              New session
            </button>
          )}

          <button
            onClick={() => setDrawerOpen((o) => !o)}
            aria-expanded={drawerOpen}
            className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition ${
              drawerOpen
                ? "border-accent/50 bg-accent/15 text-accent-soft"
                : "border-ink-700 bg-ink-800 text-ink-200 hover:border-ink-500"
            }`}
          >
            <span className="hidden sm:inline">Observability</span>
            <span className="sm:hidden">Traces</span>
            {turns > 0 && (
              <span className="rounded bg-ink-700 px-1 font-mono text-[10px] text-ink-300">{turns}</span>
            )}
          </button>
        </div>
      </header>

      {/* Row: chat column + drawer. The drawer is a flex sibling, so opening it
          narrows the conversation instead of covering the composer. */}
      <div className="flex min-h-0 flex-1">
        <div className="flex min-w-0 flex-1 flex-col">
          <main className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden">
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6">
              {messages.length === 0 && !isStreaming && (
                <div className="pt-12 text-center sm:pt-20">
                  <h2 className="text-lg font-medium text-ink-200">How can I help?</h2>
                  <p className="mx-auto mt-2 max-w-md text-sm leading-relaxed text-ink-400">
                    Ask about billing, refunds, tiers or your account. I ground every answer in
                    policy, run verified multi-step actions, and escalate when I&apos;m not sure.
                  </p>
                  <p className="mx-auto mt-4 max-w-md text-xs text-ink-500">
                    Try a suggestion below, then open{" "}
                    <span className="text-ink-400">Observability</span> to see the prompt traces,
                    tool calls and cost behind the answer.
                  </p>
                  <p className="mx-auto mt-2 max-w-md text-xs text-ink-500">
                    This conversation is remembered across refreshes, and across chat and voice.
                  </p>
                </div>
              )}

              {messages.map((m, i) => (
                <Message key={i} msg={m} />
              ))}

              {isStreaming && (
                <div className="flex w-full flex-col gap-2">
                  <StepTrail live={live} streaming={isStreaming} />
                  {draft && (
                    <div className="w-fit max-w-full rounded-2xl rounded-bl-md border border-ink-700 bg-ink-800 px-4 py-3 text-sm leading-relaxed text-ink-200">
                      <p className="whitespace-pre-wrap break-words">{draft}</p>
                    </div>
                  )}
                </div>
              )}

              {voice.error && !voice.active && (
                <div className="break-words rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 font-mono text-[11px] text-rose-300">
                  {voice.error}
                </div>
              )}

              {error && !isStreaming && (
                <div className="break-words rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 font-mono text-[11px] text-rose-300">
                  {error}
                </div>
              )}

              <div ref={bottomRef} />
            </div>
          </main>

          {voice.active ? (
            <div className="shrink-0 border-t border-ink-700 bg-ink-900/80 px-4 py-3 backdrop-blur">
              <VoicePanel
                status={voice.status}
                turns={voice.turns}
                tools={voice.tools}
                levels={voice.levels}
                error={voice.error}
                interruptions={voice.interruptions}
                onStop={voice.stop}
              />
            </div>
          ) : (
            <Composer onSend={send} disabled={isStreaming} />
          )}
        </div>

        <ObservabilityDrawer
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          messages={messages}
          voiceTraces={voice.traces}
        />
      </div>
    </div>
  );
}
