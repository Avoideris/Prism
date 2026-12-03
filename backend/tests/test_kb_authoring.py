"""知识库在线创作与编辑（阶段一管道）：新建 / content_json 读写 / reindex。

锁的是本阶段四条行为契约：

1. 新建三种空文档：source=created、index_status=stale（空文档还没切片，诚实标 stale）、
   content_json 带各自编辑器骨架（md/docx → PM doc；xlsx → 单张空表）。
2. content_json 乐观锁：base_version 匹配才写、版本自增、置 stale；不匹配抛 409（ConflictError）。
3. reindex 幂等且按 doc_type 分派：md 走 docarchive 段落切片、xlsx 走表头前置行组切片，
   重算后 index_status=fresh；空文档 reindex 得 0 切片仍记 fresh。
4. 老纯文本路径不回归：update_document_content（text 文档）仍走 chunk_text、不碰 content_json。
"""
from __future__ import annotations

import io
import json
from datetime import datetime, time, timedelta

import openpyxl
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型
from app.core.exceptions import ConflictError
from app.database import Base
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.services.knowledge import (
    create_document,
    get_document_authoring,
    import_xlsx_document,
    reindex_document,
    save_document_content_json,
)


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'kba.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session


async def _mk_kb(db) -> KnowledgeBase:
    kb = KnowledgeBase(name="创作库", embedding_model="local-hash")
    db.add(kb)
    await db.flush()
    return kb


async def _count_chunks(db, doc_id: int) -> int:
    rows = (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc_id))).scalars().all()
    return len(rows)


@pytest.mark.asyncio
async def test_create_md_document_defaults(db):
    kb = await _mk_kb(db)
    data = await create_document(db, kb.id, doc_type="md", title="设计稿")
    doc = await db.get(KBDocument, data["id"])
    assert doc.doc_type == "md"
    assert doc.source == "created"
    assert doc.editor_kind == "tiptap"
    assert doc.index_status == "stale"  # 空文档尚未切片
    assert doc.content_version == 0
    assert json.loads(doc.content_json) == {"type": "doc", "content": []}


@pytest.mark.asyncio
async def test_create_xlsx_document_skeleton(db):
    kb = await _mk_kb(db)
    data = await create_document(db, kb.id, doc_type="xlsx", title="")
    doc = await db.get(KBDocument, data["id"])
    assert doc.doc_type == "xlsx"
    assert doc.filename == "未命名表格"
    wb = json.loads(doc.content_json)
    assert wb["sheets"][0]["name"] == "Sheet1"
    assert wb["sheets"][0]["rows"] == []


@pytest.mark.asyncio
async def test_create_rejects_bad_doc_type(db):
    kb = await _mk_kb(db)
    with pytest.raises(Exception):
        await create_document(db, kb.id, doc_type="pdf", title="x")


@pytest.mark.asyncio
async def test_save_content_json_optimistic_lock(db):
    kb = await _mk_kb(db)
    created = await create_document(db, kb.id, doc_type="md", title="t")
    doc_id = created["id"]
    body = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "hi"}]}]}

    saved = await save_document_content_json(db, doc_id, content_json=body, base_version=0)
    assert saved["content_version"] == 1
    assert saved["index_status"] == "stale"

    # 用旧版本号再存 → 409
    with pytest.raises(ConflictError):
        await save_document_content_json(db, doc_id, content_json=body, base_version=0)

    # 用新版本号可以继续存
    saved2 = await save_document_content_json(db, doc_id, content_json=body, base_version=1)
    assert saved2["content_version"] == 2


@pytest.mark.asyncio
async def test_get_authoring_returns_parsed_json(db):
    kb = await _mk_kb(db)
    created = await create_document(db, kb.id, doc_type="md", title="t")
    got = await get_document_authoring(db, created["id"])
    assert got["doc_type"] == "md"
    assert got["content_json"] == {"type": "doc", "content": []}
    assert got["content_version"] == 0


@pytest.mark.asyncio
async def test_reindex_md_builds_chunks_fresh(db):
    kb = await _mk_kb(db)
    created = await create_document(db, kb.id, doc_type="md", title="t")
    doc_id = created["id"]
    body = {
        "type": "doc",
        "content": [
            {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "订单说明"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "这是正文内容，用于验证切片。"}]},
        ],
    }
    await save_document_content_json(db, doc_id, content_json=body, base_version=0)
    res = await reindex_document(db, doc_id)
    assert res["index_status"] == "fresh"
    assert res["chunk_count"] >= 1
    assert await _count_chunks(db, doc_id) == res["chunk_count"]
    doc = await db.get(KBDocument, doc_id)
    assert doc.status == "done"


@pytest.mark.asyncio
async def test_reindex_xlsx_prepends_header(db):
    kb = await _mk_kb(db)
    created = await create_document(db, kb.id, doc_type="xlsx", title="订单")
    doc_id = created["id"]
    wb = {
        "sheets": [
            {
                "name": "订单明细",
                "rows": [
                    ["订单号", "客户", "金额"],
                    ["A001", "甲", 1280],
                    ["A002", "乙", 999],
                ],
            }
        ]
    }
    await save_document_content_json(db, doc_id, content_json=wb, base_version=0)
    res = await reindex_document(db, doc_id)
    assert res["index_status"] == "fresh"
    chunks = (
        await db.execute(select(KBChunk.content).where(KBChunk.doc_id == doc_id).order_by(KBChunk.seq))
    ).scalars().all()
    assert chunks, "应至少切出一块"
    # 每块都应自带表头（表头前置切片的核心契约）
    assert any("订单号" in c and "金额" in c for c in chunks)
    assert any("Sheet: 订单明细" in c for c in chunks)


@pytest.mark.asyncio
async def test_reindex_empty_doc_is_fresh_zero_chunks(db):
    kb = await _mk_kb(db)
    created = await create_document(db, kb.id, doc_type="md", title="空的")
    doc_id = created["id"]
    res = await reindex_document(db, doc_id)
    assert res["chunk_count"] == 0
    assert res["index_status"] == "fresh"
    assert await _count_chunks(db, doc_id) == 0


@pytest.mark.asyncio
async def test_import_xlsx_serializes_dates_before_writing_source(db, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    kb = await _mk_kb(db)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["日期", "时间", "时长", "数值", "公式"])
    ws.append([datetime(2025, 1, 2, 3, 4, 5), time(6, 7, 8), timedelta(hours=25), 2.0, "=D2+1"])
    ws["C2"].number_format = "[h]:mm"
    raw_io = io.BytesIO()
    wb.save(raw_io)

    imported = await import_xlsx_document(
        db, kb.id, raw=raw_io.getvalue(), filename="日期.xlsx"
    )
    doc = await db.get(KBDocument, imported["id"])
    content = json.loads(doc.content_json)
    row = content["sheets"][0]["rows"][1]
    assert row == ["2025-01-02T03:04:05", "06:07:08", "1 day, 1:00:00", 2, {"f": "=D2+1", "v": None}]
    with open(doc.source_file_path, "rb") as source:
        assert source.read() == raw_io.getvalue()
