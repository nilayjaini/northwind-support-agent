"use client";
/**
 * Operator console.
 *
 * The reason this page exists: session memory worked, but nothing was readable
 * afterwards, so from the outside the agent looked like it had no memory at all. This
 * is the durable record — every conversation across both channels, the trace behind
 * each turn, who registered, and the open tickets.
 *
 * The gate is a single shared bearer token. That is demo-grade and labelled as such
 * on the page itself, because a transcript archive is exactly the thing you should not
 * quietly imply is protected when it is not.
 */
import { useCallback, useEffect, useState } from "react";
import {
  adminApi,
  AdminAuthError,
  clearToken,
  fmtTime,
  loadToken,
  saveToken,
  type AdminStats,
  type AdminTrace,
  type AdminMessage,
  type ConversationRow,
  type CustomerRow,
  type TicketRow,
} from "@/lib/admin";

type Tab = "conversations" | "customers" | "tickets";

export default function AdminPage() {
  const [token, setToken] = useState("");
  const [input, setInput] = useState("");
  const [authed, setAuthed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("conversations");

  const [stats, setStats] = useState<AdminStats | null>(null);
  const [conversations, setConversations] = useState<ConversationRow[]>([]);
  const [customers, setCustomers] = useState<CustomerRow[]>([]);
  const [tickets, setTickets] = useState<TicketRow[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [detail, setDetail] = useState<{
    messages: AdminMessage[];
    traces: AdminTrace[];
  } | null>(null);

  const loadAll = useCallback(async (t: string) => {
    setError(null);
    try {
      const [s, c, cu, ti] = await Promise.all([
        adminApi.stats(t),
        adminApi.conversations(t),
        adminApi.customers(t),
        adminApi.tickets(t),
      ]);
      setStats(s);
      setConversations(c.conversations);
      setCustomers(cu.customers);
      setTickets(ti.tickets);
      setAuthed(true);
      setToken(t);
      saveToken(t);
    } catch (e) {
      setAuthed(false);
      setError(e instanceof AdminAuthError ? e.message : (e as Error).message);
    }
  }, []);

  // Try a token already in sessionStorage, so a refresh doesn't ask again.
  useEffect(() => {
    const existing = loadToken();
    if (existing) void loadAll(existing);
  }, [loadAll]);

  const openConversation = async (id: string) => {
    if (openId === id) {
      setOpenId(null);
      setDetail(null);
      return;
    }
    setOpenId(id);
    setDetail(null);
    try {
      const d = await adminApi.conversation(token, id);
      setDetail({ messages: d.messages, traces: d.traces });
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (!authed) {
    return (
      <main className="grid min-h-dvh place-items-center bg-ink-950 px-4">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void loadAll(input.trim());
          }}
          className="w-full max-w-sm rounded-2xl border border-ink-700 bg-ink-900 p-6"
        >
          <h1 className="text-base font-semibold text-ink-100">Operator console</h1>
          <p className="mt-1.5 text-xs leading-relaxed text-ink-400">
            Conversation records, the customer directory and open tickets.
          </p>
          <input
            autoFocus
            type="password"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="ADMIN_TOKEN"
            className="mt-4 w-full rounded-lg border border-ink-700 bg-ink-800 px-3 py-2 font-mono text-sm text-ink-100 outline-none focus:border-accent/60"
          />
          <button
            type="submit"
            className="mt-3 w-full rounded-lg bg-accent px-3 py-2 text-sm font-medium text-white transition hover:opacity-90"
          >
            Open
          </button>
          {error && (
            <p className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[11px] leading-relaxed text-rose-300">
              {error}
            </p>
          )}
          <p className="mt-4 border-t border-ink-700 pt-3 text-[11px] leading-relaxed text-ink-500">
            A single shared token — enough to keep a demo URL private, and not real
            authentication. A production console needs SSO, per-operator identity and an
            audit of who read which transcript.
          </p>
        </form>
      </main>
    );
  }

  return (
    <main className="min-h-dvh bg-ink-950 text-ink-200">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-ink-700 bg-ink-900 px-5 py-3">
        <div>
          <h1 className="text-sm font-semibold text-ink-100">Operator console</h1>
          <p className="text-[11px] text-ink-400">
            {stats?.backend === "postgres"
              ? "Postgres — durable across restarts"
              : "In-memory — this record is lost when the backend restarts"}
          </p>
        </div>
        <div className="flex items-center gap-4">
          {stats && (
            <dl className="flex gap-4 text-[11px]">
              <Stat label="conversations" value={stats.conversations} />
              <Stat label="messages" value={stats.messages} />
              <Stat label="customers" value={stats.customers} />
              <Stat label="self-registered" value={stats.self_registered} />
              <Stat label="tickets" value={stats.tickets} />
            </dl>
          )}
          <button
            onClick={() => void loadAll(token)}
            className="rounded-lg border border-ink-700 px-2.5 py-1.5 text-xs text-ink-300 transition hover:border-ink-500"
          >
            Refresh
          </button>
          <button
            onClick={() => {
              clearToken();
              setAuthed(false);
              setToken("");
              setInput("");
            }}
            className="rounded-lg border border-ink-700 px-2.5 py-1.5 text-xs text-ink-300 transition hover:border-ink-500"
          >
            Lock
          </button>
        </div>
      </header>

      <nav className="flex gap-1 border-b border-ink-700 bg-ink-900/60 px-5">
        {(["conversations", "customers", "tickets"] as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`-mb-px border-b-2 px-3 py-2.5 text-xs capitalize transition ${
              tab === t
                ? "border-accent text-accent-soft"
                : "border-transparent text-ink-400 hover:text-ink-200"
            }`}
          >
            {t}
          </button>
        ))}
      </nav>

      {error && (
        <p className="mx-5 mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-300">
          {error}
        </p>
      )}

      <div className="px-5 py-5">
        {tab === "conversations" && (
          <div className="flex flex-col gap-2">
            {conversations.length === 0 && <Empty>No conversations recorded yet.</Empty>}
            {conversations.map((c) => (
              <div
                key={c.session_id}
                className="overflow-hidden rounded-xl border border-ink-700 bg-ink-900"
              >
                <button
                  onClick={() => void openConversation(c.session_id)}
                  className="flex w-full flex-wrap items-center gap-x-4 gap-y-1.5 px-4 py-3 text-left transition hover:bg-ink-800/60"
                >
                  <span className="font-mono text-[11px] text-ink-400">
                    {c.session_id.slice(0, 8)}…
                  </span>
                  <span className="text-xs font-medium text-ink-100">
                    {c.customer_email ?? <span className="text-ink-500">unidentified</span>}
                  </span>
                  <span className="flex gap-1">
                    {(c.channels ?? []).map((ch) => (
                      <span
                        key={ch}
                        className={`rounded px-1.5 py-0.5 text-[10px] ${
                          ch === "voice"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-indigo-500/15 text-indigo-300"
                        }`}
                      >
                        {ch}
                      </span>
                    ))}
                  </span>
                  <span className="text-[11px] text-ink-400">{c.message_count} messages</span>
                  <span className="ml-auto text-[11px] text-ink-500">{fmtTime(c.last_at)}</span>
                </button>

                {openId === c.session_id && (
                  <div className="border-t border-ink-700 bg-ink-950/60 px-4 py-4">
                    {!detail && <p className="text-[11px] text-ink-500">loading…</p>}
                    {detail && (
                      <div className="grid gap-5 lg:grid-cols-2">
                        <section>
                          <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-400">
                            Transcript
                          </h3>
                          <div className="flex flex-col gap-2">
                            {detail.messages.map((m, i) => (
                              <div key={i} className="text-xs leading-relaxed">
                                <span
                                  className={`mr-2 font-mono text-[10px] ${
                                    m.role === "user" ? "text-indigo-300" : "text-emerald-300"
                                  }`}
                                >
                                  {m.role}/{m.channel}
                                </span>
                                <span className="break-words text-ink-200">{m.content}</span>
                              </div>
                            ))}
                          </div>
                        </section>
                        <section>
                          <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-ink-400">
                            Turn traces
                          </h3>
                          <div className="flex flex-col gap-2">
                            {detail.traces.length === 0 && (
                              <p className="text-[11px] text-ink-500">No traces.</p>
                            )}
                            {detail.traces.map((t, i) => (
                              <div
                                key={i}
                                className="rounded-lg border border-ink-700 bg-ink-900 px-3 py-2 text-[11px]"
                              >
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="rounded bg-ink-700 px-1.5 py-0.5 text-[10px] text-ink-300">
                                    {t.channel}
                                  </span>
                                  {t.trace.escalated && (
                                    <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">
                                      escalated
                                    </span>
                                  )}
                                  {t.trace.degraded && (
                                    <span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-[10px] text-rose-300">
                                      degraded
                                    </span>
                                  )}
                                  {t.trace.ticket_ref && (
                                    <span className="font-mono text-[10px] text-amber-300">
                                      {t.trace.ticket_ref}
                                    </span>
                                  )}
                                  <span className="ml-auto font-mono text-[10px] text-ink-500">
                                    {t.trace.latency_ms ?? 0}ms ·{" "}
                                    {(t.trace.usage?.prompt_tokens ?? 0) +
                                      (t.trace.usage?.completion_tokens ?? 0)}{" "}
                                    tok · ${(t.trace.usage?.cost_usd ?? 0).toFixed(5)}
                                  </span>
                                </div>
                                {(t.trace.tool_events?.length ?? 0) > 0 && (
                                  <p className="mt-1.5 font-mono text-[10px] text-ink-400">
                                    {t.trace
                                      .tool_events!.map(
                                        (e) => `${e.name}${e.status === "ok" ? "" : " ✕"}`,
                                      )
                                      .join(" → ")}
                                  </p>
                                )}
                                {t.trace.grounded !== undefined && (
                                  <p className="mt-1 text-[10px] text-ink-500">
                                    grounded={String(t.trace.grounded)} · score=
                                    {(t.trace.max_score ?? 0).toFixed(2)}
                                  </p>
                                )}
                              </div>
                            ))}
                          </div>
                        </section>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {tab === "customers" && (
          <div className="overflow-x-auto rounded-xl border border-ink-700">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead className="bg-ink-900 text-[11px] uppercase tracking-wide text-ink-400">
                <tr>
                  {["Email", "Name", "Token", "Tier", "Contract", "Charges", "Source"].map((h) => (
                    <th key={h} className="px-3 py-2.5 font-medium">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-ink-700 bg-ink-900/40">
                {customers.map((c) => (
                  <tr key={c.email}>
                    <td className="px-3 py-2.5 font-mono text-[11px] text-ink-200">{c.email}</td>
                    <td className="px-3 py-2.5 text-ink-200">{c.name}</td>
                    <td className="px-3 py-2.5 font-mono text-ink-300">{c.verification_token}</td>
                    <td className="px-3 py-2.5 text-ink-300">{c.tier}</td>
                    <td className="px-3 py-2.5">
                      <span
                        className={
                          c.contract_status === "active" ? "text-emerald-300" : "text-amber-300"
                        }
                      >
                        {c.contract_status}
                      </span>
                    </td>
                    <td className="px-3 py-2.5 font-mono text-[10px] text-ink-400">
                      {c.charges.length === 0
                        ? "—"
                        : c.charges
                            .map((ch) => `$${ch.amount_usd}${ch.refunded ? " (refunded)" : ""}`)
                            .join(", ")}
                    </td>
                    <td className="px-3 py-2.5">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] ${
                          c.source === "self_registered"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-ink-700 text-ink-300"
                        }`}
                      >
                        {c.source === "self_registered" ? "called in" : "demo seed"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="border-t border-ink-700 bg-ink-900 px-3 py-2 text-[10px] leading-relaxed text-ink-500">
              Tokens are shown in full because these are simulated accounts. A real
              directory would store a hash and show only the last two digits.
            </p>
          </div>
        )}

        {tab === "tickets" && (
          <div className="flex flex-col gap-2">
            {tickets.length === 0 && <Empty>No tickets yet.</Empty>}
            {tickets.map((t) => (
              <div
                key={t.ref}
                className="flex flex-wrap items-center gap-x-4 gap-y-1.5 rounded-xl border border-ink-700 bg-ink-900 px-4 py-3"
              >
                <span className="font-mono text-xs text-amber-300">{t.ref}</span>
                <span className="rounded bg-ink-700 px-1.5 py-0.5 text-[10px] text-ink-300">
                  {t.kind}
                </span>
                <span className="text-xs text-ink-200">{t.subject}</span>
                <span className="text-[11px] text-ink-400">
                  {t.customer_email ?? "unidentified"}
                </span>
                <span className="ml-auto text-[11px] text-ink-500">{fmtTime(t.created_at)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </main>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <dt className="text-[10px] uppercase tracking-wide text-ink-500">{label}</dt>
      <dd className="font-mono text-sm text-ink-100">{value}</dd>
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <p className="rounded-xl border border-dashed border-ink-700 px-4 py-8 text-center text-xs text-ink-500">
      {children}
    </p>
  );
}
