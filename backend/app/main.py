"""FastAPI entrypoint. Mounts chat (SSE), realtime (voice), observability and admin
routes, and warms the vector index on startup if it is empty."""
from __future__ import annotations
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.rag.store import ingest_kb, get_store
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

    # Warm the vector index if, and only if, it is empty.
    #
    # This used to warm the in-memory store and skip pgvector entirely, on the reasoning
    # that pgvector persists so a deploy shouldn't re-embed the corpus. The reasoning was
    # right; the conclusion was a silent, total failure. Setting DATABASE_URL selects
    # pgvector, so on a real deploy *nothing* ingested: kb_chunks stayed empty, every
    # search returned zero rows, max_score was always 0, and not one answer could be
    # grounded. /health still said "ok". Nothing in the logs said otherwise.
    #
    # Asking the store how many chunks it holds gets both properties at once: the first
    # boot against an empty database ingests, and every later boot costs one SELECT
    # instead of re-embedding a corpus that is already indexed. The in-memory store
    # reports 0 on a fresh process, so it warms every boot exactly as before — one code
    # path now, no backend-specific branch to get wrong again.
    try:
        store = get_store()
        existing = await store.count()
        if existing:
            print(f"✓ vector index already holds {existing} chunks ({type(store).__name__})")
        else:
            n = await ingest_kb()
            print(f"✓ ingested {n} chunks into {type(store).__name__}")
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
