"""系统管理 API：用户 + 角色 + 菜单 CRUD。

写操作**全部**打操作审计（§1.12b）：这一域改的是"谁能做什么"，是审计里最该有的
那类记录。`mark_audit` 只补语义字段（action / target / summary / detail），
落库由 `core.audit.AuditMiddleware` 统一做 —— 端点里**不要**自己 `db.add(AuditLog)`。
`detail` 里只放**字段名**，绝不放字段值（`UserCreate` / `UserUpdate` 带着口令）。
"""
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep, require_permission
from app.config import settings
from app.core.audit import mark_audit
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.security import hash_password
from app.database import get_db
from app.models.system import Menu, Role, User, user_role
from app.schemas.system import (
    MenuCreate,
    MenuMove,
    MenuOut,
    RoleCreate,
    RoleOut,
    RoleUpdate,
    UploadLimits,
    UserCreate,
    UserOut,
    UserRoleIn,
    UserUpdate,
)

router = APIRouter(prefix="/system", tags=["系统管理"])


# ==================== 部门（0043） ====================
class DeptCreate(BaseModel):
    name: str
    description: str | None = None
    sort_order: int = 0


class DeptUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    sort_order: int | None = None


class DeptOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    sort_order: int = 0

    model_config = ConfigDict(from_attributes=True)


