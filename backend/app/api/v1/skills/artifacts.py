"""Skills 产物库：列表、详情、上传、下载、删除。"""
import os
from typing import Annotated
from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.paths import safe_filename
from app.core.uploads import UploadTooLargeError, read_upload_limited
from app.database import get_db
from app.models.ai import Skill, SkillArtifact
from app.services.skill_artifacts import save_artifact_data
from app.services.skill_runtime import next_artifact_version
from app.models.system import User
router = APIRouter()
# ==================== 产物库 ====================
@router.get("/artifacts")
async def list_artifacts(
    skill_id: int | None = None,
    session_id: int | None = None,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """产物列表，可按技能/会话过滤。含技能名、来源（auto 为 Skill 运行自动生成）。

    `file_exists` 逐行 `os.path.exists`：删除确认框要据此决定还该不该问"源文件一起删吗"
    ——文件本来就不在时问这句是句空话。产物库是人工浏览的小表（一屏几十行），
    这点 stat 开销换的是确认框不说假话。
    """
    stmt = select(SkillArtifact).order_by(SkillArtifact.id.desc())
    if skill_id is not None:
        stmt = stmt.where(SkillArtifact.skill_id == skill_id)
    if session_id is not None:
        stmt = stmt.where(SkillArtifact.session_id == session_id)
    result = await db.execute(stmt)
    arts = result.scalars().all()

    # 批量取技能名
    skill_ids = {a.skill_id for a in arts if a.skill_id}
    skill_map: dict[int, str] = {}
    if skill_ids:
        rows = await db.execute(select(Skill).where(Skill.id.in_(skill_ids)))
        skill_map = {s.id: s.name for s in rows.scalars().all()}

    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": a.id,
                "skill_id": a.skill_id,
                "skill_name": skill_map.get(a.skill_id) if a.skill_id else None,
                "session_id": a.session_id,
                "message_id": a.message_id,
                "filename": a.filename,
                "version_no": a.version_no,
                "version_of_id": a.version_of_id,
                "size_bytes": a.size_bytes,
                "content_type": a.content_type,
                "generation_duration_ms": a.generation_duration_ms,
                "file_exists": bool(a.file_path) and os.path.exists(a.file_path),
                "source": (
                    "auto"
                    if a.session_id is not None or a.generation_duration_ms is not None
                    else "upload"
                ),
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in arts
        ],
    }


