"""用户与认证相关 Pydantic schemas。"""
from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, field_validator
# pydantic 2.6.4 未在顶层导出 PydanticCustomError，它在 pydantic_core（实测 2.16.3）
from pydantic_core import PydanticCustomError
from typing import Annotated, Any, Literal


def _check_new_password(password: str) -> str:
    try:
        size = len(password.encode("utf-8"))
    except UnicodeEncodeError:
        raise PydanticCustomError("password_encoding", "必须是有效的 UTF-8 文本") from None
    if size > 72:
        raise PydanticCustomError("password_too_long", "最多 72 个 UTF-8 字节")
    return password


NewPassword = Annotated[str, AfterValidator(_check_new_password)]


class UserCreate(BaseModel):
    username: str
    email: EmailStr
    password: NewPassword
    nickname: str | None = None
    # 部门归属（0043）。不填则该用户无部门，其项目按"公共"处理。
    department_id: int | None = None


class UserLogin(BaseModel):
    username: str
    password: str


class TokenResp(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserUpdate(BaseModel):
    """更新用户的可写字段白名单。

    不包含 is_superuser：避免持 token 的用户把自己提权为超管；变更超管走 seed 或 DB 运维。
    """

    nickname: str | None = None
    # 部门归属（0043）。显式传 null = 移出部门（回到"公共"）。
    department_id: int | None = None
    email: EmailStr | None = None
    is_active: bool | None = None
    password: NewPassword | None = None


class PasswordChange(BaseModel):
    """修改自己的密码：原密码必填，服务端用它证明操作者确实是本人。"""

    old_password: str
    new_password: NewPassword


class UserRoleIn(BaseModel):
    """用户-角色绑定请求：给定一组 role_id，覆盖式设置。"""

    role_ids: list[int]


def _norm_data_scope(v: Any) -> str | None:
    """校验数据域取值。None / 空串 → None（表示"不改这一项"或存量未设置）。

    取值域与 app/core/scope.DATA_SCOPES 一致；这里用本地元组而非 import，
    是为了让 schemas 层不反向依赖 core（保持分层）。合法值：
    all / dept / dept_and_sub / self / custom。
    """
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return None
        if s in ("all", "dept", "dept_and_sub", "self", "custom"):
            return s
    # 用 PydanticCustomError 而非裸 ValueError：后者的 error 项把异常对象塞进 ctx，
    # 而 app/core/exceptions.py::_validation_exc 会把 exc.errors() 直接 json.dumps，
    # 于是"校验失败"被兜底成 500（实测）。PydanticCustomError 的 ctx 可 JSON 序列化，
    # 422 能正常回给前端。
    raise PydanticCustomError(
        "invalid_data_scope",
        "data_scope 必须是 all/dept/dept_and_sub/self/custom 之一",
    )


class RoleUpdate(BaseModel):
    """更新角色的可写字段白名单（code 不可改，避免绑定关系错位）。"""

    name: str | None = None
    description: str | None = None
    permissions: str | None = None
    # 数据域（0044）。None = 不改这一项（与其它字段同语义）。
    data_scope: str | None = None
    # custom 的部门白名单：JSON 数组文本或 list[int]，服务端统一存 JSON 文本。
    dept_ids: str | list[int] | None = None

    _v_scope = field_validator("data_scope", mode="before")(_norm_data_scope)


class RoleCreate(BaseModel):
    name: str
    code: str
    description: str | None = None
    permissions: str | None = None
    data_scope: str | None = None
    dept_ids: str | list[int] | None = None

    _v_scope = field_validator("data_scope", mode="before")(_norm_data_scope)


class RoleOut(BaseModel):
    id: int
    name: str
    code: str
    description: str | None
    permissions: str | None
    # 数据域（0044）：NULL = 存量角色，前端按"未设置"渲染（服务端读端兜底 self）。
    data_scope: str | None = None
    dept_ids: str | None = None

    model_config = ConfigDict(from_attributes=True)


class RoleBrief(BaseModel):
    """嵌入 UserOut 的精简角色视图，含权限供前端隐藏菜单。"""

    id: int
    name: str
    code: str
    permissions: str | None
    # 仅供参考展示；dept_ids 不进精简视图。
    data_scope: str | None = None

    model_config = ConfigDict(from_attributes=True)


class UserOut(BaseModel):
    department_id: int | None = None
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

    唯一权威来源是 settings.MAX_UPLOAD_SIZE_MB（执行点在 core/uploads.py），本模型是给前端读的出口。
    """

    max_upload_size_mb: int
    max_upload_size_bytes: int
