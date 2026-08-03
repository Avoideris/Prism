"""用户与角色模型（RBAC）。"""
from sqlalchemy import Boolean, ForeignKey, String, Table, Column
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin

# 用户-角色多对多关联表
user_role = Table(
    "user_role",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)


class User(IDMixin, TimestampMixin, Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    nickname: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)

    roles: Mapped[list["Role"]] = relationship(
        secondary=user_role, back_populates="users", lazy="selectin"
    )


class Role(IDMixin, TimestampMixin, Base):
    __tablename__ = "roles"

    name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 权限用逗号分隔的字符串存储（简化 MVP），如 "project:read,project:write"
    permissions: Mapped[str | None] = mapped_column(String(2000), nullable=True)

    users: Mapped[list["User"]] = relationship(
        secondary=user_role, back_populates="roles", lazy="selectin"
    )


class Menu(IDMixin, TimestampMixin, Base):
    """菜单（树形）。parent_id 为空表示挂顶层。

    - path: 前端路由（如 /project/list），叶子必填，分组为空
    - page_key: 注册表键（如 project.list），用于前端绑定已存在的页面组件
    - icon: Lucide 图标名字符串（如 LayoutDashboard），前端 IconByName 解析
    - sort_order: 同级排序，越小越靠前
    - required_permission: 见该权限才显示（复用 RBAC Role.permissions）；为空则所有人可见
    - is_visible: 是否在用户侧栏显示（管理员树始终可见，便于取消隐藏）
    """

    __tablename__ = "menus"

    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("menus.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(64))
    path: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    page_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sort_order: Mapped[int] = mapped_column(default=0, index=True)
    required_permission: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_visible: Mapped[bool] = mapped_column(Boolean, default=True)

    # 注：不定义 parent/children relationship。async 下的自引用 selectin 懒加载易触发
    # MissingGreenlet；树形装配改在路由层平铺查询后用 Python 构建（见 api/v1/system.py）。
