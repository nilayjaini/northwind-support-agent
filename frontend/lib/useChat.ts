"use client";
import { useCallback, useRef, useState } from "react";
import { streamChat, resetSession } from "./api";
import { EMPTY_LIVE, TurnAccumulator, type LiveView } from "./turn";
import type { ChatMessage, Trace } from "./types";

export type LiveState = LiveView;

/**
 * React binding over `TurnAccumulator`. This file owns state and effects only —
 * the meaning of each stream event lives in `lib/turn.ts`, which is unit-tested.
 */
export function useChat(sessionId: string) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [live, setLive] = useState<LiveState>(EMPTY_LIVE);
  const [isStreaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const send = useCallback(
    async (message: string) => {
      if (!message.trim() || isStreaming) return;
      setError(null);
      setMessages((m) => [...m, { role: "user", content: message }]);
      setDraft("");
      setLive(EMPTY_LIVE);
      setStreaming(true);

      const started = performance.now();
      const ctrl = new AbortController();
      abortRef.current = ctrl;

      const turn = new TurnAccumulator(message);
      let aborted = false;

      try {
        for await (const ev of streamChat(sessionId, message, ctrl.signal)) {
          const textChanged = turn.apply(ev);
          if (textChanged) setDraft(turn.text);
          else setLive(turn.live);
          if (ev.type === "error") setError(ev.error);
        }
      } catch (e) {
        if ((e as Error)?.name === "AbortError") {
          aborted = true; // user pressed stop — not an error
        } else {
          setError(e instanceof Error ? e.message : "stream error");
          setMessages((m) => [...m, {
            role: "assistant",
            content: "⚠️ Couldn't reach the agent. Is the backend running on :8000?",
          }]);
          setStreaming(false);
          setDraft("");
          setLive(EMPTY_LIVE);
          abortRef.current = null;
          return;
        }
      }

      // Always commit a turn: complete, stopped, or transport-dropped.
      const outcome = turn.sawFinal ? "complete" : aborted ? "aborted" : "lost";
      const trace: Trace = turn.build(outcome, Math.round(performance.now() - started));
      if (!(outcome === "aborted" && !trace.answer.replace("…(stopped)", "").trim())) {
        setMessages((m) => [...m, { role: "assistant", content: trace.answer, trace }]);
      }

      setStreaming(false);
      setDraft("");
      setLive(EMPTY_LIVE);
      abortRef.current = null;
    },
    [sessionId, isStreaming],
  );

  const stop = useCallback(() => abortRef.current?.abort(), []);

  const reset = useCallback(async () => {
    abortRef.current?.abort();
    setMessages([]);
    setDraft("");
    setLive(EMPTY_LIVE);
    setError(null);
    await resetSession(sessionId).catch(() => {});
  }, [sessionId]);

  return { messages, draft, live, isStreaming, error, send, stop, reset };
}
