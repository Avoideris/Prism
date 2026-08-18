"""知识库 API：KB CRUD + 文档上传切片向量化 + 语义检索。"""
import json
import os
import secrets

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import NotFoundError
from app.core.paths import safe_filename, safe_join
from app.database import get_db
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.models.system import User
from app.services.embedding import chunk_text, embed_texts
from app.services.knowledge import search_kb

router = APIRouter(prefix="/knowledge", tags=["知识库"])


# ==================== 知识库 CRUD ====================
class KBCreate(BaseModel):
    name: str
    description: str | None = None
    embedding_model: str = "local-hash"


@router.get("/bases")
async def list_bases(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """知识库列表（含文档数、切片数）。"""
    result = await db.execute(select(KnowledgeBase).order_by(KnowledgeBase.id.desc()))
    bases = result.scalars().all()
    out = []
    for kb in bases:
        doc_count = await db.scalar(
            select(func.count(KBDocument.id)).where(KBDocument.kb_id == kb.id)
        )
        chunk_count = await db.scalar(
            select(func.count(KBChunk.id)).where(KBChunk.kb_id == kb.id)
        )
        out.append(
            {
                "id": kb.id,
                "name": kb.name,
                "description": kb.description,
                "embedding_model": kb.embedding_model,
                "doc_count": doc_count or 0,
                "chunk_count": chunk_count or 0,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/bases")
async def create_base(
    payload: KBCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    kb = KnowledgeBase(
        name=payload.name,
        description=payload.description,
        embedding_model=payload.embedding_model,
    )
    db.add(kb)
    await db.flush()
    await db.refresh(kb)
    return {"code": 200, "message": "已创建", "data": {"id": kb.id, "name": kb.name}}


@router.delete("/bases/{kb_id}")
async def delete_base(
    kb_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    await db.delete(kb)
    return {"code": 200, "message": "已删除", "data": {"id": kb_id}}


# ==================== 文档 ====================
@router.get("/bases/{kb_id}/documents")
async def list_documents(
    kb_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(KBDocument).where(KBDocument.kb_id == kb_id).order_by(KBDocument.id.desc())
    )
    docs = result.scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": d.id,
                "filename": d.filename,
                "status": d.status,
                "chunk_count": d.chunk_count,
                "created_at": d.created_at.isoformat() if d.created_at else None,
            }
            for d in docs
        ],
    }


@router.post("/bases/{kb_id}/documents")
async def upload_document(
    kb_id: int,
    file: UploadFile = File(...),
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """上传文档 → 保存 → 切片 → 向量化 → 入库。"""
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    raw = await file.read()
    # 文件名来自客户端：先压成纯文件名（防 ../ 穿越），解析与落盘都用它
    display_name = safe_filename(file.filename, fallback="document")
    # 解析文档：PDF→pypdf、DOCX→python-docx、纯文本→UTF-8（探测式降级）
    from app.services.docparser import extract_text

    text, parse_info = extract_text(raw, display_name, file.content_type)

    # 保存文件
    kb_dir = os.path.join(settings.UPLOAD_DIR, "kb", str(kb_id))
    os.makedirs(kb_dir, exist_ok=True)
    # 随机前缀：同名文档重复上传不会互相覆盖（覆盖后先上传那条记录的切片与原文就对不上了）
    file_path = safe_join(kb_dir, f"doc_{secrets.token_hex(4)}_{display_name}")
    with open(file_path, "wb") as f:
        f.write(raw)

    doc = KBDocument(
        kb_id=kb_id, filename=display_name, file_path=file_path, status="processing"
    )
    db.add(doc)
    await db.flush()
    await db.refresh(doc)

    # 切片 + 向量化
    chunks = chunk_text(text)
    vectors = embed_texts(chunks, model=kb.embedding_model)
    for seq, (chunk, vec) in enumerate(zip(chunks, vectors)):
        db.add(
            KBChunk(
                kb_id=kb_id,
                doc_id=doc.id,
                seq=seq,
                content=chunk,
                embedding=json.dumps(vec),
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "done"
    await db.flush()

    return {
        "code": 200,
        "message": "上传并向量化完成",
        "data": {
            "id": doc.id,
            "chunk_count": len(chunks),
            "parser": parse_info.get("used_parser"),
            "notes": parse_info.get("notes"),
        },
    }


@router.delete("/documents/{doc_id}")
async def delete_document(
    doc_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc_id))
    await db.delete(doc)
    return {"code": 200, "message": "已删除", "data": {"id": doc_id}}


# ==================== 语义检索 ====================
class SearchIn(BaseModel):
    query: str
    top_k: int = 5


@router.post("/bases/{kb_id}/search")
async def search(
    kb_id: int,
    payload: SearchIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """语义检索：对查询向量化，与库内切片算余弦相似度，返回 top_k。"""
    data = await search_kb(db, kb_id, payload.query, top_k=payload.top_k)
    return {"code": 200, "message": "success", "data": data}
