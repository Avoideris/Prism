"""接口模块树（ApiModule）CRUD。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.testdesign import Api, ApiModule
from ._shared import _validate_module_project
router = APIRouter()
# ==================== 接口模块树 ApiModule ====================
class ModuleCreate(BaseModel):
    project_id: int
    parent_id: int | None = None
    name: str


class ModuleUpdate(BaseModel):
    name: str | None = None
    parent_id: int | None = None


@router.get("/modules")
async def list_modules(
    project_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """接口模块树：返回项目下全部模块（扁平），前端按 parent_id 自行组装树。"""
    result = await db.execute(
        select(ApiModule)
        .where(ApiModule.project_id == project_id)
        .order_by(ApiModule.id)
    )
    modules = result.scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": m.id,
                "project_id": m.project_id,
                "parent_id": m.parent_id,
                "name": m.name,
                "source": m.source,
            }
            for m in modules
        ],
    }


@router.post("/modules")
async def create_module(
    data: ModuleCreate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    await _validate_module_project(db, data.parent_id, data.project_id)
    m = ApiModule(
        project_id=data.project_id,
        parent_id=data.parent_id,
        name=data.name,
        source="manual",
    )
    db.add(m)
    await db.flush()
    await db.refresh(m)
    return {"code": 200, "message": "已创建", "data": {"id": m.id, "name": m.name}}


@router.put("/modules/{module_id}")
async def update_module(
    module_id: int,
    data: ModuleUpdate,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    m = await db.get(ApiModule, module_id)
    if not m:
        raise NotFoundError("模块不存在")
    payload = data.model_dump(exclude_unset=True)
    if "parent_id" in payload:
        if payload["parent_id"] == module_id:
            raise BadRequestError("接口模块不能把自己设为父模块")
        await _validate_module_project(db, payload["parent_id"], m.project_id)
    for k, v in payload.items():
        setattr(m, k, v)
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": m.id}}


@router.delete("/modules/{module_id}")
async def delete_module(
    module_id: int,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除模块。其下接口的 module_id 置空（接口本身不删）。"""
    m = await db.get(ApiModule, module_id)
    if not m:
        raise NotFoundError("模块不存在")
    # 解绑挂在该模块下的接口
    rows = await db.execute(select(Api).where(Api.module_id == module_id))
    for a in rows.scalars().all():
        a.module_id = None
    await db.delete(m)
    return {"code": 200, "message": "已删除", "data": {"id": module_id}}

