import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.services.docparser import extract_text
from app.services.knowledge import build_rag_context, expand_to_parents, search_kb


def test_html_upload_extracts_body_not_styles_or_scripts():
    raw = (b"<html><head><title>private title</title><style>.x {color:red}</style></head>"
           b"<body><nav>menu links</nav><h1>Guide &amp; Tips</h1>"
           b"<p>searchable <strong>details</strong></p><script>alert('x')</script></body></html>")
    text, info = extract_text(raw, "guide.html")
    assert info["used_parser"] == "html"
    assert "Guide & Tips" in text
    assert "searchable details" in text
    assert all(word not in text for word in ("private title", "color:red", "menu links", "alert", "<strong>"))


def test_non_html_markup_examples_remain_unchanged():
    text, _ = extract_text(b"Use <strong> tag in HTML", "notes.md")
    assert "<strong>" in text


@pytest.mark.asyncio
async def test_existing_html_chunks_are_cleaned_in_search_and_chat_parent(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            kb = KnowledgeBase(name="legacy", embedding_model="local-hash")
            db.add(kb)
            await db.flush()
            doc = KBDocument(kb_id=kb.id, filename="legacy.html", file_path="/missing/legacy", status="done")
            db.add(doc)
            await db.flush()
            db.add(KBChunk(kb_id=kb.id, doc_id=doc.id, seq=0,
                           content="<style>.noise{color:red}</style><p>uniquephrase &amp; details</p>",
                           embedding_model="local-hash", embedding_dim=256))
            await db.commit()
            result = await search_kb(db, kb.id, "uniquephrase", mode="fulltext")
            assert len(result.hits) == 1
            assert result.hits[0]["content"] == "uniquephrase & details"
            style_result = await search_kb(db, kb.id, "color", mode="fulltext")
            assert style_result.hits == []
            parents = await expand_to_parents(db, result.hits)
            context = build_rag_context(parents)
            assert "uniquephrase & details" in context
            assert "<style>" not in context
            assert "color:red" not in context
    finally:
        await engine.dispose()
