"""操作审计（§1.12b · PRD `OBS-01`）。

## 为什么要有这个模块

改动前全仓**没有审计表**（36 张表里一张都没有）、没有写入钩子、没有查询接口。
"谁在什么时候改了权限 / 轮换了 CI token / 登录失败了"在库里查不到：只能翻文本日志，
而文本日志没有保留期、没有归属维度、也没有查询面。PRD `OBS-01` 的四件里
（结构化日志、执行链路追踪、操作审计、AI 调用计量）这是第三件。

## 记录什么

**每请求最多一条**，由 `AuditMiddleware` 统一落盘。字段分两层：

  - **信封（自动）**：谁（actor）、对哪个端点（method + path）、结果如何
    （status + outcome）、从哪来（ip / user_agent），以及可关联 §1.12a 的
    `request_id` 与执行链路的 `trace_id`。
  - **语义（端点显式标注）**：`action` / `target_type` / `target_id` / `summary` / `detail`。
    端点调 `mark_audit(request, ...)` 写进 `request.state`，中间件在响应结束后一并落库。

为什么是"中间件兜底 + 端点标注"而不是二选一：

  - 只在端点里手写 → 漏一个端点就少一条审计，而**漏掉的那条往往正是出事的那条**；
  - 只靠中间件 → 只有 method + path，`PUT /users/7` 看不出改成了什么。

所以：**写方法一律兜底**（`AUDIT_METHODS`），端点标注只做增强、不做开关。
唯一例外是显式标注可以**强制**记录非写方法（如"导出报告"这类敏感的读）——
标注本身就是意图声明，比在中间件里维护一张"哪些读要记"的名单可靠。

## 三条必须知道的纪律

1. **写入用独立会话，绝不复用业务的 `db`**。业务失败会 `rollback`，同事务的审计会
   跟着一起回滚 —— 而**失败的操作恰恰最需要审计**（越权尝试、校验不过的删除）。
   照 `services/inbox.push_notification` 已立的规矩。
2. **审计失败绝不反噬业务请求，但必须响亮**：`audit.write_failed` 打 ERROR 级结构化
   日志。静默吞掉是"审计表空着、业务照跑、没人知道"，比没有审计更危险 ——
   你会以为它在记。
3. **不记请求体**。审计要的是"谁对哪个资源做了什么"，不是报文副本；落报文等于把
   口令与 API Key 写进一张长期留存的表。端点给的 `detail` 还要再过一层
   `redact_detail()`（按键名兜底），因为"我保证不传敏感值"这种承诺会随代码腐坏。

## 与 §1.12a 的关系

复用它的 `request_id_var` / `user_id_var` / `user_name_var`：`user_id` 由
`get_current_user_dep`（async 依赖）写进 contextvar，本中间件在 `await self.app(...)`
**之后**读，拿到的就是本次请求最终认证出的用户。因此本中间件必须注册在
`RequestContextMiddleware` 的**内层**（注册顺序见 `main.py` 的注释）。

`trace_id` 只在执行队列那条链上有值（`exec-<记录 id>`），HTTP 请求侧一般是空的 ——
它在这里的作用是"把审计行和那次执行串起来"，不是给每个请求编一个。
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
# 写方法才兜底审计。GET/HEAD/OPTIONS 不记：审计表一旦被读请求淹没，
# "谁改了权限"就再也捞不出来。敏感的读由端点显式 mark_audit 强制记录。
AUDIT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

ACTOR_USER = "user"
ACTOR_CI_TOKEN = "ci_token"
ACTOR_RECORD_TOKEN = "record_token"
ACTOR_ANONYMOUS = "anonymous"
ACTOR_SYSTEM = "system"

OUTCOME_SUCCESS = "success"
OUTCOME_DENIED = "denied"
OUTCOME_FAILURE = "failure"

#: 取值域集合 —— 查询接口拿它校验过滤参数。**别在路由里再写一份字面量**：
#: 写一份的话，这里新增取值时路由会静默把新值当非法值拒掉。
ACTOR_TYPES = frozenset(
    {ACTOR_USER, ACTOR_CI_TOKEN, ACTOR_RECORD_TOKEN, ACTOR_ANONYMOUS, ACTOR_SYSTEM}
)
OUTCOMES = frozenset({OUTCOME_SUCCESS, OUTCOME_DENIED, OUTCOME_FAILURE})

#: `scope["state"]` 里存本次请求审计标记的键（`request.state.audit`）。
AUDIT_STATE_KEY = "audit"

#: 401（没带/带错令牌）与 403（有身份但没权限）都算"被拒"——这两类正是越权试探的现场。
_DENIED_CODES = frozenset({401, 403})

# 敏感键名（小写子串匹配）。命中 → 该键的值整体替换成 `REDACTED`。
# **按键名不按值**：值形态无法穷举（`sk-` 前缀只是 OpenAI 一家），键名是代码里
# 写出来的、可控的。刻意不收 "auth" 这种过短的词——它会把 "author" 一起打成星号。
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
    """由响应状态码判定结果。**这是 `outcome` 列的唯一来源**。

    为什么存一个可由 status 推出的列：审计表最常被问的两句是"最近谁改了权限"和
    "有没有人在越权试探"，后者就是 `outcome = 'denied'`。让运维能直接 `WHERE`
    比让他们记住 401/403 的枚举更可靠。派生关系由 `tests/test_audit.py` 钉住
    （断言落库值恒等于本函数的输出），所以它不是第二份事实来源。

    429（限流）刻意归到 `failure`：它说明"请求太多"，不说明"这个人想越权"。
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
    """递归脱敏 `detail`：键名命中敏感词 → 值整体替换为 `***`。

    递归而不是只看顶层：`{"db": {"password": "..."}}` 这种嵌套形态一样要挡住。
    列表里的字典同样递归。
    """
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
    """把脱敏后的 detail 序列化成 JSON 文本；超限时只留一个"被截断了"的标记。

    超限时**不静默丢**：打一条 WARNING 并把原始长度记进标记里，端点作者能看出
    自己传多了。塞不进去就整段丢、而不是截断成半截 JSON —— 半截 JSON 会让
    查询侧 `json.loads` 抛错，把"少了一条信息"升级成"这个接口坏了"。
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

    中间件在请求进入时把它放进 `scope["state"]["audit"]`；端点通过 `mark_audit()`
    改写它；中间件在响应结束后读它决定落不落库、落什么。

    为什么用"共享可变对象"而不是"端点自己写库"：**一次请求一条**。端点自己写的话，
    一个请求里调了两次就会变成两条，而"谁改了这个资源"被拆成两行反而更难读。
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
    """给本次请求补审计语义。可在响应之前的**任意时刻**调用，包括 `raise` 之前。

    **在 `raise` 之前调用同样有效**：中间件读的是 `scope["state"]`，它不随异常
    回滚 —— 401/403 这类"没做成"的操作因此也能留下语义（登录失败要记下试的是
    哪个账号，越权要记下想改哪个资源）。这类记录往往比成功的那些更有价值。

    参数为 `None` 时**不覆盖**已有值：一个请求里多处标注时，后一处只想补
    `target_id` 不必把前一处写的 `action` 再抄一遍。

    显式标注会把本次请求**强制**纳入审计（即使方法是 GET）。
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
    """定出这条审计的"谁"。

    优先用端点显式标的（CI token、录制 token 这类没有 user 对象的调用方），
    否则读 §1.12a 的 `user_id_var`（由 `get_current_user_dep` 写入）。
    """
    if mark.actor_type:
        return mark.actor_type, mark.actor_id, mark.actor_name
    raw = user_id_var.get()
    if raw:
        try:
            uid: int | None = int(raw)
        except ValueError:
            # 不该发生（写入方只放 id），但真出现了也别把它丢掉：
            # 宁可 actor_id 为空、名字里留着线索。
            return ACTOR_USER, None, mark.actor_name or raw
        return ACTOR_USER, uid, mark.actor_name or user_name_or_none()
    return ACTOR_ANONYMOUS, mark.actor_id, mark.actor_name


