"""Durable state: the customer directory, conversation transcripts, per-turn traces
and support tickets.

Why this exists
---------------
Everything used to live in process dictionaries. Two consequences, both of which a
reviewer notices immediately:

  1. A container restart erased every conversation, and Render restarts containers.
  2. There was no place a human could go and *look* at what the agent had done, so
     "session memory" was invisible even though it worked.

And the customer directory was a hardcoded fixture of four accounts, so a caller who
was not one of those four hit a dead end — which is exactly what makes a demo feel
scripted.

Two interchangeable backends behind one interface, matching the vector store's shape:

  * ``PgPersistence``     — Postgres (same DSN as pgvector; Supabase-compatible).
  * ``MemoryPersistence`` — zero-setup local path, so the demo still runs with no DB.

The fixture accounts are *seed data* loaded through the same write path a new
registration uses, so there is exactly one source of truth for "who is a customer".
"""
from __future__ import annotations

import asyncio
import json
import random
import string
import time
from typing import Any

from app.config import get_settings

settings = get_settings()

# --- Reference numbers -----------------------------------------------------------
# Unambiguous alphabet: no O/0, I/1, S/5. These get read aloud over a voice call and
# then typed back, so a character the caller can mishear is a real defect.
_REF_ALPHABET = "ACDEFGHJKLMNPQRTUVWXYZ2346789"


def _ref(prefix: str, n: int = 6) -> str:
    return f"{prefix}-" + "".join(random.choice(_REF_ALPHABET) for _ in range(n))


def new_ticket_ref() -> str:
    return _ref("TKT")


def new_verification_token() -> str:
    """A 4-digit token, matching the shape of the 'last 4 digits' challenge the
    existing fixture accounts use, so verify_identity needs no special case."""
    return "".join(random.choice(string.digits) for _ in range(4))


_DDL = """
CREATE TABLE IF NOT EXISTS customers (
    email            text PRIMARY KEY,
    name             text NOT NULL,
    verification_token text NOT NULL,
    tier             text NOT NULL DEFAULT 'free',
    contract_status  text NOT NULL DEFAULT 'active',
    account_manager  text,
    mrr_usd          numeric NOT NULL DEFAULT 0,
    charges          jsonb NOT NULL DEFAULT '[]'::jsonb,
    source           text NOT NULL DEFAULT 'self_registered',
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS conversations (
    session_id     text PRIMARY KEY,
    customer_email text,
    started_at     timestamptz NOT NULL DEFAULT now(),
    last_at        timestamptz NOT NULL DEFAULT now(),
    channels       text[] NOT NULL DEFAULT '{}',
    message_count  integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         bigserial PRIMARY KEY,
    session_id text NOT NULL,
    role       text NOT NULL,
    content    text NOT NULL,
    channel    text NOT NULL DEFAULT 'chat',
    ts         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_session_idx ON messages (session_id, id);

CREATE TABLE IF NOT EXISTS turn_traces (
    id         bigserial PRIMARY KEY,
    session_id text NOT NULL,
    channel    text NOT NULL DEFAULT 'chat',
    trace      jsonb NOT NULL,
    ts         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS turn_traces_session_idx ON turn_traces (session_id, id);

CREATE TABLE IF NOT EXISTS tickets (
    ref            text PRIMARY KEY,
    session_id     text,
    customer_email text,
    subject        text NOT NULL,
    kind           text NOT NULL DEFAULT 'general',
    status         text NOT NULL DEFAULT 'open',
    created_at     timestamptz NOT NULL DEFAULT now()
);
"""


def _customer_out(row: dict[str, Any]) -> dict[str, Any]:
    """Normalise a stored customer into the shape the tools expect. Numeric comes back
    from asyncpg as Decimal and jsonb may come back as a string, so both are coerced
    here rather than at six call sites."""
    charges = row.get("charges") or []
    if isinstance(charges, str):
        charges = json.loads(charges)
    return {
        "email": row["email"],
        "name": row["name"],
        "verification_token": str(row["verification_token"]),
        "tier": row["tier"],
        "contract_status": row["contract_status"],
        "account_manager": row.get("account_manager"),
        "mrr_usd": float(row.get("mrr_usd") or 0),
        "charges": [dict(c) for c in charges],
        "source": row.get("source", "self_registered"),
        "created_at": row.get("created_at"),
    }


