/**
 * OpenAI Realtime voice client (WebRTC).
 *
 * Why WebRTC and not a server relay: the browser peers directly with OpenAI, so audio
 * never takes an extra hop through our backend. Our server's only job is minting a
 * short-lived ephemeral token (`ek_...`) — the real API key never reaches the client.
 *
 * Why the GA endpoints: `/v1/realtime/sessions` + `gpt-4o-realtime-preview` are retired
 * (they 404 / model_not_found). This targets `POST /v1/realtime/calls` with a client
 * secret minted from `/v1/realtime/client_secrets`.
 *
 * Interruption ("barge-in") is handled in two halves:
 *   - server side: `turn_detection.interrupt_response = true` makes OpenAI cancel the
 *     in-flight response as soon as it detects the caller speaking again;
 *   - client side: we must ALSO stop the audio already buffered in the output element,
 *     or the caller keeps hearing a sentence the model has already abandoned.
 * Handling only one half is the classic bug — it sounds like the agent ignored you.
 */
import { API_BASE } from "./api";

const REALTIME_CALLS_URL = "https://api.openai.com/v1/realtime/calls";

export type VoiceStatus =
  | "idle"
  | "connecting"
  | "listening"
  | "thinking"
  | "speaking"
  | "error";

export interface VoiceTranscriptItem {
  id: string;
  role: "user" | "assistant";
  text: string;
  done: boolean;
}

export interface VoiceToolEvent {
  name: string;
  status: "running" | "ok" | "error";
  latencyMs?: number;
  error?: string | null;
}

export interface VoiceHandlers {
  onStatus: (s: VoiceStatus) => void;
  onTranscript: (item: VoiceTranscriptItem) => void;
  onTool: (ev: VoiceToolEvent) => void;
  onLevels: (mic: number, agent: number) => void;
  onError: (message: string) => void;
  onInterrupt: () => void;
}

/** Smoothed RMS level (0..1) from an AnalyserNode, for the waveform. */
function levelOf(analyser: AnalyserNode, buf: Uint8Array): number {
  analyser.getByteTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) {
    const v = (buf[i] - 128) / 128;
    sum += v * v;
  }
  return Math.min(1, Math.sqrt(sum / buf.length) * 3.2);
}

export class VoiceSession {
  private pc: RTCPeerConnection | null = null;
  private dc: RTCDataChannel | null = null;
  private mic: MediaStream | null = null;
  private audioEl: HTMLAudioElement | null = null;
  private ctx: AudioContext | null = null;
  private raf = 0;
  private closed = false;
  constructor(
    private readonly sessionId: string,
    private readonly h: VoiceHandlers,
  ) {}

