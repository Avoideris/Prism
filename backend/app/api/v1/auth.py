"""认证与授权 API 路由。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import ACTOR_ANONYMOUS, ACTOR_USER, mark_audit
from app.core.exceptions import (
    BadRequestError,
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
    hash_password,
    password_fingerprint,
    verify_password,
)
from app.database import get_db
from app.models.system import User
from app.schemas.system import PasswordChange, TokenResp, UserLogin, UserOut

router = APIRouter(prefix="/auth", tags=["认证"])
class _PrismBearer(HTTPBearer):
    async def __call__(self, request: Request) -> HTTPAuthorizationCredentials:
        credentials = await super().__call__(request)
        if credentials is not None:
            return credentials
        # Preserve the pre-upgrade response for missing or non-Bearer credentials.
        raise HTTPException(status_code=403, detail="Not authenticated")


security = _PrismBearer(auto_error=False, scheme_name="HTTPBearer")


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
    # 改密码即吊销旧令牌：拿当前口令散列的摘要跟令牌里那个比，对不上说明这令牌是改密码之前签的。
    # 令牌里没有 pv 的是本次改动之前签发的，一并作废（部署后所有人重登一次）。
    if payload.get("pv") != password_fingerprint(user.hashed_password):
        raise UnauthorizedError("密码已修改，请重新登录")
    # 把认证结果写进日志上下文：访问日志那行因此能带上"是谁"。写在这里而非中间件（中间件在认证前跑）；
    # 只放 id 不放用户名（日志长期留存，id 才是稳定主键）
    user_id_var.set(str(user.id))
    # 用户名另走 user_name_var：不进日志行，只供审计落"当时的名字快照"（改名/删号后审计仍读得懂）
    user_name_var.set(user.username)
    return user


def require_permission(perm: str, *, aliases: tuple[str, ...] = ()):
    """RBAC 权限依赖工厂：叠加在 get_current_user_dep 之上。

    - 超级管理员直通（所有权限）。
    - 否则检查用户所绑角色的 permissions（逗号分隔串，如 "project:read,system:write"）
      是否包含目标 perm。无权抛 403。
    - aliases 用于兼容期：旧点与新点任一命中即放行。

    用法::

        @router.delete(..., dependencies=[Depends(require_permission("system:user:write"))])
    """
    from fastapi import Depends

    accept = {perm, *aliases}

    async def _checker(current: User = Depends(get_current_user_dep)) -> User:
        if current.is_superuser:
            return current
        owned = set()
        for role in current.roles or []:
            ps = (role.permissions or "").split(",")
            owned.update(p.strip() for p in ps if p.strip())
        if owned & accept:
            return current
        raise ForbiddenError(f"无权限：{perm}")

    # 把权限点挂回检查函数：路由覆盖审计与排障时能直接从 app.routes 读出"这条路由要什么权限"，不必反推闭包
    _checker.required_permission = perm  # type: ignore[attr-defined]

    _checker.accepted_permissions = sorted(accept)  # type: ignore[attr-defined]
    return _checker


# 不提供开放注册端点：本平台是内部系统，建号统一走 POST /system/users（require_permission("user:manage") 管控）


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
            # 认证没成功记 anonymous；试的是哪个账号记在 actor_name（"有人在猜用户名"靠这一列看出来）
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
            # 口令对、身份认出、只是账号停用 → 记成 user 而非 anonymous，否则"被停用账号仍在被尝试登录"这条线索就丢了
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
    # pv 跟着口令走：改密码后这个值变了，旧令牌自然全部失效（见 get_current_user_dep）
    token = create_access_token(
        subject=user.id,
        extra={"pv": password_fingerprint(user.hashed_password)},
    )
    return TokenResp(access_token=token)


@router.get("/me", response_model=UserOut)
async def get_current_user_info(current_user: User = Depends(get_current_user_dep)):
    """获取当前登录用户信息。"""
    return current_user


@router.post("/change-password")
async def change_password(
    data: PasswordChange,
    request: Request,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """修改**当前登录用户自己**的密码，必须提供原密码。

    与原「用户管理里重置密码」的区别：那条路要 user:manage 权限、管理员可改别人；
    这条只作用于自己，且拿不出原密码就改不了 —— 否则任何拿到 token 的人都等于能换绑账号。
    更新口令散列会使旧令牌里的口令指纹失效；前端登出同时清理本地会话。
    """
    if not verify_password(data.old_password, current.hashed_password):
        mark_audit(
            request,
            action="auth.change_password",
            actor_type=ACTOR_USER,
            actor_id=current.id,
            actor_name=current.username,
            summary=f"修改密码被拒（原密码错误）：{current.username}",
            detail={"reason": "bad_old_password"},
        )
        raise BadRequestError("原密码错误")

    if len(data.new_password) < 6:
        raise BadRequestError("新密码至少 6 位")
    if data.new_password == data.old_password:
        raise BadRequestError("新密码不能与原密码相同")

    current.hashed_password = hash_password(data.new_password)
    await db.flush()
    mark_audit(
        request,
        action="auth.change_password",
        actor_type=ACTOR_USER,
        actor_id=current.id,
        actor_name=current.username,
        summary=f"修改密码：{current.username}",
        detail={"fields": ["password"]},
    )
    return {"ok": True}
