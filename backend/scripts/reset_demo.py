"""Apply scripts/reset_demo.sql to the database in DATABASE_URL.

    DATABASE_URL='postgresql://...' python scripts/reset_demo.py

Exists because psql is not installed everywhere, and asyncpg already is — it is a
backend dependency. Same statements, same single transaction, one less thing to set up
before recording a walkthrough.
"""
import asyncio
import os
import pathlib
import sys

import asyncpg

SQL = pathlib.Path(__file__).with_name("reset_demo.sql")


async def main() -> None:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        sys.exit("✗ DATABASE_URL is not set. Pass the database's EXTERNAL connection "
                 "string — the internal one is only routable from inside Render.")
    # The file already wraps itself in BEGIN/COMMIT, so a failure part-way leaves the
    # demo data exactly as it was rather than half-reset.
    con = await asyncpg.connect(dsn)
    try:
        await con.execute(SQL.read_text())
        convos = await con.fetchval("SELECT count(*) FROM conversations;")
        people = await con.fetchval("SELECT count(*) FROM customers;")
        unrefunded = await con.fetchval(
            "SELECT count(*) FROM customers c, jsonb_array_elements(c.charges) ch "
            "WHERE ch->>'refunded' = 'false';")
    finally:
        await con.close()
    print(f"✓ reset: {convos} conversation(s), {people} customer(s), "
          f"{unrefunded} refundable charge(s)")


if __name__ == "__main__":
    asyncio.run(main())