class MemoryPersistence:
    """Process-local backend. Same interface, no durability — used when DATABASE_URL
    is unset so the project stays clonable-and-runnable with zero setup.

    No lock: every method below is pure dict work with no `await` inside its critical
    section, so under a single-threaded event loop there is nothing to serialise. An
    asyncio.Lock would also bind to the first event loop that touched it, which makes
    the backend unusable from a fixture running on a different loop."""

    kind = "memory"

    def __init__(self) -> None:
        self._customers: dict[str, dict] = {}
        self._conversations: dict[str, dict] = {}
        self._messages: dict[str, list[dict]] = {}
        self._traces: dict[str, list[dict]] = {}
        self._tickets: dict[str, dict] = {}

    async def init(self) -> None:
        return None

    # --- customers ---
    async def get_customer(self, email: str) -> dict | None:
        row = self._customers.get(email.lower().strip())
        return _customer_out(row) if row else None

    async def upsert_customer(self, **fields) -> dict:
        email = fields["email"].lower().strip()
        existing = self._customers.get(email, {})
        row = {**existing, **fields, "email": email}
        row.setdefault("created_at", time.time())
        self._customers[email] = row
        return _customer_out(row)

    async def list_customers(self, limit: int = 200) -> list[dict]:
        rows = sorted(self._customers.values(),
                      key=lambda r: r.get("created_at") or 0, reverse=True)
        return [_customer_out(r) for r in rows[:limit]]

    # --- conversations & messages ---
    async def record_message(self, session_id: str, role: str, content: str,
                             channel: str = "chat") -> None:
        self._messages.setdefault(session_id, []).append(
            {"role": role, "content": content, "channel": channel, "ts": time.time()})
        self._touch(session_id, channel)

    async def replace_voice_messages(self, session_id: str, turns: list[dict]) -> None:
        """Mirror of SessionMemory.sync_voice: drop the trailing run of voice messages
        and re-append, so repeat syncs of a live call do not duplicate rows."""
        msgs = self._messages.setdefault(session_id, [])
        end = len(msgs)
        while end > 0 and msgs[end - 1].get("channel") == "voice":
            end -= 1
        del msgs[end:]
        now = time.time()
        for t in turns:
            msgs.append({"role": t["role"], "content": t["content"],
                         "channel": "voice", "ts": now})
        self._touch(session_id, "voice")

    def _touch(self, session_id: str, channel: str, email: str | None = None) -> None:
        conv = self._conversations.setdefault(
            session_id, {"session_id": session_id, "customer_email": None,
                         "started_at": time.time(), "channels": []})
        conv["last_at"] = time.time()
        conv["message_count"] = len(self._messages.get(session_id, []))
        if channel and channel not in conv["channels"]:
            conv["channels"].append(channel)
        if email:
            conv["customer_email"] = email

    async def attach_customer(self, session_id: str, email: str) -> None:
        self._touch(session_id, "", email.lower().strip())

    async def messages(self, session_id: str) -> list[dict]:
        return [dict(m) for m in self._messages.get(session_id, [])]

    async def list_conversations(self, limit: int = 100) -> list[dict]:
        rows = sorted(self._conversations.values(),
                      key=lambda r: r.get("last_at") or 0, reverse=True)
        return [dict(r) for r in rows[:limit]]

    # --- traces ---
    async def record_trace(self, session_id: str, trace: dict,
                           channel: str = "chat") -> None:
        self._traces.setdefault(session_id, []).append(
            {"channel": channel, "trace": trace, "ts": time.time()})

    async def traces(self, session_id: str, limit: int = 50) -> list[dict]:
        return [dict(t) for t in self._traces.get(session_id, [])[-limit:]]

    # --- tickets ---
    async def create_ticket(self, ref: str, session_id: str | None, email: str | None,
                            subject: str, kind: str = "general") -> dict:
        row = {"ref": ref, "session_id": session_id, "customer_email": email,
               "subject": subject, "kind": kind, "status": "open",
               "created_at": time.time()}
        self._tickets[ref] = row
        return dict(row)

    async def list_tickets(self, limit: int = 100) -> list[dict]:
        rows = sorted(self._tickets.values(),
                      key=lambda r: r.get("created_at") or 0, reverse=True)
        return [dict(r) for r in rows[:limit]]

    async def stats(self) -> dict:
        return {
            "customers": len(self._customers),
            "self_registered": sum(1 for c in self._customers.values()
                                   if c.get("source") == "self_registered"),
            "conversations": len(self._conversations),
            "messages": sum(len(m) for m in self._messages.values()),
            "tickets": len(self._tickets),
            "backend": self.kind,
        }


