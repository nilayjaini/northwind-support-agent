import { API_BASE } from "./api";

/**
 * Admin console client.
 *
 * The token is held in sessionStorage, not localStorage: it is an operator credential,
 * so it should not outlive the browser tab. Every 404 from these routes is ambiguous
 * by design — the backend returns 404 both for "wrong token" and for "console not
 * configured", so a caller can't confirm the console exists. The UI therefore says
 * exactly that rather than guessing which it was.
 */
const TOKEN_KEY = "northwind.admin_token";

export function loadToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.sessionStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveToken(token: string): void {
  try {
    window.sessionStorage.setItem(TOKEN_KEY, token);
  } catch {
    /* storage disabled — the token stays in React state for this page view only */
  }
}

export function clearToken(): void {
  try {
    window.sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* ignore */
  }
}

export class AdminAuthError extends Error {}

async function get<T>(path: string, token: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (res.status === 404) {
    throw new AdminAuthError(
      "Rejected. Either the token is wrong, or ADMIN_TOKEN is not set on the backend — " +
        "the server deliberately gives the same answer for both.",
    );
  }
  if (!res.ok) throw new Error(`${path} failed: ${res.status}`);
  return res.json() as Promise<T>;
}

export type AdminStats = {
  customers: number;
  self_registered: number;
  conversations: number;
  messages: number;
  tickets: number;
  backend: string;
};

export type ConversationRow = {
  session_id: string;
  customer_email: string | null;
  started_at: string | number;
  last_at: string | number;
  channels: string[];
  message_count: number;
};

export type AdminMessage = {
  role: string;
  content: string;
  channel: string;
  ts: string | number;
};

export type AdminTrace = {
  channel: string;
  ts: string | number;
  trace: {
    message?: string;
    answer?: string;
    grounded?: boolean;
    max_score?: number;
    escalated?: boolean;
    degraded?: boolean;
    ticket_ref?: string | null;
    latency_ms?: number;
    tool_events?: { name: string; status: string }[];
    usage?: { prompt_tokens?: number; completion_tokens?: number; cost_usd?: number };
  };
};

export type CustomerRow = {
  email: string;
  name: string;
  verification_token: string;
  tier: string;
  contract_status: string;
  mrr_usd: number;
  charges: { id: string; amount_usd: number; refunded?: boolean }[];
  source: string;
};

export type TicketRow = {
  ref: string;
  session_id: string | null;
  customer_email: string | null;
  subject: string;
  kind: string;
  status: string;
  created_at: string | number;
};

export const adminApi = {
  stats: (t: string) => get<AdminStats>("/admin/stats", t),
  conversations: (t: string) =>
    get<{ conversations: ConversationRow[] }>("/admin/conversations", t),
  conversation: (t: string, id: string) =>
    get<{ session_id: string; messages: AdminMessage[]; traces: AdminTrace[]; active_window: AdminMessage[] }>(
      `/admin/conversations/${encodeURIComponent(id)}`,
      t,
    ),
  customers: (t: string) => get<{ customers: CustomerRow[] }>("/admin/customers", t),
  tickets: (t: string) => get<{ tickets: TicketRow[] }>("/admin/tickets", t),
};

/** Timestamps arrive as ISO strings from Postgres and epoch floats from the in-memory
 *  backend, so both shapes are handled rather than assuming one. */
export function fmtTime(ts: string | number | null | undefined): string {
  if (ts === null || ts === undefined) return "—";
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString();
}
