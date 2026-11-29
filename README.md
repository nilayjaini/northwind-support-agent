# Northwind Support Agent

A full-stack customer-support AI agent with **streaming chat** and **realtime voice**, a
grounded **RAG engine** with confidence-based escalation, **multi-step tool orchestration**
over a LangGraph state machine, and first-class **resilience + observability**.

Built for the Loopp AI Engineer technical assessment.

---

## What it does

A customer can ask a support question by **typing or talking**. The agent retrieves the
relevant support policy, decides whether it can answer confidently, and — for account
actions — runs a verified, multi-step workflow (identity → tier → contract → action)
before doing anything. Every step, token, latency and cost is streamed to the UI and
surfaced in a collapsible observability drawer. When it isn't confident, it escalates
instead of guessing.

## Architecture

```
┌──────────────────────────────┐        ┌───────────────────────────────────────────┐
│  Next.js + TS + Tailwind      │        │  FastAPI                                   │
│                               │  SSE   │                                            │
│  • Chat (SSE stream)          │◄──────►│  /chat/stream   ── LangGraph ──┐           │
│  • Voice toggle + waveform    │        │                                │           │
│  • Live transcript            │  WebRTC│  retrieve ─► route ─┬► escalate │           │
│  • Step-status chips          │◄──────►│                     └► agent ⇄ tools ─► END│
│  • Observability drawer       │ (voice)│                                │           │
│    (traces·latency·tokens·$)  │        │  /realtime/session (ephemeral) │           │
└──────────────────────────────┘        │                                ▼           │
                                         │  RAG: pgvector ◄── embeddings  Mock tools  │
                                         │  Session memory (Postgres)     (fault-inj) │
                                         └───────────────────────────────────────────┘
```

Voice and chat share **one** tool registry, **one** RAG engine and **one** session
memory, so a conversation started by typing continues seamlessly by voice and back.

### The four pillars (assessment requirements → where they live)

| Requirement | Implementation |
|---|---|
| Dual-interface UI + observability | `frontend/` — SSE chat, Realtime voice w/ waveform + transcript + interruption, collapsible trace/latency/token/cost drawer |
| RAG & grounding | `app/rag/store.py` — pgvector (prod) / in-memory (demo), heading-aware chunking, cosine **confidence gate** that escalates below threshold |
| Multi-step tool orchestration | `app/agent/graph.py` + `tools.py` — LangGraph loop chaining ≥3 mock tools (identity, tier, contract) + tier-docs + a simulated action, streaming tool progress |
| Resilience & state | retries w/ backoff + cross-provider fallback (`app/llm.py`), tool timeouts + fault injection (`tools.py`), session memory shared across chat & voice |

## Testing

```bash
cd backend  && pytest -q      # 41 tests (36 offline + 5 pgvector integration)
cd frontend && npm test       # 27 tests — SSE framing + turn reduction
```

The 36 core backend tests and all 27 frontend tests run with no network and no API
key: the LLM, the vector store and the SSE transport are stubbed, so every
orchestration path, guardrail and failure mode is deterministic. The 5 pgvector tests
skip unless a database is reachable (`docker compose up -d`).

**Three bugs shipped here before these suites existed, and all three are now pinned:**

1. **`AgentState` did not declare `pending_tool_calls`.** LangGraph filters node output
   against the state schema and silently drops unknown keys, so the tools node received
   an empty list, ran nothing, and the next turn sent an assistant tool-call message
   with no tool replies — a provider 400 that killed the stream. *Lesson: in LangGraph,
   an undeclared control key fails silently and surfaces far from its cause.*

2. **The SSE client split frames on `"\n\n"`.** `sse_starlette` terminates frames with
   CRLF, so the real separator is `\r\n\r\n`, which contains no two consecutive `\n`.
   The client matched nothing, buffered the whole response and yielded **zero** events —
   a perfect backend behind a completely dead UI. `curl | grep` never caught it because
   it never ran the client parser. *Lesson: verifying a server over curl does not verify
   the client; the transport needs its own tests.*

3. **An IVFFlat index with 100 lists over a 22-row corpus.** `ivfflat.probes`
   defaults to 1, so a top-4 query scanned one near-empty cell, returned **2** rows,
   and ranked the *wrong* chunk first. No error — just quietly worse retrieval, which
   for a grounded support agent means quoting the wrong policy to a customer. The
   in-memory demo path was unaffected, so the bug lived only on the production
   backend. *Lesson: an approximate index below ~1k rows costs recall and buys
   nothing; and a demo backend that is never diffed against the production one hides
   exactly this class of bug.*

Consequently the stream→UI reduction lives in `lib/turn.ts` as a pure, tested unit
rather than inline in a React hook, frame parsing lives in `lib/sse.ts`, and the two
vector backends are asserted to rank identically.

## Reliability model

The agent turn is the only place an LLM call happens, and it is a **single streaming
call** per turn: the model either streams the final answer or emits tool-call deltas —
never both billed separately. An earlier design ran a non-streaming "decide" call and
then a second streaming "respond" call, which doubled tokens and latency on every
simple question.

**The resilience ladder** (`app/llm.py::stream_turn`), in order:

