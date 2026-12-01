import { describe, it, expect, beforeEach, vi, afterEach } from "vitest";
import { loadSessionId, newSessionId } from "./session";

const KEY = "northwind.session_id";

function fakeStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => void map.set(k, v),
    removeItem: (k: string) => void map.delete(k),
    _map: map,
  };
}

describe("session id", () => {
  let storage: ReturnType<typeof fakeStorage>;

  beforeEach(() => {
    storage = fakeStorage();
    vi.stubGlobal("window", { localStorage: storage });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("mints and stores an id on first visit", () => {
    const id = loadSessionId();
    expect(id).toBeTruthy();
    expect(storage.getItem(KEY)).toBe(id);
  });

  it("returns the SAME id on a reload — the whole point of the file", () => {
    const first = loadSessionId();
    const second = loadSessionId();
    expect(second).toBe(first);
  });

  it("newSessionId replaces the stored id", () => {
    const first = loadSessionId();
    const fresh = newSessionId();
    expect(fresh).not.toBe(first);
    expect(loadSessionId()).toBe(fresh);
  });

  it("returns null during a server render instead of throwing", () => {
    vi.stubGlobal("window", undefined);
    expect(loadSessionId()).toBeNull();
  });

  it("falls back to a per-tab id when storage is blocked", () => {
    // Private browsing: setItem throws. Memory stops surviving a refresh, but the
    // app must still work rather than crash on load.
    vi.stubGlobal("window", {
      localStorage: {
        getItem: () => {
          throw new Error("SecurityError");
        },
        setItem: () => {
          throw new Error("SecurityError");
        },
      },
    });
    const id = loadSessionId();
    expect(id).toBeTruthy();
    expect(() => newSessionId()).not.toThrow();
  });

  it("ids are unique", () => {
    const ids = new Set(Array.from({ length: 200 }, () => newSessionId()));
    expect(ids.size).toBe(200);
  });
});
