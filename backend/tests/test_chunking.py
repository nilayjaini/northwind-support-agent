"""Chunking tests: heading-aware splitting keeps chunks bounded and non-empty."""
from app.rag.store import chunk_markdown, load_kb
import os


def test_chunk_respects_headings_and_size():
    md = ("# A\n\n" + "alpha. " * 60 + "\n\n"
          "# B\n\n" + "beta. " * 60 + "\n\n"
          "# C\n\nshort.")
    chunks = chunk_markdown(md, source="t.md", max_chars=400)
    assert len(chunks) >= 3
    assert all(c.text.strip() for c in chunks)
    assert all(len(c.text) <= 800 for c in chunks)   # max_chars + overlap headroom
    assert all(c.source == "t.md" for c in chunks)


def test_load_kb_reads_seed_policies():
    kb_dir = os.path.join(os.path.dirname(__file__), "..", "kb")
    chunks = load_kb(os.path.abspath(kb_dir))
    assert len(chunks) >= 4
    sources = {c.source for c in chunks}
    assert "01-billing-and-refunds.md" in sources
