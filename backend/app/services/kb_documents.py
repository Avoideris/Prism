"""Knowledge-base document editing, authoring, reindexing, and file I/O."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.ai import KBChunk, KBDocument, KnowledgeBase
from app.services.embedding import EmbeddingError, chunk_text, embed_batch


def _legacy_embed_batch(provider: Any, texts: list[str]) -> list[list[float]]:
    from app.services.knowledge import embed_batch as current_embed_batch

    return current_embed_batch(provider, texts)


def _legacy_persist_edited_text(doc: KBDocument, text: str) -> None:
    from app.services.knowledge import _persist_edited_text as current_persist_edited_text

    current_persist_edited_text(doc, text)

def _reslice_document(doc: KBDocument) -> list[str]:
    """从磁盘原文重新解析并切片。文件不在了就返回空列表（不阻断整库重算）。"""
    return chunk_text(_extract_document_text(doc))


_TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".csv", ".json", ".yml", ".yaml",
    ".log", ".xml", ".html", ".htm",
}


def _extract_document_text(doc: KBDocument) -> str:
    """从磁盘原文提取纯文本。文件不在或解析失败返回空串（不抛）。

    解析用 ``file_path`` 后缀而非展示名：编辑 PDF/DOCX 后 sidecar 是 ``.txt``，按展示名走 pypdf 会解错。
    """
    import os

    from app.services.docparser import extract_text

    if not doc.file_path or not os.path.isfile(doc.file_path):
        return ""
    try:
        with open(doc.file_path, "rb") as f:
            raw = f.read()
        parse_name = os.path.basename(doc.file_path) or doc.filename
        text, _ = extract_text(raw, parse_name, None)
    except Exception:  # noqa: BLE001  查看/重切都不该因单文件解析失败而整请求炸掉
        return ""
    return text or ""


def _is_plain_text_filename(name: str) -> bool:
    import os

    ext = os.path.splitext(name or "")[1].lower()
    if not ext:
        return True
    return ext in _TEXT_SUFFIXES


async def _join_chunk_text(db: AsyncSession, doc_id: int) -> str:
    rows = (
        await db.execute(
            select(KBChunk.content).where(KBChunk.doc_id == doc_id).order_by(KBChunk.seq)
        )
    ).scalars().all()
    return "\n".join(c for c in rows if c)


async def get_document_content(db: AsyncSession, doc_id: int) -> dict[str, Any]:
    """查看文档正文：优先磁盘原文（无 overlap），没有文件再按 seq 拼接切片。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    text = _extract_document_text(doc)
    source = "file"
    if not text.strip():
        text = await _join_chunk_text(db, doc.id)
        source = "chunks" if text.strip() else "empty"
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "content": text,
        "source": source,
    }


def _persist_edited_text(doc: KBDocument, text: str) -> None:
    """把编辑后的纯文本落到磁盘，好让重新向量化能从原文补回。

    PDF/DOCX 不能 round-trip：改写成同目录 sidecar `.txt` 并把 `file_path` 指过去，filename 仍显示原名。
    """
    import os

    payload = text.encode("utf-8")
    path = doc.file_path or ""
    directory = os.path.dirname(path) if path else ""
    if not directory:
        from app.config import settings

        directory = os.path.join(settings.UPLOAD_DIR, "kb", str(doc.kb_id))
    os.makedirs(directory, exist_ok=True)
    if path and os.path.isfile(path) and _is_plain_text_filename(os.path.basename(path)):
        with open(path, "wb") as f:
            f.write(payload)
        return
    sidecar = os.path.join(directory, f"doc_{doc.id}_edited.txt")
    with open(sidecar, "wb") as f:
        f.write(payload)
    doc.file_path = sidecar


