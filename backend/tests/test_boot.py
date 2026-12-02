"""Boot-time index warm-up.

The regression these cover shipped as a one-line `isinstance` check and would have
taken the whole live demo down without raising anything. `main.lifespan` warmed the
index only when the store was the in-memory one:

    if isinstance(get_store(), MemoryStore):
        await ingest_kb()

Setting DATABASE_URL is what selects pgvector, so on a real deploy the branch was
false and nothing ever ingested. kb_chunks stayed empty, every search returned no
rows, max_score was 0, and no answer could be grounded — while /health reported "ok".
The failure was invisible from outside and silent in the logs.

So: assert the behaviour, not the branch. An empty index gets ingested whatever
backend it is, and a populated one is left alone.
"""
from __future__ import annotations

import app.main as main


class FakeStore:
    def __init__(self, rows: int) -> None:
        self._rows = rows
        self.count_calls = 0

    async def count(self) -> int:
        self.count_calls += 1
        return self._rows


def _patch(monkeypatch, store, ingest_raises: Exception | None = None):
    """Swap the store and ingest, and neuter seeding (covered by its own tests)."""
    calls: list[str] = []

    async def fake_ingest():
        calls.append("ingest")
        if ingest_raises:
            raise ingest_raises
        return 22

    async def fake_seed():
        return 0

    monkeypatch.setattr(main, "get_store", lambda: store)
    monkeypatch.setattr(main, "ingest_kb", fake_ingest)
    monkeypatch.setattr(main, "seed_directory", fake_seed)
    return calls


async def test_empty_index_is_ingested(monkeypatch):
    """The deploy case that was broken: a real database with nothing in it."""
    store = FakeStore(rows=0)
    calls = _patch(monkeypatch, store)
    async with main.lifespan(main.app):
        pass
    assert calls == ["ingest"], "an empty index must be warmed regardless of backend"


async def test_populated_index_is_not_re_embedded(monkeypatch):
    """Restarts must not re-embed. Embeddings cost money and the corpus is already
    indexed; the whole point of asking for a count is to make a restart cheap."""
    store = FakeStore(rows=22)
    calls = _patch(monkeypatch, store)
    async with main.lifespan(main.app):
        pass
    assert calls == []
    assert store.count_calls == 1, "one cheap SELECT, not a re-ingest"


async def test_boot_survives_an_unavailable_index(monkeypatch):
    """A missing embeddings provider or unreachable database must not stop the app
    from starting. Serving degraded beats not serving: the tool layer still works,
    and retrieval failures are already handled per-turn in the graph."""
    store = FakeStore(rows=0)
    calls = _patch(monkeypatch, store, ingest_raises=RuntimeError("no API key"))
    async with main.lifespan(main.app):
        pass
    assert calls == ["ingest"]  # it tried, it failed, boot continued
