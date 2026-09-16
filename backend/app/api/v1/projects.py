"""项目管理 API 路由：项目 + 环境 完整 CRUD。"""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.project import Environment, Project
from app.models.system import User
from app.models.testdesign import TestCase
from app.schemas.project import (
    EnvCreate,
    EnvOut,
    EnvUpdate,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
)
from app.services.project_purge import collect_impact, purge_project

router = APIRouter(prefix="/projects", tags=["项目管理"])


# ==================== 项目 ====================
@router.get("", response_model=list[ProjectOut])
async def list_projects(
    _: User = Depends(require_permission("project:read")), db: AsyncSession = Depends(get_db)
):
    """项目列表（带环境数、用例数聚合）。"""
    result = await db.execute(select(Project).order_by(Project.id.desc()))
    projects = result.scalars().all()

    # 聚合统计：环境数、用例数
    env_counts = dict(
        (await db.execute(
            select(Environment.project_id, func.count(Environment.id)).group_by(Environment.project_id)
        )).all()
    )
    case_counts = dict(
        (await db.execute(
            select(TestCase.project_id, func.count(TestCase.id)).group_by(TestCase.project_id)
        )).all()
    )

    out: list[ProjectOut] = []
    for p in projects:
        item = ProjectOut.model_validate(p)
        item.env_count = env_counts.get(p.id, 0)
        item.case_count = case_counts.get(p.id, 0)
        out.append(item)
    return out


@router.post("", response_model=ProjectOut)
async def create_project(
    data: ProjectCreate,
    current_user: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """新建项目。"""
    proj = Project(name=data.name, description=data.description, owner_id=current_user.id)
    db.add(proj)
    await db.flush()
    await db.refresh(proj)
    return proj


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: int,
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """项目详情。"""
    proj = await db.get(Project, project_id)
    if not proj:
        raise NotFoundError("项目不存在")
    return proj


@router.put("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int,
    data: ProjectUpdate,
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """更新项目。"""
    proj = await db.get(Project, project_id)
    if not proj:
        raise NotFoundError("项目不存在")
    if data.name is not None:
        proj.name = data.name
    if data.description is not None:
        proj.description = data.description
    await db.flush()
    await db.refresh(proj)
    return proj


@router.get("/{project_id}/delete-impact")
async def project_delete_impact(
    project_id: int,
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """删除前的影响预览：这个项目名下有哪些数据会被一起删掉。

    删除弹窗里的清单必须是**查出来的事实**而不是一句"将删除相关数据"：用例、接口、
    执行记录、报告文件都不可恢复，用户得先看见数量才做得了决定。预览与真正删除
    共用 services/project_purge 的同一份定义，不会出现"预览 3 条实删 2 条"。
    """
    impact = await collect_impact(db, project_id)
    return {"code": 200, "message": "success", "data": impact.as_dict()}


@router.delete("/{project_id}")
async def delete_project(
    project_id: int,
    _: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """删除项目，并级联清掉名下全部派生数据（用例 / 接口 / 报告 / 磁盘产物…）。

    级联为什么必须写在代码里而不是交给外键：见 services/project_purge 模块注释
    （SQLite 不开 foreign_keys，DB 级 ondelete 是死的，且被删的 id 会被复用）。
    """
    impact = await purge_project(db, project_id)
    return {
        "code": 200,
        "message": f"已删除项目「{impact.project_name}」及其 {impact.total} 项关联数据",
        "data": impact.as_dict(),
    }


# ==================== 环境 ====================
@router.get("/{project_id}/environments", response_model=list[EnvOut])
async def list_envs(
    project_id: int,
    _: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """环境列表。"""
    result = await db.execute(
        select(Environment).where(Environment.project_id == project_id).order_by(Environment.id)
    )
    return result.scalars().all()


@router.post("/{project_id}/environments", response_model=EnvOut)
async def create_env(
    project_id: int,
    data: EnvCreate,
    _: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新增环境。"""
    proj = await db.get(Project, project_id)
    if not proj:
        raise NotFoundError("项目不存在")
    env = Environment(
        project_id=project_id, name=data.name, base_url=data.base_url, headers=data.headers
    )
    db.add(env)
    await db.flush()
    await db.refresh(env)
    return env


@router.put("/environments/{env_id}", response_model=EnvOut)
async def update_env(
    env_id: int,
    data: EnvUpdate,
    _: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新环境。"""
    env = await db.get(Environment, env_id)
    if not env:
        raise NotFoundError("环境不存在")
    if data.name is not None:
        env.name = data.name
    if data.base_url is not None:
        env.base_url = data.base_url
    if data.headers is not None:
        env.headers = data.headers
    await db.flush()
    await db.refresh(env)
    return env


@router.delete("/environments/{env_id}")
async def delete_env(
    env_id: int,
    _: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除环境。"""
    env = await db.get(Environment, env_id)
    if not env:
        raise NotFoundError("环境不存在")
    await db.delete(env)
    return {"code": 200, "message": "已删除", "data": {"id": env_id}}
