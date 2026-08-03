"""Skills 市场与产物库 API。

- Skills 市场：GitHub 导入（clone/download）、本地导入、启用/禁用/删除
- 产物库：产物列表、下载、删除

GitHub 导入采用轻量方式：记录来源信息，尝试 git clone 到 install_path。
真实 clone 需要环境有 git 且网络可达，失败时降级为仅登记（status=pending）。
"""
import io
import os
import shutil
import subprocess
import zipfile

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.ai import Skill, SkillArtifact
from app.models.system import User

router = APIRouter(prefix="/skills", tags=["Skills"])

SKILLS_DIR = os.path.join(settings.UPLOAD_DIR, "skills")


def _parse_github(url_or_repo: str) -> tuple[str, str]:
    """解析 GitHub 输入：完整 URL 或 owner/repo，返回 (name, clone_url)。"""
    s = url_or_repo.strip()
    if s.startswith("http://") or s.startswith("https://") or s.startswith("git@"):
        name = s.rstrip("/").split("/")[-1].replace(".git", "")
        clone_url = s
    else:
        # owner/repo 形式
        name = s.rstrip("/").split("/")[-1]
        clone_url = f"https://github.com/{s.strip('/')}.git"
    return name, clone_url


def _safe_extract_zip(raw: bytes, dest_dir: str) -> int:
    """将 zip 字节安全解压到 dest_dir，防目录穿越（zip-slip）。返回解压文件数。"""
    count = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        if zf.testzip() is not None:
            raise BadRequestError("压缩包损坏")
        dest_abs = os.path.abspath(dest_dir)
        for member in zf.infolist():
            # 拒绝绝对路径与穿越到 dest 之外的成员
            target = os.path.abspath(os.path.join(dest_dir, member.filename))
            if target != dest_abs and not target.startswith(dest_abs + os.sep):
                raise BadRequestError(f"压缩包含非法路径：{member.filename}")
            if member.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


