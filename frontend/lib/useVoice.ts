"use client";
import { useCallback, useRef, useState } from "react";
import { VoiceSession, type VoiceStatus, type VoiceToolEvent } from "./voice";
import type { Trace } from "./types";

export interface VoiceTurn {
  id: string;
  role: "user" | "assistant";
  text: string;
  done: boolean;
}

export function useVoice(sessionId: string, onClosed?: () => void) {
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [turns, setTurns] = useState<VoiceTurn[]>([]);
  const [tools, setTools] = useState<VoiceToolEvent[]>([]);
  const [levels, setLevels] = useState<{ mic: number; agent: number }>({ mic: 0, agent: 0 });
  const [error, setError] = useState<string | null>(null);
  const [interruptions, setInterruptions] = useState(0);
  // Voice turn traces, shaped by the backend to match chat traces so the drawer
  // renders both through one code path.
  const [traces, setTraces] = useState<Trace[]>([]);
  const ref = useRef<VoiceSession | null>(null);

  const upsert = useCallback((item: VoiceTurn) => {
    setTurns((prev) => {
      const i = prev.findIndex((t) => t.id === item.id);
      if (i === -1) return [...prev, item];
      const next = [...prev];
      // Deltas append; a `done` event carries the authoritative full transcript.
      next[i] = item.done
        ? { ...next[i], text: item.text || next[i].text, done: true }
        : { ...next[i], text: next[i].text + item.text };
      return next;
    });
  }, []);

  const start = useCallback(async () => {
    if (ref.current) return;
    setError(null);
    setTurns([]);
    setTools([]);
    setInterruptions(0);
    setTraces([]);

    const session = new VoiceSession(sessionId, {
      onStatus: setStatus,
      onTranscript: upsert,
      onTool: (ev) =>
        setTools((prev) => {
          // Resolve the earliest still-running call with this name (FIFO).
          if (ev.status === "running") return [...prev, ev];
          let matched = false;
          return prev.map((t) => {
            if (!matched && t.name === ev.name && t.status === "running") {
              matched = true;
              return ev;
            }
            return t;
          });
        }),
      onLevels: (mic, agent) => setLevels({ mic, agent }),
      onError: (m) => setError(m),
      onTrace: (raw) => {
        const d = raw as Record<string, any>;
        setTraces((prev) => [...prev, {
          channel: "voice",
          message: d.message ?? "(spoken turn)",
          answer: d.answer ?? "",
          grounded: !!d.grounded,
          escalated: !!d.escalated,
          degraded: !!d.degraded,
          degradedReason: d.degraded_reason ?? null,
          maxScore: d.max_score ?? 0,
          citations: d.citations ?? [],
          tools: d.tool_events ?? [],
          prompts: d.prompt_traces ?? [],
          notices: [],
          usage: d.usage ?? { prompt_tokens: 0, completion_tokens: 0, cost_usd: 0 },
          latencyMs: d.latency_ms ?? 0,
          serverLatencyMs: d.latency_ms ?? 0,
        }]);
      },
      onInterrupt: () => setInterruptions((n) => n + 1),
    });

    ref.current = session;
    try {
      await session.start();
    } catch (e) {
      const msg = e instanceof Error ? e.message : "could not start voice";
      setError(
        /Permission|NotAllowed/i.test(msg)
          ? "Microphone access was blocked. Allow it in your browser and try again."
          : msg,
      );
      setStatus("error");
      session.stop();
      ref.current = null;
    }
  }, [sessionId, upsert]);

  const stop = useCallback(() => {
    ref.current?.stop();
    ref.current = null;
    setStatus("idle");
    setLevels({ mic: 0, agent: 0 });
    onClosed?.();
  }, [onClosed]);

  const toggle = useCallback(() => {
    if (ref.current) stop();
    else void start();
  }, [start, stop]);

  return { status, turns, tools, levels, error, interruptions, traces,
           active: status !== "idle", start, stop, toggle };
}