@router.get("/artifacts/{artifact_id}/versions")
async def get_artifact_versions(
    artifact_id: int,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    root_id = art.version_of_id or art.id
    rows = (await db.execute(
        select(SkillArtifact).where(
            (SkillArtifact.id == root_id) | (SkillArtifact.version_of_id == root_id)
        ).order_by(SkillArtifact.version_no.desc())
    )).scalars().all()
    return {"code": 200, "message": "success", "data": [
        {"id": row.id, "filename": row.filename, "version_no": row.version_no,
         "size_bytes": row.size_bytes, "created_at": row.created_at.isoformat() if row.created_at else None,
         "file_exists": bool(row.file_path) and os.path.exists(row.file_path)}
        for row in rows
    ]}


@router.get("/artifacts/{artifact_id}")
async def get_artifact(
    artifact_id: int,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """产物详情（含可预览信息）：返回元数据 + 文本类内容的内联文本（供前端预览）。

    - 文本类（text/*、application/json、application/(yml|yaml)、.md/.txt/.py/.js/.csv 等）：
      返回 `content` 字段（UTF-8 文本，截断到 ~256KiB）。
    - 图片类（image/*）：返回 `preview_url`（前端用 <img> 直接渲染，走静态挂载或 download）。
    - PDF：浏览器原生能渲染，前端拿 blob 走 <embed> 即可，这里把 readable/kind 置对。
    - DOCX：前端没有渲染器，后端用 python-docx 把段落+表格抽成简易 HTML 塞进
      `content_html`（库未装或文档损坏时回退 zip+regex 抽裸文本，不让预览 500）。
    - XMIND：kind 标记给前端，二进制解析交给已有的 XmindPreview。
    - 其它二进制：仅返回元数据，前端提示用「下载」查看。
    """
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    if not art.file_path or not os.path.exists(art.file_path):
        raise NotFoundError("产物文件已丢失")

    ct = (art.content_type or "").lower()
    fname = (art.filename or "").lower()
    is_text = (
        ct.startswith("text/")
        or ct in ("application/json", "application/yaml", "application/x-yaml", "application/xml")
        or any(fname.endswith(ext) for ext in (".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".sh", ".sql", ".xml", ".ini", ".toml", ".env"))
    )
    is_image = ct.startswith("image/")
    is_pdf = ct == "application/pdf" or fname.endswith(".pdf")
    is_docx = (
        ct == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        or fname.endswith(".docx")
    )
    is_xmind = fname.endswith(".xmind")

    kind = (
        "pdf" if is_pdf
        else "docx" if is_docx
        else "xmind" if is_xmind
        else "image" if is_image
        else "text" if is_text
        else "binary"
    )
    resp = {
        "id": art.id,
        "skill_id": art.skill_id,
        "session_id": art.session_id,
        "message_id": art.message_id,
        "filename": art.filename,
        "version_no": art.version_no,
        "version_of_id": art.version_of_id,
        "size_bytes": art.size_bytes,
        "content_type": art.content_type,
        "generation_duration_ms": art.generation_duration_ms,
        "readable": kind != "binary",
        "kind": kind,
    }
    if is_text:
        try:
            with open(art.file_path, "rb") as f:
                raw = f.read(256 * 1024)
            resp["content"] = raw.decode("utf-8", errors="replace")
            resp["truncated"] = art.size_bytes > len(raw)
        except OSError:
            resp["readable"] = False
    if is_docx:
        resp["content_html"] = _docx_to_html(art.file_path)
    if is_image or is_pdf:
        resp["preview_url"] = f"/api/v1/skills/artifacts/{art.id}/download"
    return {"code": 200, "message": "success", "data": resp}


def _docx_to_html(path: str) -> str:
    """把 docx 抽成段落+表格的简易 HTML，供前端 iframe 在线预览。

    python-docx 未安装或文档损坏时退到 zip+regex 抽裸文本——预览的承诺
    不依赖可选依赖，宁可粗糙也不能点开就报错。

    单元格/段落里的真实换行（docx 的 `<w:br/>`，python-docx 读成 `\\n`）
    必须变成 `<br/>`：HTML 会把裸换行压成空格，步骤就会连成
    「1. … 2. 查询」一行。
    """
    from html import escape

    def _html_nl(s: str) -> str:
        t = escape(s).replace("\n", "<br/>")
        return t or "&nbsp;"

    def _fallback_text() -> str:
        import re as _re
        import zipfile as _zf

        try:
            with _zf.ZipFile(path) as zf:
                xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
            paras = _re.findall(r"<w:p[ >].*?</w:p>", xml, _re.S)

            def _para_plain(p: str) -> str:
                parts: list[str] = []
                for m in _re.finditer(
                    r"<w:br\b[^>]*/?>|<w:cr\b[^>]*/?>|<w:t[^>]*>([^<]*)</w:t>",
                    p,
                ):
                    parts.append("\n" if m.group(1) is None else m.group(1))
                return "".join(parts)

            lines = [_para_plain(p) for p in paras]
            return "".join(f"<p>{_html_nl(t)}</p>" for t in lines if t is not None)
        except Exception:  # noqa: BLE001
            return "<p>文档解析失败，请下载查看。</p>"

    try:
        import docx as _docx
        from docx.table import Table as _Table
        from docx.text.paragraph import Paragraph as _Para

        doc = _docx.Document(path)
        parts: list[str] = []
        # iter_inner_content 按文档流顺序遍历段落与表格，标题层级、表格位置不失真。
        for block in doc.iter_inner_content():
            if isinstance(block, _Para):
                if not block.text.strip():
                    continue
                style = (block.style.name or "").lower()
                if "heading" in style:
                    try:
                        level = min(max(int(style.rsplit(" ", 1)[-1]), 1), 6)
                    except ValueError:
                        level = 2
                    parts.append(f"<h{level}>{_html_nl(block.text)}</h{level}>")
                else:
                    parts.append(f"<p>{_html_nl(block.text)}</p>")
            elif isinstance(block, _Table):
                rows_html = []
                for r, row in enumerate(block.rows):
                    tag = "th" if r == 0 else "td"
                    cells = "".join(
                        f"<{tag}>{_html_nl(c.text.strip())}</{tag}>"
                        for c in row.cells
                    )
                    rows_html.append(f"<tr>{cells}</tr>")
                parts.append(
                    '<table border="1" cellpadding="6" cellspacing="0" '
                    'style="border-collapse:collapse;font-size:13px">'
                    + "".join(rows_html) + "</table>"
                )
        return "".join(parts) or "<p>（空文档）</p>"
    except ImportError:
        return _fallback_text()
    except Exception:  # noqa: BLE001
        return _fallback_text()


@router.post("/artifacts/upload")
async def upload_artifact(
    file: UploadFile = File(...),
    skill_id: int | None = None,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """上传产物到产物库。"""
    # 文件名压成纯文件名（防 ../ 穿越）+ 随机前缀（同名上传不互相覆盖，否则两条记录指向同一文件、先上传那条下到别人内容）
    try:
        raw = await read_upload_limited(
            file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        )
    except UploadTooLargeError as exc:
        raise BadRequestError(
            f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
        ) from exc

    filename = safe_filename(file.filename, fallback="artifact")
    version = await next_artifact_version(db, skill_id, filename)
    art = save_artifact_data(
        db,
        data=raw,
        filename=filename,
        skill_id=skill_id,
        session_id=None,
        content_type=file.content_type,
    )
    art.version_of_id = version["version_of_id"]
    art.version_no = version["version_no"]
    await db.flush()
    await db.refresh(art)
    return {"code": 200, "message": "上传成功", "data": {"id": art.id}}


@router.get("/artifacts/{artifact_id}/download")
async def download_artifact(
    artifact_id: int,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """下载产物。"""
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    if not art.file_path or not os.path.exists(art.file_path):
        raise NotFoundError("产物文件已丢失")
    return FileResponse(
        art.file_path,
        filename=art.filename,
        media_type=art.content_type or "application/octet-stream",
    )


@router.delete("/artifacts/{artifact_id}")
async def delete_artifact(
    artifact_id: int,
    delete_file: Annotated[
        bool, Query(description="是否连磁盘上的源文件一起删除；False 只删库里的记录")
    ] = True,
    _: User = Depends(require_permission("skill:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除一条产物记录，`delete_file` 决定磁盘上的源文件是删还是留。

    默认 `True` 是**刻意保持历史行为**（此前无条件删文件）：默认值只兜直接打接口的
    老调用方，前端两个按钮各自显式传值，不靠默认值表达用户的选择。

    返回三个事实位而不是只回一句"已删除"：`file_deleted` / `file_kept` / `file_missing`。
    只回"已删除"时人分不清源文件是被留下了、还是本来就已经不在了——而这两种情况
    下一步动作完全不同（去磁盘上找它 vs 别找了）。
    删文件失败（占用中/权限）也如实回 `file_deleted=False`：记录已经删了，
    谎报成删掉会让磁盘上留一份谁也不知道的孤儿文件。
    """
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")

    has_file = bool(art.file_path) and os.path.exists(art.file_path)
    file_deleted = False
    if delete_file and has_file:
        try:
            os.remove(art.file_path)
            file_deleted = True
        except OSError:
            # 记录照删（人要的是它从库里消失），但不谎报文件也删了
            pass
    await db.delete(art)

    if file_deleted:
        message = "已删除产物记录与源文件"
    elif not has_file:
        message = "已删除产物记录（源文件此前已不在磁盘上）"
    elif delete_file:
        message = "已删除产物记录，但源文件删除失败（可能被占用或无权限）"
    else:
        message = "已删除产物记录，源文件保留在磁盘上"
    return {
        "code": 200,
        "message": message,
        "data": {
            "id": artifact_id,
            "file_deleted": file_deleted,
            "file_kept": has_file and not file_deleted,
            "file_missing": not has_file,
        },
    }