# ==================== Skills 市场 ====================
@router.get("")
async def list_skills(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    result = await db.execute(select(Skill).order_by(Skill.id.desc()))
    skills = result.scalars().all()
    out = []
    for s in skills:
        artifact_count = await db.scalar(
            select(func.count(SkillArtifact.id)).where(SkillArtifact.skill_id == s.id)
        )
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "version": s.version,
                "source": s.source,
                "source_url": s.source_url,
                "description": s.description,
                "status": s.status,
                "artifact_count": artifact_count or 0,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


class GithubImport(BaseModel):
    url: str  # 完整 URL 或 owner/repo
    description: str | None = None


@router.post("/import/github")
async def import_from_github(
    payload: GithubImport,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """从 GitHub 导入 Skill。尝试 git clone，失败降级为登记。"""
    name, clone_url = _parse_github(payload.url)
    os.makedirs(SKILLS_DIR, exist_ok=True)
    install_path = os.path.join(SKILLS_DIR, name)

    status = "installed"
    msg = "导入成功"
    if os.path.exists(install_path):
        shutil.rmtree(install_path, ignore_errors=True)
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", clone_url, install_path],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except Exception as e:  # noqa: BLE001
        status = "pending"
        msg = f"已登记（clone 未完成：{type(e).__name__}）"

    skill = Skill(
        name=name,
        source="github",
        source_url=clone_url,
        install_path=install_path if status == "installed" else None,
        description=payload.description,
        status=status,
    )
    db.add(skill)
    await db.flush()
    await db.refresh(skill)
    return {
        "code": 200,
        "message": msg,
        "data": {"id": skill.id, "name": skill.name, "status": status},
    }


@router.post("/import/local")
async def import_local(
    file: UploadFile = File(...),
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """本地导入 Skill 包。

    zip 包会解压到独立目录（与 GitHub 导入产出目录一致，技能文件方可被引用）；
    非 zip 的单文件则原样落盘。二者 install_path 均指向可用的技能根。
    """
    if not file.filename:
        raise BadRequestError("未接收到文件")
    os.makedirs(SKILLS_DIR, exist_ok=True)
    name = os.path.splitext(file.filename)[0]
    raw = await file.read()
    if not raw:
        raise BadRequestError("文件为空")

    is_zip = file.filename.lower().endswith(".zip") or zipfile.is_zipfile(io.BytesIO(raw))
    if is_zip:
        # 解压到以包名命名的目录；已存在则先清空，避免残留旧文件
        install_path = os.path.join(SKILLS_DIR, name)
        if os.path.exists(install_path):
            shutil.rmtree(install_path, ignore_errors=True)
        os.makedirs(install_path, exist_ok=True)
        try:
            extracted = _safe_extract_zip(raw, install_path)
        except zipfile.BadZipFile:
            shutil.rmtree(install_path, ignore_errors=True)
            raise BadRequestError("无效的 zip 压缩包")
        except BadRequestError:
            shutil.rmtree(install_path, ignore_errors=True)
            raise
        msg = f"本地导入成功（解压 {extracted} 个文件）"
    else:
        # 非压缩包：单文件原样保存
        install_path = os.path.join(SKILLS_DIR, file.filename)
        with open(install_path, "wb") as f:
            f.write(raw)
        msg = "本地导入成功"

    skill = Skill(
        name=name,
        source="local",
        source_url=None,
        install_path=install_path,
        description=None,
        status="installed",
    )
    db.add(skill)
    await db.flush()
    await db.refresh(skill)
    return {"code": 200, "message": msg, "data": {"id": skill.id, "name": name}}


@router.delete("/{skill_id}")
async def delete_skill(
    skill_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    skill = await db.get(Skill, skill_id)
    if not skill:
        raise NotFoundError("Skill 不存在")
    if skill.install_path and os.path.exists(skill.install_path):
        if os.path.isdir(skill.install_path):
            shutil.rmtree(skill.install_path, ignore_errors=True)
        else:
            try:
                os.remove(skill.install_path)
            except OSError:
                pass
    await db.delete(skill)
    return {"code": 200, "message": "已删除", "data": {"id": skill_id}}


class BatchDelete(BaseModel):
    ids: list[int]


@router.post("/batch-delete")
async def batch_delete(
    payload: BatchDelete,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """批量删除 Skills。"""
    deleted = []
    for sid in payload.ids:
        skill = await db.get(Skill, sid)
        if skill:
            if skill.install_path and os.path.isdir(skill.install_path):
                shutil.rmtree(skill.install_path, ignore_errors=True)
            await db.delete(skill)
            deleted.append(sid)
    return {"code": 200, "message": f"已删除 {len(deleted)} 项", "data": {"ids": deleted}}


# ==================== 产物库 ====================
@router.get("/artifacts")
async def list_artifacts(
    skill_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(SkillArtifact).order_by(SkillArtifact.id.desc())
    if skill_id is not None:
        stmt = stmt.where(SkillArtifact.skill_id == skill_id)
    result = await db.execute(stmt)
    arts = result.scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": a.id,
                "skill_id": a.skill_id,
                "session_id": a.session_id,
                "filename": a.filename,
                "size_bytes": a.size_bytes,
                "content_type": a.content_type,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in arts
        ],
    }


@router.post("/artifacts/upload")
async def upload_artifact(
    file: UploadFile = File(...),
    skill_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """上传产物到产物库。"""
    art_dir = os.path.join(settings.UPLOAD_DIR, "artifacts")
    os.makedirs(art_dir, exist_ok=True)
    file_path = os.path.join(art_dir, file.filename)
    raw = await file.read()
    with open(file_path, "wb") as f:
        f.write(raw)

    art = SkillArtifact(
        skill_id=skill_id,
        filename=file.filename,
        file_path=file_path,
        size_bytes=len(raw),
        content_type=file.content_type,
    )
    db.add(art)
    await db.flush()
    await db.refresh(art)
    return {"code": 200, "message": "上传成功", "data": {"id": art.id}}


@router.get("/artifacts/{artifact_id}/download")
async def download_artifact(
    artifact_id: int,
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    art = await db.get(SkillArtifact, artifact_id)
    if not art:
        raise NotFoundError("产物不存在")
    if art.file_path and os.path.exists(art.file_path):
        try:
            os.remove(art.file_path)
        except OSError:
            pass
    await db.delete(art)
    return {"code": 200, "message": "已删除", "data": {"id": artifact_id}}
