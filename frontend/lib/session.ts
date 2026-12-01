/**
 * Durable session identity.
 *
 * This used to be `useState(() => crypto.randomUUID())`, which minted a brand-new id
 * on every page load. The backend's session memory worked perfectly and was completely
 * invisible: refresh the tab and you were a different person with no history. The id
 * is the thing that has to persist for memory to mean anything.
 *
 * Stored in localStorage (not sessionStorage) deliberately — a support conversation
 * should survive closing the tab, the same way a ticket does.
 */
const KEY = "northwind.session_id";

function mint(): string {
  return typeof crypto !== "undefined" && crypto.randomUUID
    ? crypto.randomUUID()
    : `s-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * Read the stored id, creating one on first visit.
 *
 * Returns null when there is no window — this runs during Next's server render, and
 * reading localStorage there would throw. Callers resolve the id in an effect instead,
 * which also avoids a hydration mismatch between server and client markup.
 */
export function loadSessionId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const existing = window.localStorage.getItem(KEY);
    if (existing) return existing;
    const fresh = mint();
    window.localStorage.setItem(KEY, fresh);
    return fresh;
  } catch {
    // Private browsing / storage disabled. Fall back to a per-tab id: memory stops
    // surviving a refresh, which is a degraded experience rather than a broken one.
    return mint();
  }
}

/** Start a genuinely new conversation. The previous transcript stays on the server. */
export function newSessionId(): string {
  const fresh = mint();
  try {
    window.localStorage.setItem(KEY, fresh);
  } catch {
    /* ignore — see loadSessionId */
  }
  return fresh;
}
