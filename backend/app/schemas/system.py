"""用户与认证相关 Pydantic schemas。"""
from pydantic import BaseModel, ConfigDict, EmailStr
from typing import Literal


class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: str
    nickname: str | None = None


class UserLogin(BaseModel):
    username: str
    password: str


class TokenResp(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserUpdate(BaseModel):
    """更新用户的可写字段白名单。

    安全约束：**不包含 is_superuser**。超管身份不通过本接口授予，
    避免任意持有 token 的用户把自己提权为超管（历史漏洞：payload 为裸 dict
    且白名单含 is_superuser）。如需变更超管，走 seed 或 DB 运维流程。
    """

    nickname: str | None = None
    email: EmailStr | None = None
    is_active: bool | None = None
    password: str | None = None


class UserRoleIn(BaseModel):
    """用户-角色绑定请求：给定一组 role_id，覆盖式设置。"""

    role_ids: list[int]


class RoleUpdate(BaseModel):
    """更新角色的可写字段白名单（code 不可改，避免绑定关系错位）。"""

    name: str | None = None
    description: str | None = None
    permissions: str | None = None


class RoleCreate(BaseModel):
    name: str
    code: str
    description: str | None = None
    permissions: str | None = None


class RoleOut(BaseModel):
    id: int
    name: str
    code: str
    description: str | None
    permissions: str | None

    model_config = ConfigDict(from_attributes=True)


class RoleBrief(BaseModel):
    """嵌入 UserOut 的精简角色视图，含权限供前端隐藏菜单。"""

    id: int
    name: str
    code: str
    permissions: str | None

    model_config = ConfigDict(from_attributes=True)


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    nickname: str | None
    is_active: bool
    is_superuser: bool
    roles: list[RoleBrief] = []

    model_config = ConfigDict(from_attributes=True)


# ==================== 菜单（动态导航树） ====================
class MenuBase(BaseModel):
    parent_id: int | None = None
    title: str
    path: str | None = None
    page_key: str | None = None
    icon: str | None = None
    sort_order: int = 0
    required_permission: str | None = None
    is_visible: bool = True


class MenuCreate(MenuBase):
    pass


class MenuOut(MenuBase):
    id: int
    children: list["MenuOut"] = []

    model_config = ConfigDict(from_attributes=True)


class MenuMove(BaseModel):
    """菜单移动请求。四种语义：上移/下移/变为前一兄弟的子菜单/提为顶层。"""

    direction: Literal["up", "down", "to_child", "to_root"]


class UploadLimits(BaseModel):
    """上传上限（给前端做上传前预检用）。

    上限的**唯一权威来源**是 `settings.MAX_UPLOAD_SIZE_MB`，执行点在
    `core/uploads.py` 的两个助手。前端曾把 100 写死在自己身上——后端调高上限时
    前端仍会把用户拦住（功能性错误，不只是提示不准）。这个模型就是给前端读的出口。
    """

    max_upload_size_mb: int
    max_upload_size_bytes: int
