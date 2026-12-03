"""项目管理 API 路由：项目 + 环境 完整 CRUD。"""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.scope import project_in_scope, scope_from_roles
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


def _can_view(proj: Project, user: User) -> bool:
    """读可见性：超管 / 创建者 / 同部门 / 未分配部门（公共）。

    list_projects 也走这里：判据只留这一份，两处各写一遍最容易漂移。
    """
    if user.is_superuser or proj.owner_id == user.id:
        return True
    dept_id = getattr(user, "department_id", None)
    if dept_id is not None and proj.department_id == dept_id:
        return True
    return proj.department_id is None


def _can_edit(proj: Project, user: User) -> bool:
    """写归属校验：超管 / 创建者 / 同部门。

    比读多一条约束——「未分配部门（公共）」的项目人人可见，≠ 人人可改可删。
    存量项目的 department_id 全为空，这条差异正是收口 IDOR 的关键。
    """
    if user.is_superuser or proj.owner_id == user.id:
        return True
    dept_id = getattr(user, "department_id", None)
    return dept_id is not None and proj.department_id == dept_id


async def _load_project(db: AsyncSession, project_id: int, user: User, *, write: bool) -> Project:
    """取项目并做归属校验。不可读/不可写一律 404：不泄露"这个 id 存在但我没权限"。"""
    proj = await db.get(Project, project_id)
    if proj is None or not (_can_edit(proj, user) if write else _can_view(proj, user)):
        raise NotFoundError("项目不存在")
    return proj


async def _load_env_project(db: AsyncSession, env_id: int, user: User, *, write: bool) -> Environment:
    """环境自身没有归属列，归属随项目——先取环境，再按其 project_id 校验。"""
    env = await db.get(Environment, env_id)
    if env is None:
        raise NotFoundError("环境不存在")
    await _load_project(db, env.project_id, user, write=write)
    return env

# ==================== 项目 ====================
@router.get("", response_model=list[ProjectOut])
async def list_projects(
    current: User = Depends(require_permission("project:read")), db: AsyncSession = Depends(get_db)
):
    """项目列表（带环境数、用例数聚合）。

    可见性由**两层**决定，取交集（数据域只能更窄，绝不放宽第一层）：

    1. 单行归属 `_can_view`（0043/P0.5）：admin / 创建者 / 同部门 / 未分配部门（公共 NULL）。
       与 GET/PUT/DELETE `/projects/{id}` 共用同一份判据，避免"列表过滤了、详情漏了"。
    2. **数据域 `data_scope`（0044）**：按调用者角色的数据域在列表维度再收窄。
       判据单源在 `app/core/scope.py::project_in_scope`。

    🔴 `data_scope=dept` 时**公共项目（department_id IS NULL）不出现在列表里**：
    该取值的判定式逐字是 `department_id == user.department_id`（规格 L463），SQL 语义下
    `NULL = x` 不为真；且若每个部门的列表都放行公共项目，"部门收窄"等于名存实亡
    （实测线上存量项目 department_id 全为 NULL，放行即等于全部可见）。这是**有意的收窄**：
    需要跨部门看公共项目时用 `data_scope=all`，或先把项目显式挂到部门。
    注意收窄只作用于**列表**——`_can_view` 仍允许按 id 直读公共项目（单行语义未变）。

    存量角色（`data_scope IS NULL`）读端兜底为 `self`（最保守），加列不会让老角色意外看更多。
    环境与数据库连接随项目隔离——能看项目就能看它下面的资源。
    """
    result = await db.execute(select(Project).order_by(Project.id.desc()))
    projects = result.scalars().all()
    # 第一层：单行归属（与 /projects/{id} 同一判据）
    projects = [p for p in projects if _can_view(p, current)]
    # 第二层：数据域收窄。超管在 project_in_scope 内直接放行（旁路 = all）。
    # 有效域先算一次（多角色合并取最宽），循环里复用，避免逐行重复解析角色权限串。
    if not current.is_superuser:
        effective_scope = scope_from_roles(getattr(current, "roles", None))
        projects = [p for p in projects if project_in_scope(p, current, effective_scope)]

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
    # 归属随创建者部门：默认丢 NULL 会落进"公共"，等于没隔离（0043 的部门轴就空了）。
    # 显式指定只有超管能做：普通用户把项目塞进别人部门 = 交给另一个团队、自己反而看不见。
    fields = data.model_dump(exclude_unset=True)
    dept_id = getattr(current_user, "department_id", None)
    if "department_id" in fields:
        if not current_user.is_superuser:
            raise ForbiddenError("仅超级管理员可指定项目归属部门")
        dept_id = fields["department_id"]
    proj = Project(
        name=data.name,
        description=data.description,
        owner_id=current_user.id,
        department_id=dept_id,
    )
    db.add(proj)
    await db.flush()
    await db.refresh(proj)
    return proj


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: int,
    current: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """项目详情。归属校验与列表同一判据，不留"知道 id 就能直读"的口子。"""
    return await _load_project(db, project_id, current, write=False)


@router.put("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int,
    data: ProjectUpdate,
    current: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """更新项目。"""
    proj = await _load_project(db, project_id, current, write=True)
    if data.name is not None:
        proj.name = data.name
    if data.description is not None:
        proj.description = data.description
    # 归属变更同样只有超管能做；显式 null = 移出部门（回到公共可见）。
    if "department_id" in data.model_dump(exclude_unset=True):
        if not current.is_superuser:
            raise ForbiddenError("仅超级管理员可调整项目归属部门")
        proj.department_id = data.department_id
    await db.flush()
    await db.refresh(proj)
    return proj


@router.get("/{project_id}/delete-impact")
async def project_delete_impact(
    project_id: int,
    current: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """删除前的影响预览：这个项目名下有哪些数据会被一起删掉。

    删除弹窗里的清单必须是**查出来的事实**而不是一句"将删除相关数据"：用例、接口、
    执行记录、报告文件都不可恢复，用户得先看见数量才做得了决定。预览与真正删除
    共用 services/project_purge 的同一份定义，不会出现"预览 3 条实删 2 条"。
    """
    await _load_project(db, project_id, current, write=False)
    impact = await collect_impact(db, project_id)
    return {"code": 200, "message": "success", "data": impact.as_dict()}


@router.delete("/{project_id}")
async def delete_project(
    project_id: int,
    current: User = Depends(require_permission("project:write")),
    db: AsyncSession = Depends(get_db),
):
    """删除项目，并级联清掉名下全部派生数据（用例 / 接口 / 报告 / 磁盘产物…）。

    级联为什么必须写在代码里而不是交给外键：见 services/project_purge 模块注释
    （SQLite 不开 foreign_keys，DB 级 ondelete 是死的，且被删的 id 会被复用）。
    """
    await _load_project(db, project_id, current, write=True)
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
    current: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
):
    """环境列表。"""
    await _load_project(db, project_id, current, write=False)
    result = await db.execute(
        select(Environment).where(Environment.project_id == project_id).order_by(Environment.id)
    )
    return result.scalars().all()


@router.post("/{project_id}/environments", response_model=EnvOut)
async def create_env(
    project_id: int,
    data: EnvCreate,
    current: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新增环境。"""
    await _load_project(db, project_id, current, write=True)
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
    current: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新环境。"""
    env = await _load_env_project(db, env_id, current, write=True)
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
    current: User = Depends(require_permission("env:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除环境。"""
    env = await _load_env_project(db, env_id, current, write=True)
    await db.delete(env)
    return {"code": 200, "message": "已删除", "data": {"id": env_id}}
