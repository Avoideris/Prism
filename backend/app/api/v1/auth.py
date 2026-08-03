"""认证与授权 API 路由。"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.database import get_db
from app.models.system import User
from app.schemas.system import TokenResp, UserCreate, UserLogin, UserOut

router = APIRouter(prefix="/auth", tags=["认证"])
security = HTTPBearer()


async def get_current_user_dep(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    """依赖注入：从 JWT Bearer 令牌解析当前用户。"""
    payload = decode_access_token(credentials.credentials)
    if not payload:
        raise UnauthorizedError("无效或过期的令牌")

    user_id = payload.get("sub")
    if user_id is None:
        raise UnauthorizedError("令牌缺少主体")

    user = await db.get(User, int(user_id))
    if not user or not user.is_active:
        raise UnauthorizedError("用户不存在或已禁用")
    return user


def require_permission(perm: str):
    """RBAC 权限依赖工厂：叠加在 get_current_user_dep 之上。

    - 超级管理员直通（所有权限）。
    - 否则检查用户所绑角色的 permissions（逗号分隔串，如 "project:read,system:write"）
      是否包含目标 perm。无权抛 403。

    用法::

        @router.delete(..., dependencies=[Depends(require_permission("system:user:write"))])
    """
    from fastapi import Depends

    async def _checker(current: User = Depends(get_current_user_dep)) -> User:
        if current.is_superuser:
            return current
        owned = set()
        for role in current.roles or []:
            ps = (role.permissions or "").split(",")
            owned.update(p.strip() for p in ps if p.strip())
        if perm in owned:
            return current
        raise ForbiddenError(f"无权限：{perm}")

    return _checker


@router.post("/register", response_model=UserOut)
async def register(data: UserCreate, db: AsyncSession = Depends(get_db)):
    """用户注册。"""
    stmt = select(User).where(
        (User.username == data.username) | (User.email == data.email)
    )
    existing = await db.scalar(stmt)
    if existing:
        raise HTTPException(status_code=409, detail="用户名或邮箱已存在")

    user = User(
        username=data.username,
        email=data.email,
        hashed_password=hash_password(data.password),
        nickname=data.nickname,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return user


@router.post("/login", response_model=TokenResp)
async def login(data: UserLogin, db: AsyncSession = Depends(get_db)):
    """用户登录，返回 JWT。"""
    stmt = select(User).where(User.username == data.username)
    user = await db.scalar(stmt)

    if not user or not verify_password(data.password, user.hashed_password):
        raise UnauthorizedError("用户名或密码错误")
    if not user.is_active:
        raise UnauthorizedError("账号已禁用")

    token = create_access_token(subject=user.id)
    return TokenResp(access_token=token)


@router.get("/me", response_model=UserOut)
async def get_current_user_info(current_user: User = Depends(get_current_user_dep)):
    """获取当前登录用户信息。"""
    return current_user
