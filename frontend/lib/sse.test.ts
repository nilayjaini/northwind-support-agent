import { describe, expect, it } from "vitest";
import { SSEFramer, parseFrame } from "./sse";

/**
 * The regression this file exists for:
 *
 * `sse_starlette` terminates frames with CRLF, so the separator on the wire is
 * `\r\n\r\n` — which contains no two consecutive `\n`. The original client split on
 * `"\n\n"`, matched nothing, buffered the entire response and yielded ZERO events.
 * The backend was perfect and the chat UI was completely dead; `curl | grep` never
 * caught it because it never ran this parser.
 */
describe("SSE framing across line endings", () => {
  const cases: [string, string][] = [
    ["CRLF (sse_starlette / FastAPI)", "\r\n"],
    ["LF (most Node servers)", "\n"],
    ["CR (legacy)", "\r"],
  ];

  for (const [label, eol] of cases) {
    it(`parses frames terminated with ${label}`, () => {
      const wire =
        `event: token${eol}data: {"type":"token","text":"hi"}${eol}${eol}` +
        `event: final${eol}data: {"type":"final","answer":"hi"}${eol}${eol}`;
      const frames = new SSEFramer().push(wire);
      expect(frames).toHaveLength(2);
      expect(frames[0].event).toBe("token");
      expect(JSON.parse(frames[0].data).text).toBe("hi");
      expect(frames[1].event).toBe("final");
    });
  }
});

describe("SSEFramer buffering", () => {
  it("holds a partial frame until it completes", () => {
    const f = new SSEFramer();
    expect(f.push('event: token\r\ndata: {"type":"to')).toHaveLength(0);
    const frames = f.push('ken","text":"ok"}\r\n\r\n');
    expect(frames).toHaveLength(1);
    expect(JSON.parse(frames[0].data).text).toBe("ok");
  });

  it("handles a CRLF separator split across two network reads", () => {
    // The exact boundary that per-chunk normalisation would corrupt: the buffer ends
    // mid-separator, so the framer must match on the accumulated buffer, not the chunk.
    const f = new SSEFramer();
    expect(f.push('data: {"type":"token","text":"a"}\r\n\r')).toHaveLength(0);
    const frames = f.push('\ndata: {"type":"token","text":"b"}\r\n\r\n');
    expect(frames).toHaveLength(2);
    expect(JSON.parse(frames[0].data).text).toBe("a");
    expect(JSON.parse(frames[1].data).text).toBe("b");
  });

  it("delivers a large frame split across many reads", () => {
    // The `final` event carries citations + prompt traces and routinely exceeds one
    // network read. It must survive reassembly intact.
    const payload = JSON.stringify({ type: "final", answer: "x".repeat(20_000) });
    const wire = `event: final\r\ndata: ${payload}\r\n\r\n`;
    const f = new SSEFramer();
    const out = [];
    for (let i = 0; i < wire.length; i += 997) out.push(...f.push(wire.slice(i, i + 997)));
    expect(out).toHaveLength(1);
    expect(JSON.parse(out[0].data).answer).toHaveLength(20_000);
  });

  it("ignores comment keep-alives", () => {
    expect(new SSEFramer().push(": ping\r\n\r\n")).toHaveLength(0);
  });

  it("flushes a frame the server never terminated", () => {
    const f = new SSEFramer();
    expect(f.push('data: {"type":"final"}')).toHaveLength(0);
    expect(f.flush()).toHaveLength(1);
  });

  it("keeps frames separate across sequential pushes", () => {
    const f = new SSEFramer();
    const a = f.push('data: {"n":1}\r\n\r\ndata: {"n":2}\r\n\r\n');
    expect(a.map((x) => JSON.parse(x.data).n)).toEqual([1, 2]);
    expect(f.push('data: {"n":3}\r\n\r\n').map((x) => JSON.parse(x.data).n)).toEqual([3]);
  });
});

describe("parseFrame field handling", () => {
  it("strips exactly one leading space after the colon", () => {
    expect(parseFrame("data:  two-spaces")!.data).toBe(" two-spaces");
    expect(parseFrame("data:none")!.data).toBe("none");
  });

  it("joins multi-line data with newlines, per spec", () => {
    expect(parseFrame("data: line1\r\ndata: line2")!.data).toBe("line1\nline2");
  });

  it("returns null for a frame carrying no data field", () => {
    expect(parseFrame("event: ping")).toBeNull();
    expect(parseFrame(": comment")).toBeNull();
  });

  it("does not mangle JSON containing colons or escaped newlines", () => {
    const payload = JSON.stringify({ url: "https://x.test:8000", text: "a\nb" });
    const parsed = JSON.parse(parseFrame(`data: ${payload}`)!.data);
    expect(parsed.url).toBe("https://x.test:8000");
    expect(parsed.text).toBe("a\nb");
  });
});
