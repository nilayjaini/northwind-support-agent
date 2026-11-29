"""pgvector integration tests.

Skipped automatically unless a Postgres with the pgvector extension is reachable:

    docker compose up -d
    pytest -q

Why these exist: the first pgvector implementation created
`ivfflat (...) WITH (lists = 100)` unconditionally. On a 22-chunk corpus with the
default `ivfflat.probes = 1`, a top-4 query returned 2 rows and ranked the WRONG
chunk first — silent recall collapse, no error anywhere. For a grounded support agent
that means quoting the wrong policy to a customer. The parity test below is the guard:
the production backend must rank identically to the reference in-memory backend."""
from __future__ import annotations
import asyncio
import os

import pytest
import pytest_asyncio

from app.rag.store import MemoryStore, PgVectorStore, load_kb, KB_DIR

# The connection pool is bound to the loop that created it, so the fixture and the
# tests that use it must share one module-scoped event loop.
pytestmark = pytest.mark.asyncio(loop_scope="module")

DSN = os.getenv("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/support")
QUERIES = [
    "How do refunds work on annual plans?",
    "What is the enterprise SLA?",
    "How do I reset account access?",
]


async def _pg_available() -> bool:
    try:
        import asyncpg
        con = await asyncio.wait_for(asyncpg.connect(DSN), timeout=3)
    except Exception:
        return False
    try:
        await con.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        return True
    except Exception:
        return False
    finally:
        await con.close()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def pg():
    if not await _pg_available():
        pytest.skip("no pgvector Postgres reachable — run `docker compose up -d`")
    store = PgVectorStore(DSN)
    await store.ingest(load_kb(os.path.abspath(KB_DIR)))
    return store


async def test_returns_the_requested_number_of_results(pg):
    """The original bug surfaced exactly here: 2 rows came back for a top-4 query."""
    hits = await pg.search(QUERIES[0], k=4)
    assert len(hits) == 4, f"expected 4 hits, got {len(hits)} — ANN recall collapse?"


async def test_small_corpus_uses_exact_search_not_a_mis_sized_index(pg):
    pool = await pg._ensure()
    async with pool.acquire() as con:
        rows = await con.fetchval("SELECT count(*) FROM kb_chunks;")
        idx = await con.fetchval(
            "SELECT count(*) FROM pg_indexes "
            "WHERE tablename = 'kb_chunks' AND indexname = 'kb_chunks_embedding_idx';")
    assert rows > 0
    # Under the threshold an approximate index costs recall and buys nothing.
    assert idx == 0, "an IVFFlat index on a tiny corpus silently destroys recall"


async def test_ranking_matches_the_in_memory_reference(pg):
    """Production and demo backends must agree, or the demo proves nothing."""
    mem = MemoryStore()
    await mem.ingest(load_kb(os.path.abspath(KB_DIR)))

    for q in QUERIES:
        pg_hits = await pg.search(q, k=4)
        mem_hits = await mem.search(q, k=4)
        assert [h["source"] for h in pg_hits] == [h["source"] for h in mem_hits], f"ranking differs for {q!r}"
        assert [h["snippet"] for h in pg_hits] == [h["snippet"] for h in mem_hits]
        for a, b in zip(pg_hits, mem_hits):
            # Ranking must match exactly; scores only to float32 precision. pgvector
            # stores float4 and numpy computes in float32, so ~1e-4 drift is expected
            # and harmless — the grounding threshold has orders more headroom.
            assert a["score"] == pytest.approx(b["score"], abs=1e-3), f"score drift for {q!r}"


async def test_scores_are_cosine_similarity_in_zero_to_one(pg):
    hits = await pg.search(QUERIES[0], k=4)
    assert all(0.0 <= h["score"] <= 1.0 for h in hits)
    # Descending, so the grounding gate can read hits[0] as the max.
    assert hits == sorted(hits, key=lambda h: -h["score"])


async def test_ingest_is_idempotent(pg):
    chunks = load_kb(os.path.abspath(KB_DIR))
    before = await pg.search(QUERIES[0], k=4)
    await pg.ingest(chunks)
    await pg.ingest(chunks)
    pool = await pg._ensure()
    async with pool.acquire() as con:
        rows = await con.fetchval("SELECT count(*) FROM kb_chunks;")
    assert rows == len(chunks), "re-ingest must replace, not duplicate"
    assert [h["source"] for h in await pg.search(QUERIES[0], k=4)] == [h["source"] for h in before]
