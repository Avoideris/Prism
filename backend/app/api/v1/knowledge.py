"""知识库 API：KB CRUD + 文档上传切片向量化 + 语义检索 + 重新向量化。

向量化通道由知识库自己决定（§3.2）：不绑配置 = 内置 local-hash（256 维离线），
绑一条 §3.1 的大模型配置 = 用它库里的 base_url + api_key 调 OpenAI 兼容 embeddings。
换通道必然换向量空间，所以这里每个写入口都要回 `index`（索引健康度）——
让"该重新向量化了"这件事永远是显式的，而不是等用户发现搜不到东西。
"""
import json
import os
import re
import secrets
from typing import Any

from fastapi import APIRouter, Depends, File, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.pagination import PageParams, page_params, page_payload, paginate
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, copy_upload_limited, read_upload_limited
from app.database import get_db
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.models.system import User
from app.services.embedding import EmbeddingError, chunk_text, embed_batch
from app.services.rerank import resolve_rerank_provider
from app.services.knowledge import (
    create_document,
    export_document_docx,
    export_document_xlsx,
    get_document_authoring,
    get_document_content,
    import_docx_document,
    import_xlsx_document,
    index_groups,
    kb_index_health,
    reindex_document,
    resolve_kb_provider,
    revectorize_kb,
    save_document_content_json,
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


class DocumentCreateIn(BaseModel):
    doc_type: str  # md / docx / xlsx
    title: str | None = None


class ContentJsonUpdate(BaseModel):
    content_json: Any
    base_version: int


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
    # 切片必须显式删：KBChunk 只有 DB 级 ondelete=CASCADE，SQLite 默认不开 FK 约束、ORM 侧也没挂 relationship，光 delete(kb) 会把切片留在库里。
    # SQLite 复用被删 id，下次新建的库拿到同一 kb_id 会凭空继承这批来源不明的向量（静默零命中）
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
def _storage_filename(display_name: str) -> str:
    """Keep disk paths short; the original name remains in KBDocument.filename."""
    ext = os.path.splitext(display_name)[1].lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,16}", ext):
        ext = ""
    return f"doc_{secrets.token_hex(8)}{ext}"


