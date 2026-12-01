"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { streamChat, resetSession, fetchHistory } from "./api";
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

  /**
   * Pull server-side session memory into the transcript. Called when a voice call
   * ends: those turns were spoken, so the chat view has never seen them. Turns that
   * already carry a trace are kept as-is so we don't discard their observability data.
   */
  const refreshHistory = useCallback(async () => {
    try {
      const { history } = await fetchHistory(sessionId);
      setMessages((prev) => {
        const merged: ChatMessage[] = [];
        let cursor = 0;
        for (const h of history) {
          if (h.role !== "user" && h.role !== "assistant") continue;
          const existing = prev[cursor];
          if (existing && existing.role === h.role && existing.content === h.content) {
            merged.push(existing); // keep the richer local copy (it has the trace)
          } else {
            merged.push({ role: h.role, content: h.content });
          }
          cursor++;
        }
        return merged;
      });
    } catch {
      // Non-fatal: the chat transcript just stays as it was.
    }
  }, [sessionId]);

  const reset = useCallback(async () => {
    abortRef.current?.abort();
    setMessages([]);
    setDraft("");
    setLive(EMPTY_LIVE);
    setError(null);
    await resetSession(sessionId).catch(() => {});
  }, [sessionId]);

  // Restore the conversation on mount. Without this the durable session id would be
  // pointless: the server remembered the transcript, but the UI started blank, so a
  // refresh still LOOKED like amnesia. Runs when the id changes, which is also what
  // clears the view when the user starts a new session.
  useEffect(() => {
    setMessages([]);
    setDraft("");
    setLive(EMPTY_LIVE);
    setError(null);
    if (sessionId) void refreshHistory();
  }, [sessionId, refreshHistory]);

  return { messages, draft, live, isStreaming, error, send, stop, reset, refreshHistory };
}
