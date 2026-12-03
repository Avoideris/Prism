import io
import os

import pytest
import pytest_asyncio
from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.knowledge import upload_document
from app.config import settings
from app.database import Base
from app.models.ai import KBChunk, KBDocument, KnowledgeBase


@pytest_asyncio.fixture
async def maker(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ingest.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def accepted(maker, name="guide.txt", data=b"some useful words"):
    async with maker() as db:
        kb = KnowledgeBase(name="sample", embedding_model="local-hash")
        db.add(kb)
        await db.commit()
        await db.refresh(kb)
        upload = UploadFile(filename=name, file=io.BytesIO(data))
        response = await upload_document(kb.id, file=upload, _=None, db=db)
    return kb.id, response["data"]


@pytest.mark.asyncio
async def test_upload_returns_only_after_staging_without_indexing(maker):
    kb_id, response = await accepted(maker)
    assert response["status"] == "pending"
    async with maker() as db:
        doc = await db.get(KBDocument, response["id"])
        assert doc.kb_id == kb_id
        assert doc.status == "pending"
        assert os.path.isfile(doc.file_path)
        assert open(doc.file_path, "rb").read() == b"some useful words"
        assert (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all() == []


@pytest.mark.asyncio
async def test_worker_indexes_accepted_document_after_request_ends(maker, monkeypatch):
    from app.services import kb_ingest

    monkeypatch.setattr(kb_ingest, "async_session_maker", maker)
    kb_id, response = await accepted(maker)
    async with maker() as db:
        assert await kb_ingest.claim_next(db) == response["id"]
    await kb_ingest.process_document(response["id"])
    async with maker() as db:
        doc = await db.get(KBDocument, response["id"])
        assert doc.status == "done"
        assert doc.chunk_count > 0
        chunks = (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all()
        assert len(chunks) == doc.chunk_count
        assert chunks[0].embedding_model == "local-hash"


@pytest.mark.asyncio
async def test_embedding_failure_is_saved_without_partial_chunks(maker, monkeypatch):
    from app.services import kb_ingest
    from app.services.embedding import EmbeddingError

    monkeypatch.setattr(kb_ingest, "async_session_maker", maker)
    _, response = await accepted(maker)
    def fail(provider, chunks):
        raise EmbeddingError("embedding service refused request")
    monkeypatch.setattr(kb_ingest, "embed_batch", fail)
    async with maker() as db:
        assert await kb_ingest.claim_next(db) == response["id"]
    await kb_ingest.process_document(response["id"])
    async with maker() as db:
        doc = await db.get(KBDocument, response["id"])
        assert doc.status == "failed"
        assert "embedding service refused request" in doc.ingest_error
        assert (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all() == []


@pytest.mark.asyncio
async def test_restart_recovers_interrupted_upload_and_rejects_missing_file(maker, monkeypatch):
    from app.services import kb_ingest

    monkeypatch.setattr(kb_ingest, "async_session_maker", maker)
    _, one = await accepted(maker)
    async with maker() as db:
        db.add(KBDocument(kb_id=1, filename="missing.txt", file_path="/missing/upload", source="upload", status="processing"))
        db.add(KBDocument(kb_id=1, filename="new.md", file_path="/missing/created", source="created", status="processing"))
        doc = await db.get(KBDocument, one["id"])
        doc.status = "processing"
        await db.commit()
    await kb_ingest.recover_on_startup()
    async with maker() as db:
        docs = (await db.execute(select(KBDocument).order_by(KBDocument.id))).scalars().all()
        assert [d.status for d in docs] == ["pending", "failed", "processing"]
        assert docs[1].ingest_error


@pytest.mark.asyncio
async def test_deleted_upload_is_not_recreated_by_worker(maker, monkeypatch):
    from app.services import kb_ingest

    monkeypatch.setattr(kb_ingest, "async_session_maker", maker)
    _, response = await accepted(maker)
    async with maker() as db:
        assert await kb_ingest.claim_next(db) == response["id"]
        await db.delete(await db.get(KBDocument, response["id"]))
        await db.commit()
    await kb_ingest.process_document(response["id"])
    async with maker() as db:
        assert await db.get(KBDocument, response["id"]) is None
        assert (await db.execute(select(KBChunk).where(KBChunk.doc_id == response["id"]))).scalars().all() == []
