/**
 * Minimal, spec-correct Server-Sent Events frame parser.
 *
 * Why this exists as its own module: native `EventSource` is GET-only, so the chat
 * stream (a POST) has to be read off `fetch().body` and framed by hand.
 *
 * The subtlety that bit us in production: SSE frames are separated by a BLANK LINE,
 * and the line terminator is server-dependent — `sse_starlette` emits CRLF, so frames
 * end with `\r\n\r\n`, which contains NO two consecutive `\n` characters. Splitting on
 * `"\n\n"` therefore matched nothing, every event was buffered forever, and the UI sat
 * there until the socket closed. Per the spec a parser must accept `\r\n`, `\n` AND
 * `\r`. `lib/sse.test.ts` pins all three.
 */

/** Blank-line frame separator in any of the three spec-legal line endings. */
const FRAME_SEPARATOR = /\r\n\r\n|\n\n|\r\r/;
/** Single line break, any ending. */
const LINE_BREAK = /\r\n|\n|\r/;

export interface SSEFrame {
  event: string | null;
  data: string;
}

/**
 * Parse one complete frame. Returns null for frames carrying no data
 * (comments/keep-alives such as `: ping`), which callers should ignore.
 */
export function parseFrame(frame: string): SSEFrame | null {
  let event: string | null = null;
  const dataLines: string[] = [];

  for (const line of frame.split(LINE_BREAK)) {
    if (!line || line.startsWith(":")) continue; // comment / keep-alive
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    // Spec: exactly one leading space after the colon is stripped, no more.
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);

    if (field === "event") event = value;
    else if (field === "data") dataLines.push(value);
  }

  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join("\n") };
}

/**
 * Incremental framer. Feed it decoded chunks; it yields complete frames and keeps
 * any trailing partial frame buffered.
 *
 * Holding the raw buffer (rather than normalising each chunk) is deliberate: a CRLF
 * can be split across two network reads, and normalising per chunk would corrupt the
 * separator. Matching on the accumulated buffer handles that correctly.
 */
export class SSEFramer {
  private buffer = "";

  push(chunk: string): SSEFrame[] {
    this.buffer += chunk;
    const out: SSEFrame[] = [];
    while (true) {
      const match = FRAME_SEPARATOR.exec(this.buffer);
      if (!match) break;
      const frame = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      const parsed = parseFrame(frame);
      if (parsed) out.push(parsed);
    }
    return out;
  }

  /** Flush a trailing frame the server never terminated with a blank line. */
  flush(): SSEFrame[] {
    const rest = this.buffer.trim();
    this.buffer = "";
    if (!rest) return [];
    const parsed = parseFrame(rest);
    return parsed ? [parsed] : [];
  }
}
