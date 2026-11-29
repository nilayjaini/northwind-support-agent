import type { StreamEvent } from "./types";
import { SSEFramer } from "./sse";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

/**
 * POST /chat/stream and yield parsed SSE events as they arrive.
 * Native EventSource is GET-only, so we read the fetch body stream and parse
 * `event:`/`data:` frames (separated by a blank line) ourselves.
 */
export async function* streamChat(
  sessionId: string,
  message: string,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const res = await fetch(`${API_BASE}/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message }),
    signal,
  });
  if (!res.ok || !res.body) {
    throw new Error(`chat stream failed: ${res.status} ${await res.text()}`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const framer = new SSEFramer();

  const emit = function* (frames: { event: string | null; data: string }[]) {
    for (const frame of frames) {
      const data = frame.data.trim();
      if (!data || data === "{}") continue; // terminal `done` frame carries no payload
      let parsed: StreamEvent;
      try {
        parsed = JSON.parse(data) as StreamEvent;
      } catch {
        continue; // malformed partial — skip rather than kill the stream
      }
      yield parsed;
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      yield* emit(framer.push(decoder.decode(value, { stream: true })));
    }
    // Flush the decoder and any frame the server left unterminated.
    yield* emit(framer.push(decoder.decode()));
    yield* emit(framer.flush());
  } finally {
    reader.cancel().catch(() => {});
  }
}

export async function fetchTraces(sessionId: string) {
  const res = await fetch(`${API_BASE}/sessions/${sessionId}/traces`);
  return res.json();
}

/** Server-side session memory, shared by chat and voice. */
export async function fetchHistory(
  sessionId: string,
): Promise<{ history: { role: string; content: string }[] }> {
  const res = await fetch(`${API_BASE}/sessions/${sessionId}/history`);
  if (!res.ok) throw new Error(`history fetch failed: ${res.status}`);
  return res.json();
}

export async function resetSession(sessionId: string) {
  await fetch(`${API_BASE}/sessions/${sessionId}/reset`, { method: "POST" });
}

export async function checkHealth() {
  const res = await fetch(`${API_BASE}/health`);
  return res.json();
}
