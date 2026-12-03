import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.knowledge import list_documents
from app.core.pagination import PageParams
from app.database import Base
from app.models.ai import KBDocument, KnowledgeBase


@pytest.mark.asyncio
async def test_document_list_is_paginated_and_scoped(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pages.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            db.add_all([KnowledgeBase(id=1, name="first"), KnowledgeBase(id=2, name="second")])
            await db.flush()
            for i in range(23):
                db.add(KBDocument(kb_id=1, filename=f"file-{i}.txt", file_path=f"/tmp/{i}"))
            db.add(KBDocument(kb_id=2, filename="other.txt", file_path="/tmp/other"))
            await db.commit()
            res = await list_documents(1, params=PageParams(page=2, page_size=20), _=None, db=db)
            page = res["data"]
            assert page["total"] == 23
            assert page["page"] == 2
            assert page["page_size"] == 20
            assert page["pages"] == 2
            assert [row["filename"] for row in page["items"]] == ["file-2.txt", "file-1.txt", "file-0.txt"]
            assert PageParams(page=1, page_size=500).page_size == 200
    finally:
        await engine.dispose()
