"""Folder management for the case tree."""

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.project import Project
from app.models.testdesign import CaseFolder, TestCase
from app.services.case_folders import descendants, validate_folder

router = APIRouter()


class FolderCreate(BaseModel):
    project_id: int
    parent_id: int | None = None
    name: str = Field(min_length=1, max_length=128)
    keywords: list[str] = Field(default_factory=list, max_length=20)


class FolderUpdate(BaseModel):
    parent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    keywords: list[str] | None = Field(default=None, max_length=20)


def _clean_keywords(keywords: list[str]) -> str:
    cleaned = list(dict.fromkeys(word.strip() for word in keywords if word.strip()))
    if any(len(word) > 64 for word in cleaned):
        raise BadRequestError("目录关键词不能超过 64 个字符")
    return json.dumps(cleaned, ensure_ascii=False)


async def _check_sibling(db: AsyncSession, project_id: int, parent_id: int | None, name: str, current_id: int | None = None):
    rows = (await db.execute(select(CaseFolder).where(
        CaseFolder.project_id == project_id, CaseFolder.parent_id == parent_id
    ))).scalars().all()
    if any(f.id != current_id and f.name.casefold() == name.casefold() for f in rows):
        raise ConflictError("同级目录名称已存在")


@router.get("/case-folders")
async def list_folders(project_id: int, _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    folders = (await db.execute(select(CaseFolder).where(CaseFolder.project_id == project_id).order_by(CaseFolder.id))).scalars().all()
    return {"code": 200, "message": "success", "data": [
        {"id": f.id, "project_id": f.project_id, "parent_id": f.parent_id,
         "name": f.name, "keywords": json.loads(f.keywords or "[]")}
        for f in folders
    ]}


@router.post("/case-folders")
async def create_folder(data: FolderCreate, _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    name = data.name.strip()
    if not name:
        raise BadRequestError("目录名称不能为空")
    if await db.get(Project, data.project_id, with_for_update=True) is None:
        raise NotFoundError("项目不存在")
    if data.parent_id is not None:
        await validate_folder(db, data.parent_id, data.project_id)
    await _check_sibling(db, data.project_id, data.parent_id, name)
    folder = CaseFolder(project_id=data.project_id, parent_id=data.parent_id, name=name,
                        keywords=_clean_keywords(data.keywords))
    db.add(folder)
    await db.flush()
    return {"code": 200, "message": "已创建", "data": {"id": folder.id, "name": folder.name}}


@router.put("/case-folders/{folder_id}")
async def update_folder(folder_id: int, data: FolderUpdate, _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    folder = await db.get(CaseFolder, folder_id)
    if folder is None:
        raise NotFoundError("用例目录不存在")
    payload = data.model_dump(exclude_unset=True)
    if "parent_id" in payload and payload["parent_id"] is not None:
        await validate_folder(db, payload["parent_id"], folder.project_id)
        folders = (await db.execute(select(CaseFolder).where(CaseFolder.project_id == folder.project_id))).scalars().all()
        if payload["parent_id"] in descendants(folders, folder.id):
            raise BadRequestError("目录不能移动到自身或子目录下")
    name = payload.get("name", folder.name)
    if not name.strip():
        raise BadRequestError("目录名称不能为空")
    parent_id = payload.get("parent_id", folder.parent_id)
    await _check_sibling(db, folder.project_id, parent_id, name.strip(), folder.id)
    folder.name, folder.parent_id = name.strip(), parent_id
    if "keywords" in payload:
        folder.keywords = _clean_keywords(payload["keywords"] or [])
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": folder.id}}


@router.delete("/case-folders/{folder_id}")
async def delete_folder(folder_id: int, _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    folder = await db.get(CaseFolder, folder_id)
    if folder is None:
        raise NotFoundError("用例目录不存在")
    child = await db.scalar(select(CaseFolder.id).where(CaseFolder.parent_id == folder_id))
    case = await db.scalar(select(TestCase.id).where(TestCase.folder_id == folder_id))
    if child is not None or case is not None:
        raise ConflictError("目录下还有子目录或用例，请先移动后再删除")
    await db.delete(folder)
    return {"code": 200, "message": "已删除", "data": {"id": folder_id}}
