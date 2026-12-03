"""Durable knowledge base ingestion from staged upload documents."""
from __future__ import annotations

import asyncio
import json
import logging
import os

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.services.docparser import extract_text
from app.services.embedding import chunk_text, embed_batch
from app.services.knowledge import resolve_kb_provider

logger = logging.getLogger(__name__)
POLL_SECONDS = 2


def _parse_and_embed(path, filename, provider):
    with open(path, "rb") as source:
        raw = source.read()
    text, info = extract_text(raw, filename)
    chunks = chunk_text(text)
    vectors = embed_batch(provider, chunks)
    return chunks, vectors, info


async def recover_on_startup() -> None:
    async with async_session_maker() as db:
        docs = (await db.execute(
            select(KBDocument).where(KBDocument.source == "upload", KBDocument.status == "processing")
        )).scalars().all()
        for doc in docs:
            if doc.file_path and os.path.isfile(doc.file_path):
                doc.status = "pending"
                doc.ingest_error = None
            else:
                doc.status = "failed"
                doc.index_status = "failed"
                doc.ingest_error = "Original uploaded file is missing; upload it again"
        await db.commit()


async def claim_next(db: AsyncSession) -> int | None:
    for _ in range(3):
        doc_id = (await db.execute(
            select(KBDocument.id)
            .where(KBDocument.source == "upload", KBDocument.status == "pending")
            .order_by(KBDocument.id).limit(1)
        )).scalar_one_or_none()
        if doc_id is None:
            return None
        result = await db.execute(
            update(KBDocument)
            .where(KBDocument.id == doc_id, KBDocument.source == "upload", KBDocument.status == "pending")
            .values(status="processing", ingest_error=None)
        )
        if result.rowcount == 1:
            await db.commit()
            return doc_id
        await db.rollback()
    return None


async def process_document(doc_id: int) -> None:
    try:
        async with async_session_maker() as db:
            doc = await db.get(KBDocument, doc_id)
            if doc is None or doc.source != "upload" or doc.status != "processing":
                return
            kb = await db.get(KnowledgeBase, doc.kb_id)
            if kb is None:
                return
            provider = await resolve_kb_provider(db, kb)
            path, filename = doc.file_path, doc.filename

        chunks, vectors, _ = await asyncio.to_thread(_parse_and_embed, path, filename, provider)
        async with async_session_maker() as db:
            doc = await db.get(KBDocument, doc_id)
            if doc is None or doc.status != "processing":
                return
            kb = await db.get(KnowledgeBase, doc.kb_id)
            if kb is None:
                return
            await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc_id))
            dim = len(vectors[0]) if vectors else None
            for seq, (chunk, vector) in enumerate(zip(chunks, vectors)):
                db.add(KBChunk(
                    kb_id=doc.kb_id, doc_id=doc_id, seq=seq, content=chunk,
                    embedding=json.dumps(vector), embedding_model=provider.tag, embedding_dim=dim,
                ))
            doc.chunk_count = len(chunks)
            doc.status = "done"
            doc.index_status = "fresh"
            doc.ingest_error = None
            if dim and kb.embedding_dim != dim:
                kb.embedding_dim = dim
            await db.commit()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("KB ingestion failed for document %s", doc_id)
        async with async_session_maker() as db:
            doc = await db.get(KBDocument, doc_id)
            if doc is not None and doc.status == "processing":
                doc.status = "failed"
                doc.index_status = "failed"
                doc.ingest_error = str(exc)[:1024] or type(exc).__name__
                await db.commit()


async def worker_loop() -> None:
    while True:
        try:
            async with async_session_maker() as db:
                doc_id = await claim_next(db)
            if doc_id is not None:
                await process_document(doc_id)
                continue
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("KB ingestion worker iteration failed")
        await asyncio.sleep(POLL_SECONDS)