@router.get("/departments", response_model=list[DeptOut])
async def list_departments(
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """部门列表：登录即可读（用户表单要下拉选部门，不该再卡权限）。"""
    from app.models.system import Department

    result = await db.execute(
        select(Department).order_by(Department.sort_order.asc(), Department.id.asc())
    )
    return result.scalars().all()


@router.post("/departments", response_model=DeptOut,
    dependencies=[Depends(require_permission("user:manage"))])
async def create_department(
    data: DeptCreate,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建部门。权限点复用 user:manage（部门就是用户属性，不值得单独立点）。"""
    from app.models.system import Department

    exists = await db.scalar(select(Department).where(Department.name == data.name.strip()))
    if exists:
        raise HTTPException(status_code=400, detail="部门名已存在")
    obj = Department(name=data.name.strip(), description=data.description, sort_order=data.sort_order)
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request, action="dept.create", target_type="department", target_id=obj.id,
        summary=f"新建部门 {obj.name}",
    )
    return obj


@router.put("/departments/{dept_id}", response_model=DeptOut,
    dependencies=[Depends(require_permission("user:manage"))])
async def update_department(
    dept_id: int,
    data: DeptUpdate,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    from app.models.system import Department

    obj = await db.get(Department, dept_id)
    if not obj:
        raise NotFoundError("部门不存在")
    d = data.model_dump(exclude_unset=True)
    if d.get("name"):
        dup = await db.scalar(select(Department).where(Department.name == d["name"].strip(), Department.id != dept_id))
        if dup:
            raise HTTPException(status_code=400, detail="部门名已存在")
    for key in ("name", "description", "sort_order"):
        if key in d and d[key] is not None:
            setattr(obj, key, d[key])
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request, action="dept.update", target_type="department", target_id=obj.id,
        summary=f"更新部门 {obj.name}", detail={"fields": sorted(d.keys())},
    )
    return obj


@router.delete("/departments/{dept_id}",
    dependencies=[Depends(require_permission("user:manage"))])
async def delete_department(
    dept_id: int,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除部门。用户/项目上的 department_id 置 NULL（不级联删人，靠下次编辑重选）。"""
    from app.models.system import Department

    obj = await db.get(Department, dept_id)
    if not obj:
        raise NotFoundError("部门不存在")
    from sqlalchemy import update
    await db.execute(update(User).where(User.department_id == dept_id).values(department_id=None))
    from app.models.project import Project
    await db.execute(update(Project).where(Project.department_id == dept_id).values(department_id=None))
    await db.delete(obj)
    mark_audit(
        request, action="dept.delete", target_type="department", target_id=dept_id,
        summary=f"删除部门 {obj.name}",
    )
    return {"code": 200, "message": "已删除", "data": {"id": dept_id}}


# ==================== 用户 ====================
@router.get("/users", response_model=list[UserOut],
    dependencies=[Depends(require_permission("user:manage"))])
async def list_users(
    keyword: str | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用户列表。需 user:manage —— 账号清单属敏感信息，不对普通用户开放。"""
    stmt = select(User)
    if keyword:
        stmt = stmt.where(User.username.contains(keyword))
    result = await db.execute(stmt.order_by(User.id.desc()))
    return result.scalars().all()


# 权限点统一用 user:manage（前端 permissions.ts 可分配）；原 system:admin 不在前端清单内，等价"仅超管"
@router.post("/users", response_model=UserOut,
    dependencies=[Depends(require_permission("user:manage"))])
async def create_user(
    data: UserCreate,
    request: Request,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建用户。"""
    exists = await db.scalar(
        select(User).where((User.username == data.username) | (User.email == data.email))
    )
    if exists:
        mark_audit(
            request,
            action="user.create",
            target_type="user",
            summary=f"新建用户被拒（用户名或邮箱已存在）：{data.username}",
            detail={"reason": "duplicate", "username": data.username},
        )
        raise HTTPException(status_code=409, detail="用户名或邮箱已存在")
    obj = User(
        username=data.username,
        email=data.email,
        hashed_password=hash_password(data.password),
        nickname=data.nickname,
        department_id=data.department_id,
    )
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request,
        action="user.create",
        target_type="user",
        target_id=obj.id,
        summary=f"新建用户：{obj.username}",
        # 只记字段名不记值：`data` 里带着明文口令。
        detail={"username": obj.username},
    )
    return obj


@router.put("/users/{user_id}", response_model=UserOut,
    dependencies=[Depends(require_permission("user:manage"))])
async def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新用户（昵称/邮箱/启用状态/密码）。

    安全约束（修复提权漏洞）：
    - 需 user:manage 权限，不再是"有 token 即可"。
    - payload 走 UserUpdate schema，**is_superuser 不在可写字段内**。
    - 禁止禁用自己，避免管理员误锁死自身账号。
    - 目标是超管时，仅超管可改，防止普通管理员重置超管密码夺权。
    """
    obj = await db.get(User, user_id)
    if not obj:
        raise NotFoundError("用户不存在")

    if obj.is_superuser and not current.is_superuser:
        mark_audit(
            request,
            action="user.update",
            target_type="user",
            target_id=user_id,
            summary=f"改超管被拒（操作者非超管）：{obj.username}",
            detail={"reason": "not_superuser"},
        )
        raise ForbiddenError("无权修改超级管理员")

    data = payload.model_dump(exclude_unset=True)

    if data.get("is_active") is False and user_id == current.id:
        raise HTTPException(status_code=400, detail="不能禁用当前登录用户")

    for key in ("nickname", "email", "is_active"):
        if key in data and data[key] is not None:
            setattr(obj, key, data[key])
    # department_id 单独处理：上面那组只写"非 None"，而"移出部门"正是显式传 null，
    # 混进那个循环会被当成"没改"。exclude_unset 保证只有客户端真传了才进来。
    if "department_id" in data:
        obj.department_id = data["department_id"]
    if data.get("password"):
        obj.hashed_password = hash_password(data["password"])
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request,
        action="user.update",
        target_type="user",
        target_id=obj.id,
        summary=f"更新用户：{obj.username}",
        # 只记改了哪些字段：口令本身绝不入审计，但"改过口令"必须留痕，是"账号是否被动过"最直接的线索
        detail={"fields": sorted(data.keys()), "username": obj.username},
    )
    return obj


@router.delete("/users/{user_id}",
    dependencies=[Depends(require_permission("user:manage"))])
async def delete_user(
    user_id: int,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除用户（不允许删除自己，非超管不可删超管）。"""
    if user_id == current.id:
        raise HTTPException(status_code=400, detail="不能删除当前登录用户")
    obj = await db.get(User, user_id)
    if not obj:
        raise NotFoundError("用户不存在")
    if obj.is_superuser and not current.is_superuser:
        mark_audit(
            request,
            action="user.delete",
            target_type="user",
            target_id=user_id,
            summary=f"删超管被拒（操作者非超管）：{obj.username}",
            detail={"reason": "not_superuser"},
        )
        raise ForbiddenError("无权删除超级管理员")
    # 先取名字再删：db.delete + commit 后 ORM 对象变已删除状态，再取属性会抛
    username = obj.username
    await db.delete(obj)
    mark_audit(
        request,
        action="user.delete",
        target_type="user",
        target_id=user_id,
        summary=f"删除用户：{username}",
        # 用户名进审计：用户行删掉后，actor_name/detail 是唯一还能说清"被删的是谁"的地方（审计不给 id 加外键）
        detail={"username": username},
    )
    return {"code": 200, "message": "已删除", "data": {"id": user_id}}


# ==================== 用户-角色绑定 ====================
@router.get("/users/{user_id}/roles", response_model=list[RoleOut],
    dependencies=[Depends(require_permission("user:manage"))])
async def list_user_roles(
    user_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """查询用户已绑定的角色。"""
    user = await db.get(User, user_id)
    if not user:
        raise NotFoundError("用户不存在")
    # User.roles 是 selectin relationship
    return user.roles or []


@router.put("/users/{user_id}/roles", response_model=list[RoleOut],
    dependencies=[Depends(require_permission("user:manage"))])
async def set_user_roles(
    user_id: int,
    payload: UserRoleIn,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """覆盖式设置用户角色（绑定/解绑）。

    权限点统一为 user:manage（原 system:user:write 不在前端可分配清单里，
    手写的内联校验等价于"仅超管"，已改为复用 require_permission 工厂）。
    超管的角色仅超管可改。

    这是**最该被审计**的一条：它直接改"谁能做什么"。`detail` 里同时记
    `before` / `after` 两组角色 id —— 只记 after 的话，"他把谁提上来了"读不出来。
    """
    user = await db.get(User, user_id)
    if not user:
        raise NotFoundError("用户不存在")

    if user.is_superuser and not current.is_superuser:
        mark_audit(
            request,
            action="user.set_roles",
            target_type="user",
            target_id=user_id,
            summary=f"改超管角色被拒（操作者非超管）：{user.username}",
            detail={"reason": "not_superuser"},
        )
        raise ForbiddenError("无权修改超级管理员的角色")

    # 覆盖式：先清旧绑定，再插新绑定。改动前的绑定要在删之前取出来（见 detail 注释）。
    before = sorted(r.id for r in (user.roles or []))

    # 校验 role_ids 都存在
    valid_ids: set[int] = set()
    if payload.role_ids:
        rows = await db.execute(select(Role).where(Role.id.in_(payload.role_ids)))
        valid_ids = {r.id for r in rows.scalars().all()}

    from sqlalchemy import delete as sa_delete, insert as sa_insert

    await db.execute(sa_delete(user_role).where(user_role.c.user_id == user_id))
    if valid_ids:
        await db.execute(
            sa_insert(user_role),
            [{"user_id": user_id, "role_id": rid} for rid in valid_ids],
        )
    await db.flush()

    # 重新加载角色返回（清掉 identity map 里的旧关系）
    await db.refresh(user, attribute_names=["roles"])
    after = sorted(r.id for r in (user.roles or []))
    mark_audit(
        request,
        action="user.set_roles",
        target_type="user",
        target_id=user_id,
        summary=f"设置用户角色：{user.username}",
        detail={"username": user.username, "before": before, "after": after},
    )
    return user.roles or []


# ==================== 角色 ====================

def _norm_dept_ids(v) -> str | None:
    """把入参 dept_ids（list[int] / JSON 文本 / 逗号串 / None）归一成 JSON 文本或 None。

    存库格式统一为 JSON 数组文本（如 "[1,3]"），读端 app/core/scope.dept_ids_of 按同格式解析，
    避免"有时存 list 有时存串"导致判据分叉。重复项去重并保序；坏元素丢弃（不放大权限）。
    """
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
        except (ValueError, TypeError):
            parsed = s.split(",")
        v = parsed if isinstance(parsed, (list, tuple)) else [parsed]
    if not isinstance(v, (list, tuple)):
        raise HTTPException(status_code=422, detail="dept_ids 必须是部门 id 数组")
    out: list[int] = []
    for item in v:
        try:
            i = int(item)
        except (TypeError, ValueError):
            continue
        if i not in out:
            out.append(i)
    return json.dumps(out) if out else None


# 数据域取值域：与 schemas/system._norm_data_scope 及 core/scope.DATA_SCOPES 一致
_DATA_SCOPES = ("all", "dept", "dept_and_sub", "self", "custom")


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """角色列表。仅需登录 —— 用户管理页分配角色时要读它，不宜锁到 role:manage。"""
    result = await db.execute(select(Role).order_by(Role.id.desc()))
    return result.scalars().all()


@router.post("/roles", response_model=RoleOut,
    dependencies=[Depends(require_permission("role:manage"))])
async def create_role(
    data: RoleCreate,
    request: Request,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建角色。需 role:manage —— 否则任意用户可自建角色赋任意权限串。"""
    exists = await db.scalar(select(Role).where(Role.code == data.code))
    if exists:
        mark_audit(
            request,
            action="role.create",
            target_type="role",
            summary=f"新建角色被拒（编码已存在）：{data.code}",
            detail={"reason": "duplicate", "code": data.code},
        )
        raise HTTPException(status_code=409, detail="角色编码已存在")
    fields = data.model_dump()
    # dept_ids 归一成 JSON 文本；且只在 data_scope=custom 时保留（其余取值下它无意义，
    # 留着会让"改回 dept 后白名单还在"变成一颗静默的哑弹）。
    fields["dept_ids"] = _norm_dept_ids(fields.pop("dept_ids", None))
    if fields.get("data_scope") != "custom":
        fields["dept_ids"] = None
    obj = Role(**fields)
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request,
        action="role.create",
        target_type="role",
        target_id=obj.id,
        summary=f"新建角色：{obj.name}",
        # 权限串进审计：新建一个"带哪些权限点"的角色，本身就是权限变更动作。
        detail={"code": obj.code, "permissions": obj.permissions},
    )
    return obj


@router.put("/roles/{role_id}", response_model=RoleOut,
    dependencies=[Depends(require_permission("role:manage"))])
async def update_role(
    role_id: int,
    payload: RoleUpdate,
    request: Request,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新角色（名称/描述/权限）。code 不可改，避免既有绑定错位。"""
    obj = await db.get(Role, role_id)
    if not obj:
        raise NotFoundError("角色不存在")
    data = payload.model_dump(exclude_unset=True)
    # 改动前的权限串先取出来：只记 after 读不出"原来有什么权限"，而"权限被悄悄加了一项"正是审计要回答的
    permissions_before = obj.permissions
    # 数据域改动同样进审计：把角色的数据域从 dept 改成 all 是**放大可见范围**的动作。
    scope_before = (obj.data_scope, obj.dept_ids)
    for key in ("name", "description", "permissions"):
        if key in data and data[key] is not None:
            setattr(obj, key, data[key])
    # 数据域（0044）：data_scope 显式给值才改（None 表示"不改"）；dept_ids 跟着一起归一并落库。
    if data.get("data_scope") is not None:
        scope = data["data_scope"]
        if scope not in _DATA_SCOPES:
            raise HTTPException(status_code=422, detail="data_scope 取值非法")
        obj.data_scope = scope
    # dept_ids：显式传了才动它；且最终只在 scope=custom 时保留。
    target_scope = obj.data_scope
    if "dept_ids" in data:
        obj.dept_ids = _norm_dept_ids(data["dept_ids"])
    if target_scope != "custom":
        obj.dept_ids = None
    await db.flush()
    await db.refresh(obj)
    mark_audit(
        request,
        action="role.update",
        target_type="role",
        target_id=obj.id,
        summary=f"更新角色：{obj.name}",
        detail={
            "fields": sorted(data.keys()),
            "permissions_before": permissions_before,
            "permissions_after": obj.permissions,
            "data_scope_before": scope_before[0],
            "data_scope_after": obj.data_scope,
            "dept_ids_after": obj.dept_ids,
        },
    )
    return obj


@router.delete("/roles/{role_id}",
    dependencies=[Depends(require_permission("role:manage"))])
async def delete_role(
    role_id: int,
    request: Request,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除角色。"""
    obj = await db.get(Role, role_id)
    if not obj:
        raise NotFoundError("角色不存在")
    # 先取名字与权限再删：删完 ORM 对象上的属性会变成不可读（见 delete_user 同款注释）。
    code, name, permissions = obj.code, obj.name, obj.permissions
    await db.delete(obj)
    mark_audit(
        request,
        action="role.delete",
        target_type="role",
        target_id=role_id,
        summary=f"删除角色：{name}",
        detail={"code": code, "permissions": permissions},
    )
    return {"code": 200, "message": "已删除", "data": {"id": role_id}}


# ==================== 菜单 ====================
async def _descendant_ids(db: AsyncSession, root_id: int) -> set[int]:
    """收集某菜单自身及全部后代 id（用于防环校验）。平铺查询，避免 relationship 懒加载。"""
    result = await db.execute(select(Menu.id, Menu.parent_id))
    rows = result.all()
    children_map: dict[int | None, list[int]] = {}
    for row in rows:
        children_map.setdefault(row.parent_id, []).append(row.id)
    acc: set[int] = set()
    stack = [root_id]
    while stack:
        cur = stack.pop()
        if cur in acc:
            continue
        acc.add(cur)
        stack.extend(children_map.get(cur, []))
    return acc


async def _load_all_menus_flat(db: AsyncSession) -> list[Menu]:
    """平铺加载全部菜单行（不触发 relationship 懒加载，避免 async greenlet 问题）。"""
    result = await db.execute(select(Menu).order_by(Menu.sort_order))
    return list(result.scalars().all())


def _build_nested(flat: list[Menu]) -> list[dict]:
    """把平铺 Menu 行构造为带 children 的嵌套 dict 树。"""
    nodes: dict[int, dict] = {}
    for m in flat:
        nodes[m.id] = {
            "id": m.id,
            "parent_id": m.parent_id,
            "title": m.title,
            "path": m.path,
            "page_key": m.page_key,
            "icon": m.icon,
            "sort_order": m.sort_order,
            "required_permission": m.required_permission,
            "is_visible": m.is_visible,
            "children": [],
        }
    roots: list[dict] = []
    for m in flat:
        node = nodes[m.id]
        if m.parent_id is None or m.parent_id not in nodes:
            roots.append(node)
        else:
            nodes[m.parent_id]["children"].append(node)
    return roots


def _to_menu_out(node: dict) -> MenuOut:
    return MenuOut(
        id=node["id"],
        parent_id=node["parent_id"],
        title=node["title"],
        path=node["path"],
        page_key=node["page_key"],
        icon=node["icon"],
        sort_order=node["sort_order"],
        required_permission=node["required_permission"],
        is_visible=node["is_visible"],
        children=[_to_menu_out(c) for c in node["children"]],
    )


def _user_permissions(user: User) -> set[str]:
    """当前用户的权限并集（逗号分隔串）。"""
    owned: set[str] = set()
    for role in user.roles or []:
        for p in (role.permissions or "").split(","):
            p = p.strip()
            if p:
                owned.add(p)
    return owned


def _filter_visible(node: dict, perms: set[str], is_super: bool) -> dict | None:
    """按权限与可见性递归过滤嵌套 dict 树。

    - superuser：保留所有 is_visible 项（含其可见子项）
    - 普通用户：is_visible 且 (无 required_permission 或权限命中) 才保留
    - 分组若过滤后无可见子项则整组剔除
    返回过滤后的节点（含 children），或 None 表示应剔除。
    """
    if not node["is_visible"]:
        return None
    if not is_super and node["required_permission"] and node["required_permission"] not in perms:
        return None

    filtered_children: list[dict] = []
    for child in node["children"]:
        fc = _filter_visible(child, perms, is_super)
        if fc is not None:
            filtered_children.append(fc)

    node = {**node, "children": filtered_children}
    # 分组：至少有一个可见子项才保留；叶子（原本无子）直接保留
    if not filtered_children and (not node["page_key"] and not node["path"]):
        # 既无子又无页面 → 空分组，剔除
        return None
    return node


@router.get("/menus", response_model=list[MenuOut],
    dependencies=[Depends(require_permission("menu:read"))])
async def list_menus(
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """管理员菜单树（全量，含不可见/无权限项，带 children 嵌套）。"""
    flat = await _load_all_menus_flat(db)
    roots = _build_nested(flat)
    return [_to_menu_out(n) for n in roots]


@router.get("/menus/my-menu", response_model=list[MenuOut])
async def my_menu(
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """当前用户可见菜单树（已按 is_visible + RBAC 权限过滤，组内全空则剔除组）。"""
    flat = await _load_all_menus_flat(db)
    roots = _build_nested(flat)
    perms = _user_permissions(current)
    filtered: list[dict] = []
    for n in roots:
        fn = _filter_visible(n, perms, current.is_superuser)
        if fn is not None:
            filtered.append(fn)
    return [_to_menu_out(n) for n in filtered]


@router.post("/menus", response_model=MenuOut)
async def create_menu(
    data: MenuCreate,
    _: User = Depends(require_permission("menu:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建菜单。校验 parent_id 存在；叶子（有 path/page_key）不强制无 children。"""
    if data.parent_id is not None:
        parent = await db.get(Menu, data.parent_id)
        if not parent:
            raise NotFoundError("父菜单不存在")
    obj = Menu(**data.model_dump())
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return MenuOut(
        id=obj.id, parent_id=obj.parent_id, title=obj.title, path=obj.path,
        page_key=obj.page_key, icon=obj.icon, sort_order=obj.sort_order,
        required_permission=obj.required_permission, is_visible=obj.is_visible,
        children=[],
    )


@router.put("/menus/{menu_id}", response_model=MenuOut)
async def update_menu(
    menu_id: int,
    payload: dict,
    _: User = Depends(require_permission("menu:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新菜单。若改 parent_id 需防环（不能设为自身或自身后代）。"""
    obj = await db.get(Menu, menu_id, with_for_update=False)
    # selectin 关系：单独 get 不会预载 children，显式加载做防环
    if not obj:
        raise NotFoundError("菜单不存在")

    new_parent_id = payload.get("parent_id", obj.parent_id)
    if new_parent_id is not None and new_parent_id != obj.parent_id:
        # 防环：被移动菜单不能是新父亲的后代
        if new_parent_id == menu_id:
            raise HTTPException(status_code=400, detail="不能把菜单设为自身的子菜单")
        new_parent = await db.get(Menu, new_parent_id)
        if not new_parent:
            raise NotFoundError("父菜单不存在")
        # 防环方向：新父亲不能是被移动菜单自身或其后代，否则把父挂到自己孩子下会成环、整棵子树消失
        desc_ids = await _descendant_ids(db, menu_id)
        if new_parent_id in desc_ids:
            raise HTTPException(status_code=400, detail="不能把菜单移到自身后代下（成环）")

    for key in (
        "parent_id", "title", "path", "page_key", "icon",
        "sort_order", "required_permission", "is_visible",
    ):
        if key in payload:
            setattr(obj, key, payload[key])
    await db.flush()
    await db.refresh(obj)
    return MenuOut(
        id=obj.id, parent_id=obj.parent_id, title=obj.title, path=obj.path,
        page_key=obj.page_key, icon=obj.icon, sort_order=obj.sort_order,
        required_permission=obj.required_permission, is_visible=obj.is_visible,
        children=[],
    )


@router.delete("/menus/{menu_id}")
async def delete_menu(
    menu_id: int,
    _: User = Depends(require_permission("menu:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除菜单（含整棵子树，逐级删除以兼容未开启 FK 级联的 SQLite）。"""
    obj = await db.get(Menu, menu_id)
    if not obj:
        raise NotFoundError("菜单不存在")
    # 收集自身及全部后代 id，一并删除
    to_delete = await _descendant_ids(db, menu_id)
    for mid in to_delete:
        m = await db.get(Menu, mid)
        if m:
            await db.delete(m)
    return {"code": 200, "message": "已删除", "data": {"id": menu_id}}


@router.patch("/menus/{menu_id}/move", response_model=MenuOut)
async def move_menu(
    menu_id: int,
    payload: MenuMove,
    _: User = Depends(require_permission("menu:manage")),
    db: AsyncSession = Depends(get_db),
):
    """移动菜单。

    - up/down：与同级相邻 sibling 交换 sort_order
    - to_child：变为前一兄弟的子菜单（无前兄弟则不变），sort_order 置末
    - to_root：提为顶层（parent_id=null），sort_order 置末
    """
    obj = await db.get(Menu, menu_id)
    if not obj:
        raise NotFoundError("菜单不存在")

    direction = payload.direction
    # 取同级兄弟（按 sort_order）
    if obj.parent_id is None:
        sib_result = await db.execute(
            select(Menu).where(Menu.parent_id.is_(None)).order_by(Menu.sort_order)
        )
    else:
        sib_result = await db.execute(
            select(Menu).where(Menu.parent_id == obj.parent_id).order_by(Menu.sort_order)
        )
    siblings = list(sib_result.scalars().all())
    idx = next((i for i, s in enumerate(siblings) if s.id == menu_id), -1)
    if idx < 0:
        raise NotFoundError("同级定位失败")

    if direction == "up":
        if idx > 0:
            prev = siblings[idx - 1]
            obj.sort_order, prev.sort_order = prev.sort_order, obj.sort_order
    elif direction == "down":
        if idx < len(siblings) - 1:
            nxt = siblings[idx + 1]
            obj.sort_order, nxt.sort_order = nxt.sort_order, obj.sort_order
    elif direction == "to_child":
        if idx > 0:
            prev = siblings[idx - 1]
            obj.parent_id = prev.id
            # 若 prev 与 obj 同父亲且 prev 是叶子，这里仍允许挂为它的子菜单
            # 置为 prev 下最后一个
            child_result = await db.execute(
                select(Menu).where(Menu.parent_id == prev.id).order_by(Menu.sort_order)
            )
            child_count = len(list(child_result.scalars().all()))
            obj.sort_order = (child_count + 1) * 10
    elif direction == "to_root":
        if obj.parent_id is not None:
            obj.parent_id = None
            top_result = await db.execute(
                select(Menu).where(Menu.parent_id.is_(None)).order_by(Menu.sort_order)
            )
            top_count = len(list(top_result.scalars().all())) - 1  # 除自身
            obj.sort_order = (max(top_count, 0) + 1) * 10
    else:
        raise HTTPException(status_code=400, detail="未知移动方向")

    await db.flush()
    await db.refresh(obj)
    return MenuOut(
        id=obj.id, parent_id=obj.parent_id, title=obj.title, path=obj.path,
        page_key=obj.page_key, icon=obj.icon, sort_order=obj.sort_order,
        required_permission=obj.required_permission, is_visible=obj.is_visible,
        children=[],
    )


# ==================== 运行时上限 ====================
@router.get("/upload-limits", response_model=UploadLimits)
async def get_upload_limits(_: User = Depends(get_current_user_dep)):
    """上传上限，供前端上传前预检（**登录即可读，刻意不接权限守卫**）。

    四个上传入口（AI 对话 / 知识库文档 / 技能产物 / 技能包）都只要求登录，
    消费这个值的也是同一批人；挂上 `user:manage` 只会把真正要上传的人 403 掉。
    这里只是把 `settings.MAX_UPLOAD_SIZE_MB` 读出来，**不引入第二个上限来源**。
    """
    mb = settings.MAX_UPLOAD_SIZE_MB
    return UploadLimits(max_upload_size_mb=mb, max_upload_size_bytes=mb * 1024 * 1024)