@router.get("/bases/{kb_id}/documents")
async def list_documents(
    kb_id: int,
    params: PageParams = Depends(page_params),
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(KBDocument).where(KBDocument.kb_id == kb_id).order_by(KBDocument.id.desc())
    docs, total = await paginate(db, stmt, params)
    return {
        "code": 200,
        "message": "success",
        "data": page_payload([
            {
                "id": d.id,
                "filename": d.filename,
                "status": d.status,
                "ingest_error": d.ingest_error,
                "chunk_count": d.chunk_count,
                "doc_type": d.doc_type,
                "editor_kind": d.editor_kind,
                "index_status": d.index_status,
                "source": d.source,
                "created_at": d.created_at.isoformat() if d.created_at else None,
            }
            for d in docs
        ], total, params),
    }


@router.post("/bases/{kb_id}/documents")
async def upload_document(
    kb_id: int,
    file: UploadFile = File(...),
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """Stage the complete upload before returning; indexing runs in the worker."""
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    from app.services.docarchive import detect_doc_type

    display_name = safe_filename(file.filename, fallback="document")
    kb_dir = os.path.join(settings.UPLOAD_DIR, "kb", str(kb_id))
    os.makedirs(kb_dir, exist_ok=True)
    file_path = safe_join(kb_dir, _storage_filename(display_name))
    try:
        await copy_upload_limited(file, file_path, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc

    committed = False
    try:
        doc = KBDocument(
            kb_id=kb_id,
            filename=display_name,
            file_path=file_path,
            source_file_path=file_path,
            doc_type=detect_doc_type(display_name),
            source="upload",
            status="pending",
        )
        db.add(doc)
        await db.flush()
        await db.commit()
        committed = True
    finally:
        if not committed:
            await db.rollback()
            try:
                os.remove(file_path)
            except FileNotFoundError:
                pass
    return {
        "code": 200,
        "message": "文件已接收，等待后台处理",
        "data": {"id": doc.id, "status": "pending"},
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


# ==================== 在线创作与编辑（content_json / 导入导出） ====================
@router.post("/bases/{kb_id}/documents/new")
async def create_authoring_document(
    kb_id: int,
    payload: DocumentCreateIn,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """在线新建空文档（md / docx / xlsx）。返回 id，前端随即打开对应编辑器。"""
    data = await create_document(db, kb_id, doc_type=payload.doc_type, title=payload.title or "")
    return {"code": 200, "message": "已创建", "data": data}


@router.get("/documents/{doc_id}/content")
async def get_authoring_content(
    doc_id: int,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """读结构化正文（编辑器用）：content_json / content_version / index_status。"""
    data = await get_document_authoring(db, doc_id)
    return {"code": 200, "message": "success", "data": data}


@router.patch("/documents/{doc_id}/content")
async def patch_authoring_content(
    doc_id: int,
    payload: ContentJsonUpdate,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """保存结构化正文（乐观锁）。base_version 不匹配 → 409；只置 index_status=stale，不重向量化。"""
    data = await save_document_content_json(
        db, doc_id, content_json=payload.content_json, base_version=payload.base_version
    )
    return {"code": 200, "message": "已保存（索引待更新）", "data": data}


@router.post("/documents/{doc_id}/reindex")
async def reindex_authoring_document(
    doc_id: int,
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """从 content_json 派生文本 → 结构化切片 → 重向量化。幂等。"""
    data = await reindex_document(db, doc_id)
    kb = await db.get(KnowledgeBase, data["kb_id"])
    data["index"] = await kb_index_health(db, kb) if kb else None
    return {"code": 200, "message": "已重新向量化", "data": data}


@router.post("/bases/{kb_id}/documents/import-docx")
async def import_docx(
    kb_id: int,
    file: UploadFile = File(...),
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """上传 .docx → 后端 python-docx 解析成 content_json → 建可编辑文档 → 立即切片。

    与普通上传不同：这条产出结构化正文可在线编辑。notes 诚实告知丢失的高级排版
    （页眉页脚/图片/批注/修订/分栏等）。
    """
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    name = (file.filename or "").lower()
    if not name.endswith(".docx"):
        raise BadRequestError("只支持 .docx（旧版 .doc 请先用 Word 另存为 .docx）")
    try:
        raw = await read_upload_limited(file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
    data = await import_docx_document(db, kb_id, raw=raw, filename=file.filename or "document.docx")
    # 建完立刻切片 + 向量化，让它马上可检索（失败不阻断：文档已建，可手动重索引）
    try:
        idx = await reindex_document(db, data["id"])
        data["chunk_count"] = idx.get("chunk_count")
        data["index_status"] = idx.get("index_status")
    except BadRequestError as exc:
        data["index_note"] = f"已导入但索引未完成：{exc}"
    await db.flush()
    return {"code": 200, "message": "已导入 Word 文档", "data": data}


@router.post("/bases/{kb_id}/documents/import-xlsx")
async def import_xlsx(
    kb_id: int,
    file: UploadFile = File(...),
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """上传 .xlsx → 后端 openpyxl 解析成 content_json → 建可编辑表格 → 立即切片。

    与普通上传不同：这条产出结构化正文（{sheets:[{name,rows}]}）可用 Univer 在线
    编辑。公式格保留 {f,v}。图表/透视表/条件格式/样式不在保真范围。
    """
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    name = (file.filename or "").lower()
    if not name.endswith(".xlsx"):
        raise BadRequestError("只支持 .xlsx（旧版 .xls 请先用 Excel 另存为 .xlsx）")
    try:
        raw = await read_upload_limited(file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc
    data = await import_xlsx_document(db, kb_id, raw=raw, filename=file.filename or "document.xlsx")
    try:
        idx = await reindex_document(db, data["id"])
        data["chunk_count"] = idx.get("chunk_count")
        data["index_status"] = idx.get("index_status")
    except BadRequestError as exc:
        data["index_note"] = f"已导入但索引未完成：{exc}"
    await db.flush()
    return {"code": 200, "message": "已导入 Excel 表格", "data": data}



@router.get("/documents/{doc_id}/export")
async def export_document(
    doc_id: int,
    format: str = "docx",
    _: User = Depends(require_permission("kb:manage")),
    db: AsyncSession = Depends(get_db),
):
    """导出文档。format=docx（content_json → .docx）或 format=xlsx（→ .xlsx）。"""
    from urllib.parse import quote

    if format == "docx":
        data, out_name = await export_document_docx(db, doc_id)
        media_type = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
    elif format == "xlsx":
        data, out_name = await export_document_xlsx(db, doc_id)
        media_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    else:
        raise BadRequestError("当前仅支持 format=docx 或 format=xlsx")
    # 文件名含中文：用 RFC 5987 的 filename* 以免被 header 编码截断
    disposition = f"attachment; filename*=UTF-8''{quote(out_name)}"
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )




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
        # 维度不一致/远端不可用都在这里收口：回 400 带可读原因，不能回 200 + 空数组（会被当成"库里没这内容"）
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