  async start(): Promise<void> {
    this.closed = false;
    this.h.onStatus("connecting");

    // 1) Ephemeral token from OUR backend (seeded with the chat transcript).
    const res = await fetch(`${API_BASE}/realtime/session`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: this.sessionId }),
    });
    if (!res.ok) {
      throw new Error(`could not start voice session: ${res.status} ${await res.text()}`);
    }
    const { client_secret, model } = (await res.json()) as {
      client_secret: string;
      model: string;
    };

    // 2) Microphone. Browser echo cancellation matters here: without it the agent
    //    hears its own voice through the speakers and interrupts itself.
    this.mic = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });

    // 3) Peer connection.
    const pc = new RTCPeerConnection();
    this.pc = pc;

    this.audioEl = document.createElement("audio");
    this.audioEl.autoplay = true;
    pc.ontrack = (e) => {
      if (this.audioEl) this.audioEl.srcObject = e.streams[0];
      this.meterAgent(e.streams[0]);
    };
    this.mic.getTracks().forEach((t) => pc.addTrack(t, this.mic!));

    const dc = pc.createDataChannel("oai-events");
    this.dc = dc;
    dc.onmessage = (e) => this.onServerEvent(JSON.parse(e.data));
    dc.onerror = () => this.h.onError("voice data channel error");

    pc.onconnectionstatechange = () => {
      if (this.closed) return;
      if (pc.connectionState === "failed" || pc.connectionState === "disconnected") {
        this.h.onError("voice connection lost");
        this.h.onStatus("error");
      }
    };

    // 4) SDP exchange, authenticated with the ephemeral token.
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    const sdpRes = await fetch(`${REALTIME_CALLS_URL}?model=${encodeURIComponent(model)}`, {
      method: "POST",
      body: offer.sdp,
      headers: { Authorization: `Bearer ${client_secret}`, "Content-Type": "application/sdp" },
    });
    if (!sdpRes.ok) {
      throw new Error(`realtime handshake failed: ${sdpRes.status} ${await sdpRes.text()}`);
    }
    await pc.setRemoteDescription({ type: "answer", sdp: await sdpRes.text() });

    this.meterMic();
    this.h.onStatus("listening");
  }

  /** Mic level for the waveform. */
  private meterMic() {
    if (!this.mic) return;
    this.ctx = this.ctx ?? new AudioContext();
    const analyser = this.ctx.createAnalyser();
    analyser.fftSize = 512;
    this.ctx.createMediaStreamSource(this.mic).connect(analyser);
    const buf = new Uint8Array(analyser.frequencyBinCount);
    this.micAnalyser = { analyser, buf };
    const tick = () => {
      if (this.closed) return;
      const m = this.micAnalyser ? levelOf(this.micAnalyser.analyser, this.micAnalyser.buf) : 0;
      const a = this.agentAnalyser ? levelOf(this.agentAnalyser.analyser, this.agentAnalyser.buf) : 0;
      this.h.onLevels(m, a);
      this.raf = requestAnimationFrame(tick);
    };
    this.raf = requestAnimationFrame(tick);
  }

  private micAnalyser: { analyser: AnalyserNode; buf: Uint8Array } | null = null;
  private agentAnalyser: { analyser: AnalyserNode; buf: Uint8Array } | null = null;

  /** Agent level, so the waveform shows who is talking. */
  private meterAgent(stream: MediaStream) {
    this.ctx = this.ctx ?? new AudioContext();
    const analyser = this.ctx.createAnalyser();
    analyser.fftSize = 512;
    this.ctx.createMediaStreamSource(stream).connect(analyser);
    this.agentAnalyser = { analyser, buf: new Uint8Array(analyser.frequencyBinCount) };
  }

  private send(event: unknown) {
    if (this.dc?.readyState === "open") this.dc.send(JSON.stringify(event));
  }

  /**
   * Client half of barge-in: drop audio already buffered in the <audio> element.
   * The server cancels generation, but packets in flight would otherwise keep playing.
   */
  private cutAgentAudio() {
    const el = this.audioEl;
    if (!el) return;
    const stream = el.srcObject as MediaStream | null;
    el.srcObject = null;
    if (stream) el.srcObject = stream; // re-attach: flushes the jitter buffer
  }

  /**
   * Push the WHOLE ordered transcript to the backend.
   *
   * Not one turn at a time: the Realtime API transcribes caller audio asynchronously,
   * so `input_audio_transcription.completed` can land after the assistant has already
   * replied. Posting per turn therefore wrote them out of order — a closing
   * "thanks, bye" ended up above the question that opened the call. This client is the
   * only party that knows the real order, so it sends the full list and the server
   * replaces the call's turns (idempotent).
   */
  private syncTimer: ReturnType<typeof setTimeout> | null = null;

  private scheduleSync(immediate = false) {
    if (this.syncTimer) clearTimeout(this.syncTimer);
    const run = () => {
      this.syncTimer = null;
      const turns = this.order
        .map((id) => this.items.get(id))
        .filter((t): t is { role: "user" | "assistant"; text: string } => !!t && !!t.text.trim())
        .map((t) => ({ role: t.role, text: t.text.trim() }));
      if (!turns.length) return;
      void fetch(`${API_BASE}/realtime/transcript`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: this.sessionId, turns }),
      }).catch(() => {});
    };
    if (immediate) run();
    else this.syncTimer = setTimeout(run, 400); // coalesce bursts of completions
  }

  /** Conversation order, as the server created the items — the source of truth. */
  private order: string[] = [];
  private items = new Map<string, { role: "user" | "assistant"; text: string }>();

  private note(id: string, role: "user" | "assistant", text: string) {
    if (!this.items.has(id)) {
      this.items.set(id, { role, text });
      this.order.push(id);
    } else {
      this.items.get(id)!.text = text;
    }
  }

  /** Execute a tool the voice model asked for, through our shared backend registry. */
  private async runTool(callId: string, name: string, argsJson: string) {
    this.h.onTool({ name, status: "running" });
    let args: Record<string, unknown> = {};
    try {
      args = JSON.parse(argsJson || "{}");
    } catch {
      args = {};
    }

    let payload: unknown;
    let status: "ok" | "error" = "ok";
    let latencyMs: number | undefined;
    let error: string | null = null;
    try {
      const r = await fetch(`${API_BASE}/agent/tool`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, arguments: args, session_id: this.sessionId }),
      });
      const data = await r.json();
      payload = data.result;
      status = data.status === "error" ? "error" : "ok";
      latencyMs = data.latency_ms;
      error = data.error ?? null;
    } catch (e) {
      status = "error";
      error = e instanceof Error ? e.message : "tool call failed";
      payload = { error };
    }
    this.h.onTool({ name, status, latencyMs, error });

    // The model needs output for EVERY call id or the conversation stalls mid-sentence,
    // so an error is returned as data rather than thrown away.
    this.send({
      type: "conversation.item.create",
      item: {
        type: "function_call_output",
        call_id: callId,
        output: JSON.stringify(payload ?? { error }),
      },
    });
    this.send({ type: "response.create" });
  }

  private onServerEvent(ev: Record<string, any>) {
    // `conversation.item.added` arrives in true conversation order, before the
    // (async) transcription for that item. Reserving the slot here is what keeps the
    // synced transcript ordered even when transcripts complete out of order.
    if (ev.type === "conversation.item.added" && ev.item?.id) {
      const role = ev.item.role;
      if (role === "user" || role === "assistant") this.note(ev.item.id, role, "");
    }

    switch (ev.type) {
      // --- caller speech ---------------------------------------------------------
      case "input_audio_buffer.speech_started":
        // Barge-in: the caller started talking over the agent.
        this.cutAgentAudio();
        this.h.onInterrupt();
        this.h.onStatus("listening");
        break;

      case "conversation.item.input_audio_transcription.delta":
        this.h.onTranscript({
          id: ev.item_id, role: "user", text: ev.delta ?? "", done: false,
        });
        break;

      case "conversation.item.input_audio_transcription.completed":
        this.h.onTranscript({
          id: ev.item_id, role: "user", text: ev.transcript ?? "", done: true,
        });
        this.note(ev.item_id, "user", ev.transcript ?? "");
        this.scheduleSync();
        this.h.onStatus("thinking");
        break;

      // --- agent speech ----------------------------------------------------------
      case "response.output_audio_transcript.delta":
        this.h.onStatus("speaking");
        this.h.onTranscript({
          id: ev.item_id, role: "assistant", text: ev.delta ?? "", done: false,
        });
        break;

      case "response.output_audio_transcript.done":
        this.h.onTranscript({
          id: ev.item_id, role: "assistant", text: ev.transcript ?? "", done: true,
        });
        this.note(ev.item_id, "assistant", ev.transcript ?? "");
        this.scheduleSync();
        break;

      // --- tools -----------------------------------------------------------------
      case "response.function_call_arguments.done":
        void this.runTool(ev.call_id, ev.name, ev.arguments);
        break;

      case "response.done": {
        const status = ev.response?.status;
        // `cancelled` is the expected outcome of a barge-in, not a failure.
        if (status === "failed") {
          this.h.onError(ev.response?.status_details?.error?.message ?? "voice response failed");
        }
        if (!this.closed) this.h.onStatus("listening");
        break;
      }

      case "error":
        this.h.onError(ev.error?.message ?? "realtime error");
        break;
    }
  }

  stop() {
    this.closed = true;
    this.scheduleSync(true);   // flush before tearing down
    cancelAnimationFrame(this.raf);
    this.mic?.getTracks().forEach((t) => t.stop());
    this.dc?.close();
    this.pc?.close();
    void this.ctx?.close();
    if (this.audioEl) this.audioEl.srcObject = null;
    this.mic = null;
    this.pc = null;
    this.dc = null;
    this.ctx = null;
    this.micAnalyser = null;
    this.agentAnalyser = null;
    this.h.onLevels(0, 0);
    this.h.onStatus("idle");
  }
}
