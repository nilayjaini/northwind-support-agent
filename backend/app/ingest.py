"""Embed the seed KB into the vector store.

    python -m app.ingest

For the in-memory store this also runs automatically on API startup; for pgvector run
it once after setting DATABASE_URL (it truncates + re-inserts, so it's idempotent)."""
import asyncio

from app.rag.store import ingest_kb


async def main() -> None:
    n = await ingest_kb()
    print(f"✓ ingested {n} chunks into the vector store")


if __name__ == "__main__":
    asyncio.run(main())
