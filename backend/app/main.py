"""FastAPI entrypoint. Mounts chat (SSE), realtime (voice), and observability routes,
and warms the vector index on startup when using the in-memory store."""
from __future__ import annotations
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.rag.store import ingest_kb, get_store, MemoryStore
from app.agent.tools import seed_directory
from app.persistence import get_persistence
from app.routes import chat, realtime, observability, admin

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create the persistence tables and load the four demo accounts. Idempotent, so a
    # restart neither duplicates them nor resets state a reviewer already changed
    # (a refund issued before the restart stays issued).
    try:
        n = await seed_directory()
        db = get_persistence()
        print(f"\u2713 directory ready on {db.kind} ({n} seed account(s) written)")
    except Exception as e:  # noqa: BLE001 - never block boot on the datastore
        print(f"\u26a0 persistence unavailable, continuing without it: {e}")

    # In-memory store needs warming each boot; pgvector persists, so ingest via the
    # script instead (avoids re-embedding on every deploy).
    if isinstance(get_store(), MemoryStore):
        try:
            n = await ingest_kb()
            print(f"✓ warmed in-memory vector index with {n} chunks")
        except Exception as e:  # don't crash the app if embeddings are unavailable at boot
            print(f"⚠ KB warm-up skipped: {e}")
    yield


app = FastAPI(title="Northwind Support Agent", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware, allow_origins=settings.cors_list, allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"])

app.include_router(chat.router)
app.include_router(realtime.router)
app.include_router(observability.router)
app.include_router(admin.router)


@app.get("/health")
async def health():
    return {"status": "ok", "environment": settings.environment,
            "store": type(get_store()).__name__, "provider": settings.llm_provider,
            "persistence": get_persistence().kind,
            # Whether the console is reachable — never the token itself.
            "admin_console": bool((settings.admin_token or "").strip())}
