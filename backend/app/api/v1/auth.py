"""认证与授权 API 路由。"""
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ACTOR_ANONYMOUS, ACTOR_USER, mark_audit
from app.core.exceptions import (
    ForbiddenError,
    TooManyRequestsError,
    UnauthorizedError,
)
from app.core.logging import user_id_var, user_name_var
from app.core.ratelimit import (
    check_login_allowed,
    client_ip,
    record_failure,
    record_success,
)
from app.core.security import (
    create_access_token,
    decode_access_token,
    verify_password,
)
from app.database import get_db
from app.models.system import User
from app.schemas.system import TokenResp, UserLogin, UserOut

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
    # 把认证结果写进日志上下文（§1.12a）：访问日志那一行因此能带上"是谁"。
    # 写在这里而不是中间件里 —— 中间件在认证之前跑，那时还不知道用户；
    # 而它是**纯 ASGI** 中间件、与这里同一个 task，所以这个写回得去（见 core/logging.py）。
    # 只放 id 不放用户名：日志是长期留存物，用户名改了以后对不上，id 才是稳定主键。
    user_id_var.set(str(user.id))
    # 用户名另走一个变量（§1.12b）：它不进日志行，只供操作审计落"当时的名字快照" ——
    # 用户改名或删号后，那条审计记录仍要让人读得懂。见 core/logging.user_name_var。
    user_name_var.set(user.username)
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

    # 把权限点挂回检查函数：路由覆盖审计（tests/test_rbac_guards.py）与排障时
    # 能直接从 app.routes 读出"这条路由到底要什么权限"，不必反推闭包。
    _checker.required_permission = perm  # type: ignore[attr-defined]
    return _checker


# 不提供开放注册端点：本平台是内部系统，建号统一走
# POST /system/users（require_permission("user:manage") 管控）。
# 历史上这里有个无鉴权的 /auth/register，任何能访问 API 的人都能自建账号，
# 且前端从无入口，已于 2026-08-10 删除。


@router.post("/login", response_model=TokenResp)
async def login(data: UserLogin, request: Request, db: AsyncSession = Depends(get_db)):
    """用户登录，返回 JWT。

    连续失败会触发限流：没有它，这个端点就是个可以无限次尝试的口令预言机。

    三条路径**都**留操作审计（§1.12b），且都在 `raise` **之前**标注 —— 中间件读的是
    `scope["state"]`，它不随异常回滚，所以"没做成"的那些同样留得下语义，
    而登录失败/被限流恰恰是审计里最该有的那几条。`detail` 里**只有原因码，
    没有口令**：`mark_audit` 还会再按敏感键名兜一层，但第一道防线是不写进去。
    """
    ip = client_ip(request)
    wait = await check_login_allowed(data.username, ip)
    if wait is not None:
        mark_audit(
            request,
            action="auth.login",
            actor_type=ACTOR_ANONYMOUS,
            actor_name=data.username,
            summary=f"登录被限流：{data.username}",
            detail={"reason": "rate_limited", "wait_seconds": wait},
        )
        raise TooManyRequestsError(f"登录失败次数过多，请在 {wait} 秒后重试")

    stmt = select(User).where(User.username == data.username)
    user = await db.scalar(stmt)

    if not user or not verify_password(data.password, user.hashed_password):
        # 用户名不存在也计数：否则"不计数"本身就成了枚举有效用户名的信道。
        await record_failure(data.username, ip)
        mark_audit(
            request,
            action="auth.login",
            # 认证没成功，所以是 anonymous；试的是哪个账号记在 actor_name 里 ——
            # "有人在猜哪些用户名"正是要靠这一列看出来的。
            actor_type=ACTOR_ANONYMOUS,
            actor_name=data.username,
            summary=f"登录失败：{data.username}",
            detail={"reason": "bad_credentials"},
        )
        raise UnauthorizedError("用户名或密码错误")
    if not user.is_active:
        # 禁用账号同样计数：口令已经猜对了，这条路不该比正常登录好走。
        await record_failure(data.username, ip)
        mark_audit(
            request,
            action="auth.login",
            # 口令是对的、身份认出来了，只是账号被停用 —— 记成 user 而不是 anonymous，
            # 否则"某个被停用的账号还在被尝试登录"这条线索就丢了。
            actor_type=ACTOR_USER,
            actor_id=user.id,
            actor_name=user.username,
            summary=f"登录被拒（账号已禁用）：{user.username}",
            detail={"reason": "disabled"},
        )
        raise UnauthorizedError("账号已禁用")

    await record_success(data.username, ip)
    mark_audit(
        request,
        action="auth.login",
        actor_type=ACTOR_USER,
        actor_id=user.id,
        actor_name=user.username,
        summary=f"登录成功：{user.username}",
    )
    token = create_access_token(subject=user.id)
    return TokenResp(access_token=token)


@router.get("/me", response_model=UserOut)
async def get_current_user_info(current_user: User = Depends(get_current_user_dep)):
    """获取当前登录用户信息。"""
    return current_user
