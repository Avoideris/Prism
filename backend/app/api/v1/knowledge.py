"""知识库 API：KB CRUD + 文档上传切片向量化 + 语义检索 + 重新向量化。

向量化通道由知识库自己决定（§3.2）：不绑配置 = 内置 local-hash（256 维离线），
绑一条 §3.1 的大模型配置 = 用它库里的 base_url + api_key 调 OpenAI 兼容 embeddings。
换通道必然换向量空间，所以这里每个写入口都要回 `index`（索引健康度）——
让"该重新向量化了"这件事永远是显式的，而不是等用户发现搜不到东西。
"""
import json
import os
import secrets

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, read_upload_limited
from app.database import get_db
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.models.system import User
from app.services.embedding import EmbeddingError, chunk_text, embed_batch
from app.services.rerank import resolve_rerank_provider
from app.services.knowledge import (
    get_document_content,
    index_groups,
    kb_index_health,
    resolve_kb_provider,
    revectorize_kb,
    search_kb,
    update_document_content,
)

router = APIRouter(prefix="/knowledge", tags=["知识库"])


# ==================== 知识库 CRUD ====================
class KBCreate(BaseModel):
    name: str
    description: str | None = None
    embedding_model: str = "local-hash"
    # 绑定哪条大模型配置来做向量化；None = 内置 local-hash
    embedding_llm_config_id: int | None = None


class KBUpdate(BaseModel):
    """全字段可选（PATCH 语义，靠 exclude_unset 区分"没传"与"显式清空"）。"""

    name: str | None = None
    description: str | None = None
    embedding_model: str | None = None
    embedding_llm_config_id: int | None = None


class DocumentContentUpdate(BaseModel):
    content: str
    filename: str | None = None

async def _validate_provider(db: AsyncSession, kb: KnowledgeBase) -> str:
    """校验这个知识库的向量化通道能不能用，返回来源标签。

    直接复用检索侧的 `resolve_kb_provider`，保证"能存进去"和"能搜出来"是同一套判据 ——
    否则会出现界面上保存成功、一检索才报错的错位。
    """
    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        raise BadRequestError(str(exc)) from exc
    return provider.label


