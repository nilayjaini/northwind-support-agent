"""Retrieval layer. Two interchangeable backends behind one interface:

  * PgVectorStore  — production path: Postgres + pgvector (Supabase-compatible).
  * MemoryStore    — zero-setup local/demo path: cosine over in-memory embeddings.

Both return scored, cited chunks. The *max* cosine score drives the grounding gate:
below `confidence_threshold` the agent escalates rather than answering unsupported."""
from __future__ import annotations
import glob
import os
import re
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from app.config import get_settings
from app.llm import embed_texts

settings = get_settings()


@dataclass
class Chunk:
    source: str
    text: str
    embedding: list[float] | None = None


# --- Chunking --------------------------------------------------------------------
def chunk_markdown(text: str, source: str, max_chars: int = 800, overlap: int = 120) -> list[Chunk]:
    """Split on headings first (policies are heading-structured), then pack paragraphs
    up to max_chars with a small overlap so a policy clause is never split mid-sentence.
    Heading-aware chunking keeps each chunk about one coherent rule — which is what makes
    the confidence signal meaningful."""
    sections = re.split(r"\n(?=#{1,6}\s)", text)
    chunks: list[Chunk] = []
    for section in sections:
        section = section.strip()
        if not section:
            continue
        if len(section) <= max_chars:
            chunks.append(Chunk(source=source, text=section))
            continue
        paras = [p.strip() for p in section.split("\n\n") if p.strip()]
        buf = ""
        for p in paras:
            if len(buf) + len(p) + 2 > max_chars and buf:
                chunks.append(Chunk(source=source, text=buf.strip()))
                buf = buf[-overlap:] + "\n\n" + p
            else:
                buf = f"{buf}\n\n{p}" if buf else p
        if buf.strip():
            chunks.append(Chunk(source=source, text=buf.strip()))
    return chunks