| Failure | Behaviour |
|---|---|
| 429 / 5xx / timeout / connection reset | retry on the primary provider with exponential backoff (0.5s → 1s → 2s) |
| 4xx we caused (400/401) | fail fast — retrying a malformed request only burns latency |
| primary exhausted, secondary key set | fail over to Anthropic for **text synthesis**, flagged `degraded` |
| primary exhausted, no secondary | safe honest answer + escalate; the stream still completes |
| tool raises `ToolUnavailable` | result returned to the model as a tool message so it adapts; turn marked `degraded` |
| tool raises `ToolError` (business rule) | surfaced to the model, which explains it to the customer |
| vector store unreachable | retrieval degrades to ungrounded → escalation, never a 500 |
| model loops on tools | hard cap (`MAX_TOOL_STEPS`) re-runs the turn with tools disabled, forcing a conclusion |

**Trade-off — the failover does not re-run tool calling.** Anthropic gets the tool
results already gathered, flattened into its prompt as context, and writes the answer.
Keeping tool *execution* on one provider means the schemas are exercised on one code
path instead of two half-tested ones; the customer still gets a grounded answer rather
than an error page.

**Invariant: the client always receives a `final` event.** `stream_run` is the request's
error boundary. Whatever the graph throws, the UI gets a terminal event and can never
hang on a half-open stream. `tests/test_graph.py` pins this — it is the regression that
`AgentState` missing a `pending_tool_calls` declaration originally caused, where
LangGraph silently dropped the key, no tools ran, and the next turn 400'd.

**Prompt traces.** Every LLM call emits a `prompt` event carrying the exact messages
sent (role, truncated preview, char count) and the tools offered. The drawer renders
them per turn, so you can see what the model actually saw — not a reconstruction.

## Key design decisions & trade-offs

- **LangGraph over a raw loop.** The escalation edge, the tool-step cap, and the
  agent⇄tools cycle are explicit graph edges — easy to reason about, inspect, and extend.
- **Confidence gate on retrieval.** The top cosine score must clear
  `CONFIDENCE_THRESHOLD`; below it the agent escalates rather than answering unsupported.
  Trade-off: a too-high threshold over-escalates — tuned against an eval set.
- **Heading-aware chunking.** Support policies are heading-structured, so chunks are split
  on headings then packed to ~800 chars with 120-char overlap. This keeps one rule per
  chunk, which is what makes the confidence signal trustworthy.
- **OpenAI Realtime for voice.** Native STT→reason→TTS with built-in interruption and
  the *same* function-calling tools as chat — rather than stitching STT+LLM+TTS by hand.
  Trade-off: OpenAI-coupled for voice; chat/RAG stay provider-agnostic with Anthropic fallback.
- **Provider abstraction.** No SDK is imported outside `app/llm.py`; swapping model or
  provider is a config change, and every call returns usage + cost for the drawer.
- **Two vector backends, one interface.** In-memory for a zero-setup reviewer run;
  pgvector/Supabase for production — selected by `DATABASE_URL` (empty = in-memory).
  `tests/test_pgvector.py` asserts the two backends rank **identically**, so the
  zero-setup demo is evidence about the production path rather than a separate toy.
- **No ANN index until the corpus earns one.** IVFFlat is created only above
  `IVFFLAT_MIN_ROWS` (1,000), sized `lists ≈ rows/1000` with `probes ≈ √lists`.
  Below that, Postgres scans exactly: 100% recall and faster at this size. This is a
  bug I shipped and caught — see Testing.

## Run locally

```bash
# 1. Backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example .env             # add your OPENAI_API_KEY (lives in backend/.env)
uvicorn app.main:app --reload --port 8000   # in-memory KB warms on startup

# 2. Frontend
cd ../frontend
npm install
echo "NEXT_PUBLIC_API_BASE=http://localhost:8000" > .env.local
npm run dev                         # http://localhost:3000
```

With `DATABASE_URL` left at its default the agent uses the in-memory vector store, so a
reviewer can run everything with just an `OPENAI_API_KEY`. Point `DATABASE_URL` at a
Supabase/Postgres instance to use pgvector.

## Demo scenarios (reproducible)

| Try | Shows |
|---|---|
| "How do refunds work on annual plans?" | grounded RAG answer + citation |
| "Refund my last charge — ava@acme.com, token 4821" | full tool chain: verify → tier → contract → `issue_refund` |
| "Refund $900 for ava@acme.com" | guardrail: `pending_secondary_approval` |
| "What's your stock price?" | out-of-scope → escalation |
| Set `FAULT_INJECTION_RATE=0.4` | graceful tool-failure / degraded-path handling |

## Project layout

```
backend/
  app/
    config.py            settings (env-driven)
    llm.py               provider abstraction: streaming turn, retry ladder,
                         cross-provider failover, cost accounting
    rag/store.py         chunking + pgvector / in-memory retrieval
    agent/
      state.py           typed graph state
      tools.py           5 mock tools + specs (shared with voice)
      graph.py           LangGraph state machine + event streaming + error boundary
    routes/              chat (SSE), realtime (voice token), observability
    main.py              FastAPI app
  kb/                    seed support policies (the RAG corpus)
  tests/                 41 tests: chunking, tool guardrails, graph
                         orchestration, resilience ladder, pgvector parity
frontend/
  lib/sse.ts             spec-correct SSE framer (CRLF/LF/CR)
  lib/turn.ts            pure stream -> UI turn reducer (tested)
  lib/useChat.ts         React binding over the reducer
  lib/api.ts             POST + SSE transport
  components/            message, step trail, composer, observability drawer
```