async def update_document_content(
    db: AsyncSession, doc_id: int, content: str
) -> dict[str, Any]:
    """用新正文重切并重向量化。先算完全部向量再换切片，失败不留半迁移。"""
    from app.services.knowledge import resolve_kb_provider
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    text = (content or "").strip()
    if not text:
        raise BadRequestError("文档内容不能为空")
    kb = await db.get(KnowledgeBase, doc.kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        raise BadRequestError(f"该知识库的向量化通道不可用：{exc}") from exc

    chunks = chunk_text(text)
    if not chunks:
        raise BadRequestError("文档内容不能为空")
    try:
        vectors = await asyncio.to_thread(_legacy_embed_batch, provider, chunks)
    except EmbeddingError as exc:
        raise BadRequestError(f"向量化失败（原文未改）：{exc}") from exc

    # 先落盘：写文件失败时切片还没动；向量已算完，换切片不会半迁移。
    _legacy_persist_edited_text(doc, text)

    await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc.id))
    dim = len(vectors[0]) if vectors else None
    for seq, (chunk, vec) in enumerate(zip(chunks, vectors)):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=chunk,
                embedding=json.dumps(vec),
                embedding_model=provider.tag,
                embedding_dim=dim,
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "done"
    if dim and kb.embedding_dim != dim:
        kb.embedding_dim = dim
    await db.flush()
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "provider": provider.label,
        "dim": dim,
    }


# ==================== 在线创作：content_json 读写 + reindex ====================
def _default_content_json(doc_type: str) -> dict:
    """三种编辑器各自的空文档骨架。前端拿到后直接喂给编辑器即可。"""
    if doc_type == "xlsx":
        # Univer workbook：一张空表。docarchive._chunk_workbook 认 sheets[].rows。
        return {"sheets": [{"name": "Sheet1", "rows": []}]}
    # md / docx 共用 ProseMirror doc（editor_kind=tiptap）。
    return {"type": "doc", "content": []}


async def create_document(
    db: AsyncSession, kb_id: int, *, doc_type: str, title: str
) -> dict[str, Any]:
    """在线新建一篇空文档（不落盘、不切片，等首次保存 reindex 才进检索）。"""
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    if doc_type not in ("md", "docx", "xlsx"):
        raise BadRequestError("文档类型只能是 md / docx / xlsx")
    name = (title or "").strip() or {"md": "未命名文档", "docx": "未命名文档", "xlsx": "未命名表格"}[doc_type]
    doc = KBDocument(
        kb_id=kb_id,
        filename=name,
        file_path="",
        source_file_path=None,
        doc_type=doc_type,
        source="created",
        editor_kind="tiptap",
        content_json=json.dumps(_default_content_json(doc_type), ensure_ascii=False),
        content_version=0,
        index_status="stale",  # 空文档还没切片，诚实标 stale
        status="pending",
        chunk_count=0,
    )
    db.add(doc)
    await db.flush()
    await db.refresh(doc)
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "doc_type": doc.doc_type,
        "editor_kind": doc.editor_kind,
        "content_version": doc.content_version,
        "index_status": doc.index_status,
    }


async def import_docx_document(
    db: AsyncSession, kb_id: int, *, raw: bytes, filename: str
) -> dict[str, Any]:
    """上传 .docx → python-docx 解析成 PM JSON → 建文档（editor_kind=tiptap）。

    与 upload_document 的区别：那条走纯文本切片（检索导向）；这条把 .docx 翻成
    结构化 content_json 以便在线编辑。原始二进制仍落盘到 source_file_path（一次
    写入永不改写），切片走 reindex（这里只建文档不切片，由调用方随后 reindex）。
    """
    import os
    import secrets

    from app.config import settings
    from app.core.paths import safe_filename, safe_join
    from app.services import docx_convert

    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    display_name = safe_filename(filename, fallback="document.docx")
    try:
        pm_doc, info = docx_convert.docx_to_pm(raw)
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(f"Word 文档解析失败：{exc}") from exc

    # 原始 .docx 落盘：日后要还原真实原件只能靠它（编辑后的 content_json 是另一份）
    kb_dir = os.path.join(settings.UPLOAD_DIR, "kb", str(kb_id))
    os.makedirs(kb_dir, exist_ok=True)
    file_path = safe_join(kb_dir, f"doc_{secrets.token_hex(4)}_{display_name}")
    with open(file_path, "wb") as f:
        f.write(raw)

    doc = KBDocument(
        kb_id=kb_id,
        filename=display_name,
        file_path="",  # 编辑真相源是 content_json，不走磁盘原文
        source_file_path=file_path,
        doc_type="docx",
        source="upload",
        editor_kind="tiptap",
        content_json=json.dumps(pm_doc, ensure_ascii=False),
        content_version=0,
        index_status="stale",  # 还没切片
        status="pending",
        chunk_count=0,
    )
    db.add(doc)
    await db.flush()
    await db.refresh(doc)
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "doc_type": doc.doc_type,
        "editor_kind": doc.editor_kind,
        "content_version": doc.content_version,
        "index_status": doc.index_status,
        "notes": info.get("notes"),
    }