class PgPersistence:
    """Postgres backend. Shares the DSN with pgvector but owns its own small pool —
    the vector store's pool is sized for embedding bursts, and keeping them separate
    means a slow retrieval query cannot starve a transcript write."""

    kind = "postgres"

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool = None
        self._init_lock = asyncio.Lock()

    async def _ensure(self):
        import asyncpg
        if self._pool is None:
            async with self._init_lock:
                if self._pool is None:          # re-check: two requests can race here
                    pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=4)
                    async with pool.acquire() as con:
                        await con.execute(_DDL)
                    self._pool = pool
        return self._pool

    async def init(self) -> None:
        await self._ensure()

    # --- customers ---
    async def get_customer(self, email: str) -> dict | None:
        pool = await self._ensure()
        async with pool.acquire() as con:
            row = await con.fetchrow("SELECT * FROM customers WHERE email = $1;",
                                     email.lower().strip())
        return _customer_out(dict(row)) if row else None

    async def upsert_customer(self, **f) -> dict:
        pool = await self._ensure()
        async with pool.acquire() as con:
            row = await con.fetchrow(
                """INSERT INTO customers (email, name, verification_token, tier,
                                          contract_status, account_manager, mrr_usd,
                                          charges, source)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
                   ON CONFLICT (email) DO UPDATE SET
                       name = EXCLUDED.name,
                       verification_token = EXCLUDED.verification_token,
                       tier = EXCLUDED.tier,
                       contract_status = EXCLUDED.contract_status,
                       account_manager = EXCLUDED.account_manager,
                       mrr_usd = EXCLUDED.mrr_usd,
                       charges = EXCLUDED.charges,
                       source = EXCLUDED.source
                   RETURNING *;""",
                f["email"].lower().strip(), f["name"], str(f["verification_token"]),
                f.get("tier", "free"), f.get("contract_status", "active"),
                f.get("account_manager"), float(f.get("mrr_usd") or 0),
                json.dumps(f.get("charges") or []), f.get("source", "self_registered"))
        return _customer_out(dict(row))

    async def list_customers(self, limit: int = 200) -> list[dict]:
        pool = await self._ensure()
        async with pool.acquire() as con:
            rows = await con.fetch(
                "SELECT * FROM customers ORDER BY created_at DESC LIMIT $1;", limit)
        return [_customer_out(dict(r)) for r in rows]

    # --- conversations & messages ---
    async def record_message(self, session_id: str, role: str, content: str,
                             channel: str = "chat") -> None:
        pool = await self._ensure()
        async with pool.acquire() as con:
            async with con.transaction():
                await con.execute(
                    """INSERT INTO messages (session_id, role, content, channel)
                       VALUES ($1,$2,$3,$4);""", session_id, role, content, channel)
                await self._touch(con, session_id, channel)

    async def replace_voice_messages(self, session_id: str, turns: list[dict]) -> None:
        pool = await self._ensure()
        async with pool.acquire() as con:
            async with con.transaction():
                # Delete only the trailing run of voice rows, so a voice call followed
                # by typed messages is left intact (same rule as SessionMemory).
                await con.execute(
                    """DELETE FROM messages WHERE id IN (
                           SELECT id FROM (
                               SELECT id, channel,
                                      row_number() OVER (ORDER BY id DESC) AS rn,
                                      sum(CASE WHEN channel <> 'voice' THEN 1 ELSE 0 END)
                                          OVER (ORDER BY id DESC) AS non_voice_seen
                               FROM messages WHERE session_id = $1
                           ) t WHERE non_voice_seen = 0);""", session_id)
                for t in turns:
                    await con.execute(
                        """INSERT INTO messages (session_id, role, content, channel)
                           VALUES ($1,$2,$3,'voice');""",
                        session_id, t["role"], t["content"])
                await self._touch(con, session_id, "voice")

    @staticmethod
    async def _touch(con, session_id: str, channel: str, email: str | None = None) -> None:
        await con.execute(
            """INSERT INTO conversations (session_id, channels, customer_email)
               VALUES ($1, CASE WHEN $2 = '' THEN '{}'::text[] ELSE ARRAY[$2] END, $3)
               ON CONFLICT (session_id) DO UPDATE SET
                   last_at = now(),
                   customer_email = COALESCE($3, conversations.customer_email),
                   channels = CASE
                       WHEN $2 = '' OR conversations.channels @> ARRAY[$2]
                       THEN conversations.channels
                       ELSE conversations.channels || ARRAY[$2] END;""",
            session_id, channel, email)
        await con.execute(
            """UPDATE conversations SET message_count =
                   (SELECT count(*) FROM messages WHERE session_id = $1)
               WHERE session_id = $1;""", session_id)

    async def attach_customer(self, session_id: str, email: str) -> None:
        pool = await self._ensure()
        async with pool.acquire() as con:
            async with con.transaction():
                await self._touch(con, session_id, "", email.lower().strip())

    async def messages(self, session_id: str) -> list[dict]:
        pool = await self._ensure()
        async with pool.acquire() as con:
            rows = await con.fetch(
                """SELECT role, content, channel, ts FROM messages
                   WHERE session_id = $1 ORDER BY id;""", session_id)
        return [dict(r) for r in rows]

    async def list_conversations(self, limit: int = 100) -> list[dict]:
        pool = await self._ensure()
        async with pool.acquire() as con:
            rows = await con.fetch(
                """SELECT session_id, customer_email, started_at, last_at, channels,
                          message_count
                   FROM conversations ORDER BY last_at DESC LIMIT $1;""", limit)
        return [dict(r) for r in rows]

    # --- traces ---
    async def record_trace(self, session_id: str, trace: dict,
                           channel: str = "chat") -> None:
        pool = await self._ensure()
        async with pool.acquire() as con:
            await con.execute(
                """INSERT INTO turn_traces (session_id, channel, trace)
                   VALUES ($1,$2,$3::jsonb);""",
                session_id, channel, json.dumps(trace, default=str))

    async def traces(self, session_id: str, limit: int = 50) -> list[dict]:
        pool = await self._ensure()
        async with pool.acquire() as con:
            rows = await con.fetch(
                """SELECT channel, trace, ts FROM turn_traces
                   WHERE session_id = $1 ORDER BY id DESC LIMIT $2;""", session_id, limit)
        out = [{"channel": r["channel"], "trace": json.loads(r["trace"]), "ts": r["ts"]}
               for r in rows]
        return list(reversed(out))

    # --- tickets ---
    async def create_ticket(self, ref: str, session_id: str | None, email: str | None,
                            subject: str, kind: str = "general") -> dict:
        pool = await self._ensure()
        async with pool.acquire() as con:
            row = await con.fetchrow(
                """INSERT INTO tickets (ref, session_id, customer_email, subject, kind)
                   VALUES ($1,$2,$3,$4,$5) RETURNING *;""",
                ref, session_id, email, subject, kind)
        return dict(row)

    async def list_tickets(self, limit: int = 100) -> list[dict]:
        pool = await self._ensure()
        async with pool.acquire() as con:
            rows = await con.fetch(
                "SELECT * FROM tickets ORDER BY created_at DESC LIMIT $1;", limit)
        return [dict(r) for r in rows]

    async def stats(self) -> dict:
        pool = await self._ensure()
        async with pool.acquire() as con:
            row = await con.fetchrow(
                """SELECT (SELECT count(*) FROM customers) AS customers,
                          (SELECT count(*) FROM customers
                            WHERE source = 'self_registered') AS self_registered,
                          (SELECT count(*) FROM conversations) AS conversations,
                          (SELECT count(*) FROM messages) AS messages,
                          (SELECT count(*) FROM tickets) AS tickets;""")
        return {**{k: int(v) for k, v in dict(row).items()}, "backend": self.kind}


def build_persistence():
    dsn = (settings.database_url or "").strip()
    return PgPersistence(dsn) if dsn else MemoryPersistence()


# Process-wide singleton, so the connection pool and the in-memory fallback are shared.
# A module global with an explicit setter rather than @lru_cache: callers do
# `from app.persistence import get_persistence`, which binds the function object, so a
# test that patched the module attribute would not be seen by them. Reading the global
# inside the function means every caller observes a swap. Tests rely on this to get a
# clean directory per test without touching a developer's real DATABASE_URL.
_INSTANCE = None


def get_persistence():
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = build_persistence()
    return _INSTANCE


def set_persistence(instance) -> None:
    """Swap the backend. Intended for tests and for `app.ingest`."""
    global _INSTANCE
    _INSTANCE = instance
