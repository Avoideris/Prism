"""Project-scoped encrypted login role credentials for generated test cases."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.crypto import encrypt
from app.database import get_db
from app.models.system import User
from app.models.test_credentials import TestCredential
from app.api.v1.projects import _load_project

router = APIRouter(prefix="/ai-case-generator/credentials")


class CredentialIn(BaseModel):
    project_id: int
    label: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=1, max_length=512)
    password: str = Field(min_length=1, max_length=2048)


class CredentialUpdate(BaseModel):
    project_id: int
    label: str | None = Field(default=None, min_length=1, max_length=64)
    username: str | None = Field(default=None, min_length=1, max_length=512)
    password: str | None = Field(default=None, min_length=1, max_length=2048)


def _view(row: TestCredential) -> dict:
    return {"id": row.id, "project_id": row.project_id, "role": row.label}


@router.get("")
async def list_credentials(project_id: int, user: User = Depends(require_permission("case:manage")),
                           db: AsyncSession = Depends(get_db)):
    await _load_project(db, project_id, user, write=False)
    rows = (await db.execute(select(TestCredential).where(
        TestCredential.project_id == project_id).order_by(TestCredential.label, TestCredential.id))).scalars()
    return [_view(row) for row in rows]


@router.post("")
async def create_credential(data: CredentialIn, user: User = Depends(require_permission("case:manage")),
                            db: AsyncSession = Depends(get_db)):
    await _load_project(db, data.project_id, user, write=True)
    if not data.label.strip():
        raise HTTPException(422, "角色名称不能为空")
    row = TestCredential(project_id=data.project_id, label=data.label.strip(),
                         username_encrypted=encrypt(data.username), password_encrypted=encrypt(data.password))
    db.add(row)
    await db.flush()
    return _view(row)


@router.put("/{credential_id}")
async def update_credential(credential_id: int, data: CredentialUpdate,
                            user: User = Depends(require_permission("case:manage")),
                            db: AsyncSession = Depends(get_db)):
    await _load_project(db, data.project_id, user, write=True)
    row = await db.scalar(select(TestCredential).where(
        TestCredential.id == credential_id, TestCredential.project_id == data.project_id))
    if row is None:
        raise HTTPException(404, "项目凭据不存在")
    if data.label is not None:
        if not data.label.strip():
            raise HTTPException(422, "角色名称不能为空")
        row.label = data.label.strip()
    if data.username is not None:
        row.username_encrypted = encrypt(data.username)
    if data.password is not None:
        row.password_encrypted = encrypt(data.password)
    await db.flush()
    return _view(row)


@router.delete("/{credential_id}")
async def delete_credential(credential_id: int, project_id: int,
                            user: User = Depends(require_permission("case:manage")),
                            db: AsyncSession = Depends(get_db)):
    await _load_project(db, project_id, user, write=True)
    row = await db.scalar(select(TestCredential).where(
        TestCredential.id == credential_id, TestCredential.project_id == project_id))
    if row is None:
        raise HTTPException(404, "项目凭据不存在")
    await db.delete(row)
    return {"deleted": credential_id}