def user_name_or_none() -> str | None:
    """当前请求的用户名快照（未认证时为 None）。

    单独抽成函数是为了让 `_resolve_actor` 在 `user_id` 缺失时不必再判一次。
    """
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
    # action 的兜底来源是**路由函数名**（`create_user` / `delete_role`），不是把 URL
    # 拼出来：函数名是代码里的语义、改名会跟着改，而 `/api/v1/users/{user_id}` 这种
    # 模板串既不区分动作也不适合当聚合键。端点显式标注时以标注值为准。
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
    """取客户端 IP。**复用 `core/ratelimit.client_ip` 的判据**（是否信代理头由
    `TRUST_PROXY_HEADERS` 决定），不在这里再写一份 —— 两份判据必然分岔，
    而 IP 是审计里用来回答"是不是同一个人干的"的关键字段。

    `client_ip` 收的是 `Request` 对象（用 `request.headers` / `request.client`），
    这里从 ASGI scope 现造一个轻量替身，省掉把整个 Request 包起来。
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
    """落一条审计。**永不抛异常**，失败时打 ERROR 日志（绝不静默）。

    返回是否写入成功 —— 调用方（中间件）不需要它，测试与排障需要。

    `async_session_maker` 在**函数体内** import：单测靠
    `monkeypatch.setattr("app.database.async_session_maker", maker)` 换库，
    模块顶层 import 会把它钉死在导入时刻的那个对象上（照 `services/inbox.py`）。
    连"建 session"这一步也在 try 里：库挂了时异常出在 `async_session_maker()` 上，
    露在 try 之外就等于把"永不抛异常"变成有条件的承诺。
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
    """审计写失败时**响亮**留痕。

    这是"静默降级"与"可接受降级"的分界线：业务请求照常返回（审计不该反噬业务），
    但运维必须能从日志里看出审计在丢数据。
    """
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
    """纯 ASGI 的操作审计中间件（为什么不用 `BaseHTTPMiddleware` 见 `core/logging.py`）。

    只做三件事：进入时挂一个空的 `AuditMark` → 端点有机会标注 → 响应结束后落库。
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
            # 放在 finally：异常路径（未捕获异常 → 500）同样要留痕，
            # 而那正是最需要审计的一类。`status_code` 保持初值 500 即是这种情况。
            method = scope.get("method", "")
            path = scope.get("path", "")
            if (mark.forced or method in self.methods) and path not in self.skip_paths:
                entry = build_entry(
                    scope=scope,
                    mark=mark,
                    status_code=status_code,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
                # 在响应**发完之后**才写：客户端已经拿到结果，这段耗时不计入
                # 用户感知的延迟。代价是 ASGI 调用要等它写完才返回 ——
                # 换成 create_task 会在进程退出时丢掉正在写的审计，
                # 而"审计不能丢"比"连接早释放 1ms"重要（§1.3 对 create_task 的结论）。
                try:
                    await self.writer(entry)
                except Exception as exc:  # noqa: BLE001
                    # 纵深防御：默认 writer（`write_audit`）自己就永不抛异常，这一层是
                    # 为了**注入进来的** writer（测试替身、将来别的后端）也不能把
                    # 业务请求打穿。"审计失败绝不反噬业务"是这条设计的不变量，
                    # 只靠"约定 writer 不抛"来保证太脆。照旧响亮留痕，不静默。
                    _log_write_failure(entry, exc)


async def purge_expired_audits(
    retention_days: int | None = None, *, batch: int = 1000
) -> int:
    """删除超过保留期的审计行，返回删了几条。保留期从 `AUDIT_RETENTION_DAYS` 读。

    `retention_days <= 0` = 永久保留（不删）。这是默认关掉"自动删审计"的开关：
    删审计数据本身是敏感动作，要不要开、开多久，得由部署方明确表态。

    **分批删**：一次 `DELETE` 掉几十万行会长时间持写锁（SQLite 上直接锁全库），
    把正在跑的执行/轮询全挡住。每批 `batch` 行、逐批提交。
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