@router.get("/bases")
async def list_bases(
    _: User = Depends(require_permission("kb:manage")), db: AsyncSession = Depends(get_db)
):
    """知识库列表（含文档数、切片数、向量化来源与索引健康度）。"""
    result = await db.execute(select(KnowledgeBase).order_by(KnowledgeBase.id.desc()))
    bases = result.scalars().all()
    # 一条 GROUP BY 取全部库的切片来源分布，避免每个库一次聚合查询
    groups = await index_groups(db, [kb.id for kb in bases])
    out = []
    for kb in bases:
        doc_count = await db.scalar(
            select(func.count(KBDocument.id)).where(KBDocument.kb_id == kb.id)
        )
        chunk_count = await db.scalar(
            select(func.count(KBChunk.id)).where(KBChunk.kb_id == kb.id)
        )
        health = await kb_index_health(db, kb, groups.get(kb.id, []))
        out.append(
            {
                "id": kb.id,
                "name": kb.name,
                "description": kb.description,
                "embedding_model": kb.embedding_model,
                "embedding_llm_config_id": kb.embedding_llm_config_id,
                "embedding_dim": kb.embedding_dim,
                "doc_count": doc_count or 0,
                "chunk_count": chunk_count or 0,
                "index": health,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/bases")
async def create_base(
    payload: KBCreate,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    kb = KnowledgeBase(
        name=payload.name,
        description=payload.description,
        embedding_model=payload.embedding_model,
        embedding_llm_config_id=payload.embedding_llm_config_id,
    )
    # 先校验再入库：绑了一条用不了的配置就直接 400，别建出一个注定无法向量化的库
    provider_label = await _validate_provider(db, kb)
    db.add(kb)
    await db.flush()
    await db.refresh(kb)
    return {
        "code": 200,
        "message": "已创建",
        "data": {"id": kb.id, "name": kb.name, "provider": provider_label},
    }


@router.patch("/bases/{kb_id}")
async def update_base(
    kb_id: int,
    payload: KBUpdate,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """编辑知识库（§7.2 要求可编辑）。改了向量化通道会回 needs_revectorize=true。"""
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    data = payload.model_dump(exclude_unset=True)
    for field in ("name", "description", "embedding_model", "embedding_llm_config_id"):
        if field in data:
            setattr(kb, field, data[field])
    if not (kb.name or "").strip():
        raise BadRequestError("知识库名称不能为空")

    provider_label = await _validate_provider(db, kb)
    await db.flush()
    # 健康度按**改完之后**的通道算：这才是"这次改动让多少切片失效"的真实答案
    health = await kb_index_health(db, kb)
    return {
        "code": 200,
        "message": "已保存",
        "data": {
            "id": kb.id,
            "provider": provider_label,
            "needs_revectorize": health["needs_revectorize"],
            "index": health,
        },
    }


@router.delete("/bases/{kb_id}")
async def delete_base(
    kb_id: int,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    # 切片必须显式删：KBChunk 只有 DB 级 ondelete=CASCADE，而 SQLite 默认不开
    # foreign_keys 约束，ORM 侧它也没挂 relationship —— 光 delete(kb) 会把切片留在库里。
    # 留下来不是"占点空间"这么轻：SQLite 会复用被删的 id，下次新建的知识库拿到同一个
    # kb_id 就凭空继承了这批来源不明的向量，正是本轮要防的静默零命中。
    await db.execute(delete(KBChunk).where(KBChunk.kb_id == kb_id))
    await db.delete(kb)
    return {"code": 200, "message": "已删除", "data": {"id": kb_id}}


@router.post("/bases/{kb_id}/revectorize")
async def revectorize(
    kb_id: int,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """用当前向量化通道重算整库向量（换模型后的唯一补救手段）。

    all-or-nothing 在服务层保证：算不完就整批不落库，绝不留半迁移索引。
    """
    try:
        stats = await revectorize_kb(db, kb_id)
    except EmbeddingError as exc:
        raise BadRequestError(f"重新向量化失败，索引未改动：{exc}") from exc
    kb = await db.get(KnowledgeBase, kb_id)
    health = await kb_index_health(db, kb)
    return {
        "code": 200,
        "message": f"已重新向量化 {stats['chunk_count']} 条切片",
        "data": {**stats, "index": health},
    }


# ==================== 文档 ====================
@router.get("/bases/{kb_id}/documents")
async def list_documents(
    kb_id: int,
    _: User = Depends(require_permission("kb:manage")),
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
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """上传文档 → 保存 → 切片 → 向量化 → 入库。"""
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        # 通道本身不可用：文件都不用落盘，直接把原因告诉用户
        raise BadRequestError(f"该知识库的向量化通道不可用：{exc}") from exc

    try:
        raw = await read_upload_limited(
            file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        )
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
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
    try:
        vectors = embed_batch(provider, chunks)
    except EmbeddingError as exc:
        # 向量化失败必须留下 failed 记录：get_db 只在无异常时提交，所以这里先自己
        # commit 再抛，否则整个请求回滚、库里连"这份文档传过且失败了"都查不到，
        # 用户只会看到一次报错和一个空知识库。原文已落盘，之后可靠重新向量化补回。
        doc.status = "failed"
        await db.commit()
        raise BadRequestError(f"向量化失败（文档已记为失败，可修好配置后重新向量化）：{exc}") from exc

    dim = len(vectors[0]) if vectors else None
    for seq, (chunk, vec) in enumerate(zip(chunks, vectors)):
        db.add(
            KBChunk(
                kb_id=kb_id,
                doc_id=doc.id,
                seq=seq,
                content=chunk,
                embedding=json.dumps(vec),
                # 按切片记来源：换模型后就是靠这两列认出"哪些切片还是旧向量空间的"
                embedding_model=provider.tag,
                embedding_dim=dim,
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "done"
    if dim and kb.embedding_dim != dim:
        # 首次向量化写入维度基线；与库里旧维度不同则由下面的 index 健康度报半迁移
        kb.embedding_dim = dim
    await db.flush()

    health = await kb_index_health(db, kb)
    return {
        "code": 200,
        "message": "上传并向量化完成",
        "data": {
            "id": doc.id,
            "chunk_count": len(chunks),
            "parser": parse_info.get("used_parser"),
            "notes": parse_info.get("notes"),
            "provider": provider.label,
            "index": health,
        },
    }

@router.get("/bases/{kb_id}/documents/{doc_id}")
async def get_document(
    kb_id: int,
    doc_id: int,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """查看文档正文：优先磁盘原文，没有文件再按切片 seq 拼接。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc or doc.kb_id != kb_id:
        raise NotFoundError("文档不存在")
    data = await get_document_content(db, doc_id)
    return {"code": 200, "message": "success", "data": data}


@router.patch("/bases/{kb_id}/documents/{doc_id}")
async def patch_document(
    kb_id: int,
    doc_id: int,
    payload: DocumentContentUpdate,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """用新正文重切并重向量化。PDF/DOCX 不覆盖原二进制。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc or doc.kb_id != kb_id:
        raise NotFoundError("文档不存在")
    name = (payload.filename or "").strip()
    if name:
        doc.filename = safe_filename(name, fallback=doc.filename)
    data = await update_document_content(db, doc_id, payload.content)
    kb = await db.get(KnowledgeBase, kb_id)
    data["index"] = await kb_index_health(db, kb) if kb else None
    return {"code": 200, "message": "已保存并重新向量化", "data": data}


@router.delete("/documents/{doc_id}")
async def delete_document(
    doc_id: int,
    _: User = Depends(require_permission("kb:manage")),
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
    # semantic=纯语义（余弦）；fulltext=纯 BM25（不依赖向量通道）；hybrid=双路召回 + RRF 融合
    mode: str = "hybrid"
    min_score: float = Field(default=0.0, ge=0, le=1)  # 只作用于余弦；BM25 无量纲不适用


@router.post("/bases/{kb_id}/search")
async def search(
    kb_id: int,
    payload: SearchIn,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """知识库检索：semantic / fulltext / hybrid 三模式，默认混合（双路召回 + RRF 融合）。"""
    try:
        res = await search_kb(
            db,
            kb_id,
            payload.query,
            top_k=payload.top_k,
            min_score=payload.min_score,
            mode=payload.mode,
            rerank_provider=resolve_rerank_provider(),
        )
    except EmbeddingError as exc:
        # 维度不一致/远端不可用都在这里收口：回 400 带可读原因，
        # 不能回 200 + 空数组 —— 那会被当成"知识库里没这内容"。
        raise BadRequestError(str(exc)) from exc
    return {
        "code": 200,
        "message": "success",
        "data": res.hits,
        "meta": {
            "provider": res.provider_label,
            "query_dim": res.query_dim,
            "scanned": res.scanned,
            "stale_count": res.stale_count,
            "warning": res.warning,
            "mode": res.mode,
            "kb_name": res.kb_name,
            "rerank_applied": res.rerank_applied,
        },
    }