async def import_xlsx_document(
    db: AsyncSession, kb_id: int, *, raw: bytes, filename: str
) -> dict[str, Any]:
    """上传 .xlsx → openpyxl 读成 content_json（{sheets:[{name,rows}]}）→ 建可编辑表格。

    与 upload_document 的区别：那条走纯文本切片；这条把 .xlsx 翻成结构化
    content_json 以便 Univer 在线编辑。公式单元格保留 {f,v}（公式串 + 缓存值），
    与 docarchive.cell_text 的三形态口径一致。原始 .xlsx 落盘 source_file_path。
    """
    import os
    import secrets

    from app.config import settings
    from app.core.paths import safe_filename, safe_join

    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    display_name = safe_filename(filename, fallback="document.xlsx")
    try:
        content_json, notes = _xlsx_to_workbook_json(raw)
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(f"Excel 文档解析失败：{exc}") from exc

    content_text = json.dumps(content_json, ensure_ascii=False)
    kb_dir = os.path.join(settings.UPLOAD_DIR, "kb", str(kb_id))
    os.makedirs(kb_dir, exist_ok=True)
    file_path = safe_join(kb_dir, f"doc_{secrets.token_hex(4)}_{display_name}")
    with open(file_path, "wb") as f:
        f.write(raw)

    doc = KBDocument(
        kb_id=kb_id,
        filename=display_name,
        file_path="",
        source_file_path=file_path,
        doc_type="xlsx",
        source="upload",
        editor_kind="univer",
        content_json=content_text,
        content_version=0,
        index_status="stale",
        status="pending",
        chunk_count=0,
    )
    db.add(doc)
    await db.flush()
    await db.refresh(doc)
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "doc_type": doc.doc_type,
        "editor_kind": doc.editor_kind,
        "content_version": doc.content_version,
        "index_status": doc.index_status,
        "notes": notes,
    }


def _xlsx_to_workbook_json(raw: bytes) -> tuple[dict, str | None]:
    """.xlsx 二进制 → {sheets:[{name,rows}]}。公式格保留 {f,v}；读两遍工作簿
    （一遍取公式串、一遍 data_only 取缓存值）合并。返回 (content_json, notes)。"""
    import io

    import openpyxl

    notes_bits: list[str] = []
    wb_f = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
    wb_v = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    sheets: list[dict] = []
    for ws_f in wb_f.worksheets:
        ws_v = wb_v[ws_f.title]
        rows_f = list(ws_f.iter_rows(values_only=True))
        rows_v = list(ws_v.iter_rows(values_only=True))
        rows: list[list] = []
        for r, row_f in enumerate(rows_f):
            row_v = rows_v[r] if r < len(rows_v) else ()
            out_row: list = []
            for c, cell_f in enumerate(row_f):
                cached = row_v[c] if c < len(row_v) else None
                out_row.append(_xlsx_cell_to_json(cell_f, cached))
            rows.append(out_row)
        sheets.append({"name": ws_f.title, "rows": _trim_trailing_empty(rows)})
    wb_f.close()
    wb_v.close()
    if not sheets:
        sheets = [{"name": "Sheet1", "rows": []}]
    return {"sheets": sheets}, ("；".join(notes_bits) or None)


