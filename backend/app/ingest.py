"""Re-embed the seed KB into the vector store.

    DATABASE_URL='postgresql://...' python -m app.ingest

Not needed for a first deploy: the API ingests on startup when the index is empty, for
both backends. This is for the one case startup cannot infer — the KB files changed, so
the index is stale, and a populated table is indistinguishable from an up-to-date one.
Refreshing is therefore an explicit act.

Ingest truncates and re-inserts inside one transaction, so it is idempotent and a
failure part-way leaves the previous index intact rather than an empty one.
"""
import asyncio

from app.rag.store import get_store, ingest_kb


async def main() -> None:
    store = get_store()
    kind = type(store).__name__
    if kind == "MemoryStore":
        # Worth saying out loud: this would build an index in a process that is about
        # to exit, which looks like success and achieves nothing.
        print("✗ DATABASE_URL is not set, so this would index into a process that is "
              "about to exit. The API warms its own in-memory index on startup; set "
              "DATABASE_URL to re-index a real database.")
        raise SystemExit(1)
    before = await store.count()
    n = await ingest_kb()
    print(f"✓ {kind}: {before} chunk(s) → {n} chunk(s) re-embedded and indexed")


if __name__ == "__main__":
    asyncio.run(main())
