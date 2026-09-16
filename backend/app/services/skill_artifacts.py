"""Skills 产物落库的单一入口。

此前"产物文件 + SkillArtifact 行"在 4 处各写一份（chat 的模型围栏产物、产物库
上传、技能执行的文件拷贝、回复导出的字节写入）——随机前缀、目录、mimetype 推断
各有口径。这里收成两个入口：字节数据走 save_artifact_data，已有文件走
copy_into_artifacts。**调用方负责先把文件名清毒**（safe_filename / _safe_component），
本模块只负责落盘命名（art_{8位随机}_{名}）与建行。
"""
from __future__ import annotations

import mimetypes
import os
import secrets
import shutil
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.ai import SkillArtifact


def _new_artifact_path(filename: str) -> str:
    art_dir = os.path.join(settings.UPLOAD_DIR, "artifacts")
    os.makedirs(art_dir, exist_ok=True)
    return os.path.join(art_dir, f"art_{secrets.token_hex(4)}_{filename}")


def _write_row(
    db: AsyncSession,
    *,
    path: str,
    filename: str,
    size: int,
    skill_id: int | None,
    session_id: int | None,
    generation_duration_ms: int | None,
    content_type: str | None,
) -> SkillArtifact:
    row = SkillArtifact(
        skill_id=skill_id,
        session_id=session_id,
        filename=filename,
        file_path=path,
        size_bytes=size,
        content_type=content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream",
        generation_duration_ms=generation_duration_ms,
    )
    db.add(row)
    return row


def save_artifact_data(
    db: AsyncSession,
    *,
    data: bytes,
    filename: str,
    skill_id: int | None,
    session_id: int | None,
    generation_duration_ms: int | None = None,
    content_type: str | None = None,
) -> SkillArtifact:
    """字节内容 → 产物文件 + 行（未 commit，事务由调用方控制）。"""
    path = _new_artifact_path(filename)
    with open(path, "wb") as f:
        f.write(data)
    return _write_row(
        db, path=path, filename=filename, size=len(data),
        skill_id=skill_id, session_id=session_id,
        generation_duration_ms=generation_duration_ms, content_type=content_type,
    )


def copy_into_artifacts(
    db: AsyncSession,
    *,
    src: Path,
    filename: str,
    skill_id: int | None,
    session_id: int | None,
    generation_duration_ms: int | None = None,
) -> SkillArtifact:
    """已有文件 → 拷入产物目录 + 行（技能执行路径：脚本产物在技能目录里）。"""
    target = _new_artifact_path(filename)
    shutil.copyfile(src, target)
    return _write_row(
        db, path=str(target), filename=filename, size=target.stat().st_size,
        skill_id=skill_id, session_id=session_id,
        generation_duration_ms=generation_duration_ms, content_type=None,
    )