def load_kb(kb_dir: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(glob.glob(os.path.join(kb_dir, "*.md"))):
        with open(path, encoding="utf-8") as f:
            chunks += chunk_markdown(f.read(), source=os.path.basename(path))
    return chunks


def _cosine(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    a = a / (np.linalg.norm(a) + 1e-9)
    b = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-9)
    return b @ a


# --- In-memory backend (default for local demo) ----------------------------------
class MemoryStore:
    def __init__(self) -> None:
        self._chunks: list[Chunk] = []
        self._matrix: np.ndarray | None = None

    async def ingest(self, chunks: list[Chunk]) -> int:
        embeddings = await embed_texts([c.text for c in chunks])
        for c, e in zip(chunks, embeddings):
            c.embedding = e
        self._chunks = chunks
        self._matrix = np.array(embeddings, dtype=np.float32)
        return len(chunks)

    async def count(self) -> int:
        """Always 0 on a fresh process: this store lives and dies with the process."""
        return len(self._chunks)

    async def search(self, query: str, k: int | None = None) -> list[dict]:
        k = k or settings.retrieval_k
        if self._matrix is None:
            return []
        q = np.array((await embed_texts([query]))[0], dtype=np.float32)
        scores = _cosine(q, self._matrix)
        idx = np.argsort(-scores)[:k]
        return [{"source": self._chunks[i].source, "score": float(scores[i]),
                 "snippet": self._chunks[i].text} for i in idx]


# --- pgvector backend (production) -----------------------------------------------
# Below this row count an exact scan is both faster AND perfectly accurate, so an
# approximate index is actively harmful. See `_tune_index`.
IVFFLAT_MIN_ROWS = 1_000
# pgvector's own guidance: lists ~ rows/1000 up to 1M rows, and probes ~ sqrt(lists).
IVFFLAT_ROWS_PER_LIST = 1_000


class PgVectorStore:
    """Postgres + pgvector (Supabase-compatible).

    The index strategy is deliberate. A first cut created
    `ivfflat (... ) WITH (lists = 100)` unconditionally; on a 22-chunk policy corpus
    that partitions the space into 100 cells, and because `ivfflat.probes` defaults to
    1, a query scanned a single near-empty cell and returned 2 rows for a top-4 query
    — with the *wrong* top result. Recall collapsed silently: no error, just worse
    answers, which for a grounded support agent means wrong policy quoted to a
    customer. IVFFlat is now sized from the corpus and skipped entirely while the
    corpus is small."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool = None
        self._probes = 1

    async def _ensure(self):
        import asyncpg
        if self._pool is None:
            self._pool = await asyncpg.create_pool(self._dsn, min_size=1, max_size=5)
            async with self._pool.acquire() as con:
                await con.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                await con.execute(
                    f"""CREATE TABLE IF NOT EXISTS kb_chunks (
                            id bigserial PRIMARY KEY,
                            source text NOT NULL,
                            text text NOT NULL,
                            embedding vector({settings.embed_dim})
                        );""")
            # An existing deployment may carry the badly-sized index from before.
            await self._tune_index()
        return self._pool

    async def _tune_index(self) -> None:
        """Size the ANN index to the corpus, or drop it and scan exactly when small."""
        async with self._pool.acquire() as con:
            rows = await con.fetchval("SELECT count(*) FROM kb_chunks;")
            await con.execute("DROP INDEX IF EXISTS kb_chunks_embedding_idx;")
            if rows < IVFFLAT_MIN_ROWS:
                # Exact scan: 100% recall, and faster than ANN at this size.
                self._probes = 1
                return
            lists = max(1, min(1000, rows // IVFFLAT_ROWS_PER_LIST))
            self._probes = max(1, int(lists ** 0.5))
            await con.execute(
                f"CREATE INDEX kb_chunks_embedding_idx ON kb_chunks "
                f"USING ivfflat (embedding vector_cosine_ops) WITH (lists = {lists});")

    async def count(self) -> int:
        """How many chunks are already indexed.

        This is what makes a deploy self-healing: the caller embeds the corpus only
        when the table is empty, so a restart costs one cheap SELECT instead of
        re-embedding (and re-paying for) a corpus that is already there.
        """
        pool = await self._ensure()
        async with pool.acquire() as con:
            return int(await con.fetchval("SELECT count(*) FROM kb_chunks;"))

    async def ingest(self, chunks: list[Chunk]) -> int:
        pool = await self._ensure()
        embeddings = await embed_texts([c.text for c in chunks])
        async with pool.acquire() as con:
            # One transaction: a failed re-ingest must not leave an empty index behind.
            async with con.transaction():
                await con.execute("TRUNCATE kb_chunks;")
                await con.executemany(
                    "INSERT INTO kb_chunks (source, text, embedding) VALUES ($1, $2, $3::vector);",
                    [(c.source, c.text, _vec(e)) for c, e in zip(chunks, embeddings)])
        await self._tune_index()   # re-size now that the row count is known
        return len(chunks)

    async def search(self, query: str, k: int | None = None) -> list[dict]:
        k = k or settings.retrieval_k
        pool = await self._ensure()
        q = _vec((await embed_texts([query]))[0])
        async with pool.acquire() as con:
            if self._probes > 1:
                await con.execute(f"SET LOCAL ivfflat.probes = {self._probes};")
            rows = await con.fetch(
                "SELECT source, text, 1 - (embedding <=> $1::vector) AS score "
                "FROM kb_chunks ORDER BY embedding <=> $1::vector LIMIT $2;", q, k)
        return [{"source": r["source"], "score": float(r["score"]), "snippet": r["text"]}
                for r in rows]


def _vec(values: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in values) + "]"


def build_store():
    """pgvector when DATABASE_URL is set, in-memory when it is not.

    One rule, no sentinels: if you configured a database, we use it."""
    dsn = (settings.database_url or "").strip()
    return PgVectorStore(dsn) if dsn else MemoryStore()


@lru_cache
def get_store():
    """Process-wide singleton so ingestion and retrieval share the same in-memory
    index (and the same pool for pgvector)."""
    return build_store()


KB_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "kb")


async def ingest_kb() -> int:
    """Load the seed policies and (re)build the index. Safe to call on startup."""
    store = get_store()
    chunks = load_kb(os.path.abspath(KB_DIR))
    return await store.ingest(chunks)