def _xlsx_cell_to_json(formula_val: Any, cached_val: Any) -> Any:
    """单格 → content_json 形态。公式串以 '=' 开头 → {f,v}；否则标量 / None。"""
    is_formula = isinstance(formula_val, str) and formula_val.startswith("=")
    if is_formula:
        return {"f": formula_val, "v": _norm_xlsx_scalar(cached_val)}
    v = formula_val
    if v is None:
        return None
    return _norm_xlsx_scalar(v)


def _norm_xlsx_scalar(v: Any) -> Any:
    """整数型浮点去掉 .0；日期时间改为 ISO 文本。"""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, timedelta):
        return str(v)
    if isinstance(v, (date, datetime, time)):
        return v.isoformat()
    return v


def _trim_trailing_empty(rows: list[list]) -> list[list]:
    """裁掉尾部整行为空（与 docarchive._trim_rows 同口径）。"""
    out = list(rows)
    while out and all(c is None or c == "" for c in out[-1]):
        out.pop()
    return out


async def export_document_xlsx(db: AsyncSession, doc_id: int) -> tuple[bytes, str]:
    """文档 content_json（{sheets:[{name,rows}]}）→ .xlsx 二进制 + 导出文件名。

    只认结构化真相源；公式格 {f,v} 写回公式串（Excel 打开自动重算）。
    """
    import io

    import openpyxl

    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    if doc.doc_type != "xlsx":
        raise BadRequestError("该文档不是表格，无法导出为 Excel")
    if not doc.content_json:
        raise BadRequestError("该文档没有结构化正文，暂不支持导出为 Excel")
    try:
        content_json = json.loads(doc.content_json)
    except (ValueError, TypeError) as exc:
        raise BadRequestError(f"文档正文解析失败：{exc}") from exc

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    sheets = content_json.get("sheets") or [{"name": "Sheet1", "rows": []}]
    for sheet in sheets:
        if not isinstance(sheet, dict):
            continue
        ws = wb.create_sheet(title=(str(sheet.get("name") or "Sheet"))[:31])
        for row in sheet.get("rows") or []:
            if not isinstance(row, (list, tuple)):
                row = [row]
            ws.append([_json_cell_to_xlsx(c) for c in row])
    if not wb.worksheets:
        wb.create_sheet(title="Sheet1")
    buf = io.BytesIO()
    wb.save(buf)
    base = (doc.filename or "document").rsplit(".", 1)[0]
    return buf.getvalue(), f"{base}.xlsx"


def _json_cell_to_xlsx(cell: Any) -> Any:
    """content_json 单格 → openpyxl 写入值。公式 {f,v} 写公式串；标量原样。"""
    if isinstance(cell, dict):
        f = cell.get("f")
        if f:
            return f
        return cell.get("v")
    return cell



async def export_document_docx(db: AsyncSession, doc_id: int) -> tuple[bytes, str]:
    """文档 content_json → .docx 二进制 + 导出文件名。

    只认结构化真相源（content_json）；没有 content_json 的老文档（text/pdf 纯文本
    路径）不支持这条导出——由调用方回 400。
    """
    from app.services import docx_convert

    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    if not doc.content_json:
        raise BadRequestError("该文档没有结构化正文，暂不支持导出为 Word")
    content_json: Any = None
    try:
        content_json = json.loads(doc.content_json)
    except (ValueError, TypeError) as exc:
        raise BadRequestError(f"文档正文解析失败：{exc}") from exc

    try:
        data = docx_convert.pm_to_docx(content_json, title=doc.filename or "")
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(f"导出 Word 失败：{exc}") from exc

    base = (doc.filename or "document").rsplit(".", 1)[0]
    return data, f"{base}.docx"



