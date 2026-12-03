"""操作审计（§1.12b · PRD `OBS-01`）。

记录"谁改了权限 / 轮换 CI token / 登录失败"（PRD OBS-01 四件里的第三件）。

记录什么：每请求最多一条，由 AuditMiddleware 统一落盘，字段分两层：
- 信封（自动）：actor、method+path、status+outcome、ip/user_agent，以及 request_id/trace_id。
- 语义（端点显式标注）：action/target_type/target_id/summary/detail，端点调 mark_audit 写进 request.state。
写方法一律兜底（AUDIT_METHODS），端点标注只增强不做开关；显式标注可强制记录非写方法（如敏感的读）。

三条纪律：
1. 写入用独立会话，绝不复用业务 db（业务 rollback 会连审计一起回滚，而失败的操作最需要审计）。
2. 审计失败绝不反噬业务，但必须响亮（audit.write_failed 打 ERROR，静默吞掉比没有审计更危险）。
3. 不记请求体（会把口令/API Key 写进长期留存表）；端点给的 detail 还要过 redact_detail()。

复用 §1.12a 的 request_id_var/user_id_var/user_name_var；user_id 由 get_current_user_dep 写进
contextvar，本中间件在 await self.app 之后读，故必须注册在 RequestContextMiddleware 内层。
trace_id 只在执行队列链上有值（exec-<记录 id>），用于把审计行和那次执行串起来。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import log_event, request_id_var, trace_id_var, user_id_var

__all__ = [
    "ACTOR_ANONYMOUS",
    "ACTOR_CI_TOKEN",
    "ACTOR_RECORD_TOKEN",
    "ACTOR_SYSTEM",
    "ACTOR_TYPES",
    "ACTOR_USER",
    "AUDIT_METHODS",
    "AUDIT_STATE_KEY",
    "AuditMark",
    "AuditMiddleware",
    "OUTCOME_DENIED",
    "OUTCOME_FAILURE",
    "OUTCOME_SUCCESS",
    "OUTCOMES",
    "REDACTED",
    "build_entry",
    "mark_audit",
    "outcome_of",
    "purge_expired_audits",
    "redact_detail",
    "write_audit",
]

logger = logging.getLogger("atp.audit")

# ── 取值域（audit_logs 各列的合法值，唯一来源）──────────────────────────────
# 写方法才兜底审计；GET/HEAD/OPTIONS 不记（免被读请求淹没）。敏感的读由端点显式 mark_audit 强制记。
AUDIT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

ACTOR_USER = "user"
ACTOR_CI_TOKEN = "ci_token"
ACTOR_RECORD_TOKEN = "record_token"
ACTOR_ANONYMOUS = "anonymous"
ACTOR_SYSTEM = "system"

OUTCOME_SUCCESS = "success"
OUTCOME_DENIED = "denied"
OUTCOME_FAILURE = "failure"

#: 取值域集合 —— 查询接口拿它校验过滤参数，别在路由里再写一份字面量。
ACTOR_TYPES = frozenset(
    {ACTOR_USER, ACTOR_CI_TOKEN, ACTOR_RECORD_TOKEN, ACTOR_ANONYMOUS, ACTOR_SYSTEM}
)
OUTCOMES = frozenset({OUTCOME_SUCCESS, OUTCOME_DENIED, OUTCOME_FAILURE})

#: `scope["state"]` 里存本次请求审计标记的键（`request.state.audit`）。
AUDIT_STATE_KEY = "audit"

#: 401（没带/带错令牌）与 403（有身份但没权限）都算"被拒"——这两类正是越权试探的现场。
_DENIED_CODES = frozenset({401, 403})

# 敏感键名（小写子串匹配），命中则值整体替换成 REDACTED。按键名不按值：值形态无法穷举。
# 不收 "auth" 这种过短词，会误伤 "author"。
_SENSITIVE_KEYS = (
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "authorization", "cookie", "credential", "private_key", "access_key",
    "session_key", "signature",
)
REDACTED = "***"

DETAIL_MAX_CHARS = 4000
_PATH_MAX_CHARS = 512
_ACTION_MAX_CHARS = 64
_TARGET_MAX_CHARS = 64
_SUMMARY_MAX_CHARS = 255
_USER_AGENT_MAX_CHARS = 255


def _clip(value: Any, limit: int) -> str | None:
    """把值转成截断后的字符串（None 透传）。"""
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text[:limit]


def outcome_of(status_code: int) -> str:
    """由响应状态码判定结果。outcome 列的唯一来源。

    存这个可派生列是为了让"有没有人越权试探"变成 WHERE outcome='denied'。
    派生关系由 tests/test_audit.py 钉住。429 归 failure（"请求太多"不等于"想越权"）。
    """
    if 200 <= status_code < 400:
        return OUTCOME_SUCCESS
    if status_code in _DENIED_CODES:
        return OUTCOME_DENIED
    return OUTCOME_FAILURE


def _is_sensitive(key: str) -> bool:
    low = key.lower()
    return any(token in low for token in _SENSITIVE_KEYS)


def redact_detail(detail: Mapping[str, Any] | None) -> dict[str, Any]:
    """递归脱敏 detail：键名命中敏感词 → 值替换为 ***。嵌套字典/列表同样递归。"""
    if not detail:
        return {}
    out: dict[str, Any] = {}
    for key, value in detail.items():
        name = str(key)
        if _is_sensitive(name):
            out[name] = REDACTED
        elif isinstance(value, Mapping):
            out[name] = redact_detail(value)
        elif isinstance(value, (list, tuple)):
            out[name] = [
                redact_detail(item) if isinstance(item, Mapping) else item
                for item in value
            ]
        else:
            out[name] = value
    return out


def _dump_detail(detail: dict[str, Any]) -> str | None:
    """把脱敏后的 detail 序列化成 JSON；超限时打 WARNING 并只留截断标记。

    整段丢而非截断成半截 JSON（半截会让查询侧 json.loads 抛错）。
    """
    if not detail:
        return None
    text = json.dumps(detail, ensure_ascii=False, default=str)
    if len(text) <= DETAIL_MAX_CHARS:
        return text
    log_event(
        logger,
        logging.WARNING,
        "audit.detail_truncated",
        chars=len(text),
        limit=DETAIL_MAX_CHARS,
    )
    return json.dumps(
        {"_truncated": True, "_original_chars": len(text)}, ensure_ascii=False
    )


@dataclass
class AuditMark:
    """一次请求里"要不要记、记成什么"的可变标记。

    中间件进入时放进 scope["state"]["audit"]，端点用 mark_audit() 改写，中间件响应后读它落库。
    用共享可变对象而非端点自己写库，是为保证一次请求一条。
    """

    action: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    summary: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    actor_type: str | None = None
    actor_id: int | None = None
    actor_name: str | None = None
    #: 端点显式标注过 → 非写方法也记（见模块 docstring）。
    forced: bool = False


def mark_audit(
    request: Any,
    *,
    action: str | None = None,
    target_type: str | None = None,
    target_id: Any = None,
    summary: str | None = None,
    detail: Mapping[str, Any] | None = None,
    actor_type: str | None = None,
    actor_id: int | None = None,
    actor_name: str | None = None,
) -> None:
    """给本次请求补审计语义，可在响应前任意时刻调用（含 raise 之前）。

    raise 前调用同样有效（中间件读 scope["state"]，不随异常回滚），故失败操作也能留语义。
    参数为 None 时不覆盖已有值。显式标注会把本次请求强制纳入审计（即使是 GET）。
    """
    state = getattr(request, "state", None)
    mark = getattr(state, AUDIT_STATE_KEY, None)
    if not isinstance(mark, AuditMark):
        # 没有装审计中间件（单测直接调端点、或把中间件关掉）时静默跳过。
        # 审计是旁路能力，不该成为业务端点的前置条件。
        return
    mark.forced = True
    if action is not None:
        mark.action = action
    if target_type is not None:
        mark.target_type = target_type
    if target_id is not None:
        mark.target_id = str(target_id)
    if summary is not None:
        mark.summary = summary
    if detail:
        mark.detail.update(redact_detail(detail))
    if actor_type is not None:
        mark.actor_type = actor_type
    if actor_id is not None:
        mark.actor_id = actor_id
    if actor_name is not None:
        mark.actor_name = actor_name


def _resolve_actor(mark: AuditMark) -> tuple[str, int | None, str | None]:
    """定出这条审计的"谁"：优先端点显式标的（CI/录制 token），否则读 user_id_var。"""
    if mark.actor_type:
        return mark.actor_type, mark.actor_id, mark.actor_name
    raw = user_id_var.get()
    if raw:
        try:
            uid: int | None = int(raw)
        except ValueError:
            # 不该发生（写入方只放 id）；真出现也别丢，宁可 actor_id 为空、名字留线索。
            return ACTOR_USER, None, mark.actor_name or raw
        return ACTOR_USER, uid, mark.actor_name or user_name_or_none()
    return ACTOR_ANONYMOUS, mark.actor_id, mark.actor_name


def user_name_or_none() -> str | None:
    """当前请求的用户名快照（未认证时为 None）。抽成函数省得 _resolve_actor 再判一次。"""
    from app.core.logging import user_name_var

    return user_name_var.get() or None


def build_entry(
    *,
    scope: Scope,
    mark: AuditMark,
    status_code: int,
    duration_ms: int,
) -> dict[str, Any]:
    """把一次请求折叠成一行审计。纯函数，便于单测直接断言。"""
    actor_type, actor_id, actor_name = _resolve_actor(mark)
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    route = scope.get("route")
    path = scope.get("path", "")
    # action 兜底来源是路由函数名（create_user），不拼 URL（模板串不区分动作、不适合当聚合键）。
    action = mark.action or getattr(route, "name", None)
    return {
        "request_id": request_id_var.get() or None,
        "trace_id": trace_id_var.get() or None,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "actor_name": _clip(actor_name, _ACTION_MAX_CHARS),
        "action": _clip(action, _ACTION_MAX_CHARS),
        "target_type": _clip(mark.target_type, _TARGET_MAX_CHARS),
        "target_id": _clip(mark.target_id, _TARGET_MAX_CHARS),
        "method": (scope.get("method") or "")[:8],
        "path": _clip(path, _PATH_MAX_CHARS),
        "status_code": status_code,
        "outcome": outcome_of(status_code),
        "summary": _clip(mark.summary, _SUMMARY_MAX_CHARS),
        "detail": _dump_detail(mark.detail),
        "ip": _clip(_client_ip(scope, headers), _TARGET_MAX_CHARS),
        "user_agent": _clip(headers.get("user-agent"), _USER_AGENT_MAX_CHARS),
        "duration_ms": duration_ms,
    }


def _client_ip(scope: Scope, headers: Mapping[str, str]) -> str | None:
    """取客户端 IP。复用 core/ratelimit.client_ip 的判据（是否信代理头由 TRUST_PROXY_HEADERS 决定）。

    client_ip 收 Request 对象，这里从 ASGI scope 现造一个轻量替身。
    """
    from app.core.ratelimit import client_ip

    class _ScopeRequest:
        def __init__(self, scope: Scope, headers: Mapping[str, str]) -> None:
            self.headers = headers
            client = scope.get("client")
            self.client = type("_C", (), {"host": client[0]})() if client else None

    try:
        return client_ip(_ScopeRequest(scope, headers))
    except Exception:  # noqa: BLE001  取不到 IP 不该让整条审计写不进去
        return None


async def write_audit(entry: Mapping[str, Any]) -> bool:
    """落一条审计。永不抛异常，失败打 ERROR（绝不静默）。返回是否写入成功（测试/排障用）。

    async_session_maker 在函数体内 import（单测靠 monkeypatch 换库）。连建 session 也在 try 里，
    否则库挂了会把"永不抛异常"变成有条件的承诺。
    """
    try:
        from app.database import async_session_maker
        from app.models.audit import AuditLog

        async with async_session_maker() as db:
            try:
                db.add(AuditLog(**dict(entry)))
                await db.commit()
                return True
            except Exception as exc:  # noqa: BLE001  见 docstring 第 2 条
                await db.rollback()
                _log_write_failure(entry, exc)
                return False
    except Exception as exc:  # noqa: BLE001
        _log_write_failure(entry, exc)
        return False


def _log_write_failure(entry: Mapping[str, Any], exc: BaseException) -> None:
    """审计写失败时响亮留痕：业务照常返回，但运维必须能从日志看出审计在丢数据。"""
    log_event(
        logger,
        logging.ERROR,
        "audit.write_failed",
        method=entry.get("method"),
        path=entry.get("path"),
        actor_id=entry.get("actor_id"),
        error=type(exc).__name__,
        detail=str(exc),
    )


class AuditMiddleware:
    """纯 ASGI 的操作审计中间件（为什么不用 BaseHTTPMiddleware 见 core/logging.py）。

    只做三件事：进入时挂空 AuditMark → 端点标注 → 响应结束后落库。
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        methods: Iterable[str] = AUDIT_METHODS,
        skip_paths: Iterable[str] = (),
        writer: Any = None,
    ) -> None:
        self.app = app
        self.enabled = enabled
        self.methods = frozenset(methods)
        self.skip_paths = tuple(skip_paths)
        # 注入点：测试用假的 writer 断言"到底写了什么"，不必真连库。
        self.writer = writer or write_audit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return

        mark = AuditMark()
        scope.setdefault("state", {})[AUDIT_STATE_KEY] = mark
        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # 放 finally：异常路径（未捕获 → 500）同样要留痕，status_code 保持初值 500 即此情况。
            method = scope.get("method", "")
            path = scope.get("path", "")
            if (mark.forced or method in self.methods) and path not in self.skip_paths:
                entry = build_entry(
                    scope=scope,
                    mark=mark,
                    status_code=status_code,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
                # 在响应发完之后才写：这段耗时不计入用户感知延迟。不用 create_task：
                # 进程退出会丢掉正在写的审计，"审计不能丢"比"连接早释放 1ms"重要。
                try:
                    await self.writer(entry)
                except Exception as exc:  # noqa: BLE001
                    # 纵深防御：注入进来的 writer（测试替身/别的后端）也不能把业务请求打穿。照旧响亮留痕。
                    _log_write_failure(entry, exc)


async def purge_expired_audits(
    retention_days: int | None = None, *, batch: int = 1000
) -> int:
    """删除超过保留期的审计行，返回删了几条（保留期从 AUDIT_RETENTION_DAYS 读）。

    retention_days <= 0 = 永久保留（删审计是敏感动作，需部署方明确表态）。
    分批删：一次 DELETE 几十万行会长时间持写锁（SQLite 锁全库）。每批 batch 行逐批提交。
    """
    from app.config import get_settings

    if retention_days is None:
        retention_days = get_settings().AUDIT_RETENTION_DAYS
    if retention_days <= 0:
        return 0

    from datetime import timedelta

    from sqlalchemy import delete, select

    from app.database import async_session_maker
    from app.models.audit import AuditLog
    from app.models.mixins import utcnow

    cutoff = utcnow() - timedelta(days=retention_days)
    removed = 0
    try:
        async with async_session_maker() as db:
            while True:
                ids = (
                    await db.execute(
                        select(AuditLog.id).where(AuditLog.created_at < cutoff).limit(batch)
                    )
                ).scalars().all()
                if not ids:
                    break
                await db.execute(delete(AuditLog).where(AuditLog.id.in_(ids)))
                await db.commit()
                removed += len(ids)
                if len(ids) < batch:
                    break
    except Exception as exc:  # noqa: BLE001  启动清理失败不该让服务起不来
        log_event(
            logger,
            logging.ERROR,
            "audit.purge_failed",
            error=type(exc).__name__,
            detail=str(exc),
            removed=removed,
        )
        return removed
    if removed:
        # 删了才打：审计的删除动作本身要留痕（这行日志就是它的痕迹）。
        log_event(
            logger,
            logging.INFO,
            "audit.purged",
            removed=removed,
            retention_days=retention_days,
            cutoff=cutoff.isoformat(),
        )
    return removed
