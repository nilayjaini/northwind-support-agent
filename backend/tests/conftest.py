"""Shared fixtures.

The customer directory is persisted data now rather than a module-level dict, so each
test needs a known starting state. Three things matter here:

  1. Tests must never touch a real datastore. A developer with DATABASE_URL set in
     their .env would otherwise have unit tests writing to — and issuing refunds
     against — their actual Postgres. The in-memory backend is forced explicitly.
  2. State must not leak between tests. `execute_action` marks a charge refunded now,
     so without a reset the second test to refund Ben's duplicate would fail as
     already-refunded and the suite would silently depend on test order.
  3. This fixture is SYNCHRONOUS. An autouse async fixture is function-scoped, which
     collides with test_pgvector.py's module-scoped event loop
     (MultipleEventLoopsRequestedError at collection). Seeding runs in its own
     short-lived loop instead, which is safe because MemoryPersistence holds no
     loop-bound primitives.
"""
import asyncio

import pytest

from app import persistence
from app.agent import tools


@pytest.fixture(autouse=True)
def fresh_directory():
    persistence.set_persistence(persistence.MemoryPersistence())
    # Closed explicitly: one leaked loop per test left ~120 selectors open and the
    # interpreter dumped "Invalid file descriptor: -1" tracebacks at shutdown, which
    # look exactly like a real failure in CI output.
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(tools.seed_directory(force=True))
    finally:
        loop.close()
    yield
    persistence.set_persistence(None)