async def get_document_authoring(db: AsyncSession, doc_id: int) -> dict[str, Any]:
    """读结构化正文（编辑器用）：返回 content_json / 版本 / 索引新鲜度。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    content_json: Any = None
    if doc.content_json:
        try:
            content_json = json.loads(doc.content_json)
        except (ValueError, TypeError):
            content_json = None
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "doc_type": doc.doc_type,
        "editor_kind": doc.editor_kind,
        "content_json": content_json,
        "content_version": doc.content_version,
        "index_status": doc.index_status,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
    }


async def save_document_content_json(
    db: AsyncSession, doc_id: int, *, content_json: Any, base_version: int
) -> dict[str, Any]:
    """保存结构化正文（乐观锁）。只写 content_json + 置 index_status=stale，
    **不动切片**（重向量化走单独的 reindex，避免每次按键都重算）。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    if doc.content_version != base_version:
        raise ConflictError(
            f"文档已被其他人保存（当前版本 {doc.content_version}，你基于 {base_version}）。"
            "请刷新后重试，避免互相覆盖。"
        )
    if content_json is None:
        raise BadRequestError("content_json 不能为空")
    doc.content_json = json.dumps(content_json, ensure_ascii=False)
    doc.content_version = base_version + 1
    doc.index_status = "stale"  # 正文变了、切片还没跟上，检索侧必须看得到
    await db.flush()
    return {
        "id": doc.id,
        "content_version": doc.content_version,
        "index_status": doc.index_status,
    }


async def reindex_document(db: AsyncSession, doc_id: int) -> dict[str, Any]:
    """从 content_json 派生纯文本 → 结构化切片 → 重向量化。幂等：按 doc 全量重算。

    切片按 doc_type 分派：md/docx/xlsx 走 docarchive.chunk_blocks（表头前置等），
    其余（text/pdf）回落 chunk_text —— 老路径逐位不变。
    先算完全部向量再换切片，失败不留半迁移（与 update_document_content 同一口径）。
    """
    from app.services.knowledge import resolve_kb_provider
    from app.services import docarchive

    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    kb = await db.get(KnowledgeBase, doc.kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    content_json: Any = None
    if doc.content_json:
        try:
            content_json = json.loads(doc.content_json)
        except (ValueError, TypeError):
            content_json = None

    # 结构化切片优先；None = docarchive 不认，回落纯文本原文 + chunk_text
    chunks = docarchive.chunk_blocks(doc.doc_type, content_json)
    if chunks is None:
        text = docarchive.to_plain_text(doc.doc_type, content_json)
        if not text:
            text = _extract_document_text(doc)
        chunks = chunk_text(text) if text and text.strip() else []

    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        doc.index_status = "failed"
        await db.flush()
        raise BadRequestError(f"该知识库的向量化通道不可用：{exc}") from exc

    if not chunks:
        # 空文档：清掉旧切片，诚实置 fresh（切片与正文一致——都是空）
        await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc.id))
        doc.chunk_count = 0
        doc.status = "done"
        doc.index_status = "fresh"
        await db.flush()
        return {
            "id": doc.id,
            "kb_id": doc.kb_id,
            "chunk_count": 0,
            "index_status": doc.index_status,
            "provider": provider.label,
        }

    try:
        vectors = await asyncio.to_thread(embed_batch, provider, chunks)
    except EmbeddingError as exc:
        doc.index_status = "failed"
        await db.flush()
        raise BadRequestError(f"向量化失败（切片未改）：{exc}") from exc

    await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc.id))
    dim = len(vectors[0]) if vectors else None
    for seq, (chunk, vec) in enumerate(zip(chunks, vectors)):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=chunk,
                embedding=json.dumps(vec),
                embedding_model=provider.tag,
                embedding_dim=dim,
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "done"
    doc.index_status = "fresh"
    if dim and kb.embedding_dim != dim:
        kb.embedding_dim = dim
    await db.flush()
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "chunk_count": doc.chunk_count,
        "index_status": doc.index_status,
        "provider": provider.label,
        "dim": dim,
    }
