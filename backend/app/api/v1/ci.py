"""CI 触发 API：触发器配置 CRUD + 无认证 Webhook 触发端点。

Webhook 端点通过 token 鉴权，供 Jenkins / GitLab CI / GitHub Actions 调用。

执行本体不在本模块实现：统一走 `app.services.exec_engine`，与手动执行
（`api/v1/execution.py`）共用同一份实现。此前本模块自带一套简化执行逻辑，
漏掉了 UI 用例、前置条件、skipped 统计与 SSE 推送，导致同一套件走 CI 与走
手动结果不一致。

`POST /trigger` 是**唯一一条没有 user 对象**的写入口（token 鉴权），
所以它的操作审计（§1.12b）显式把 `actor_type` 标成 `ci_token`、
`actor_name` 记触发器名 —— 见 `_mark_ci_trigger`。`detail` 里绝不带 token 值。
"""
import secrets

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.audit import ACTOR_ANONYMOUS, ACTOR_CI_TOKEN, mark_audit
from app.core.exceptions import BadRequestError, NotFoundError, UnauthorizedError
from app.database import get_db
from app.models.execution import CiTrigger
from app.models.system import User
from app.services import ci_callback
from app.services.exec_engine import build_plan, run_execution

router = APIRouter(prefix="/ci", tags=["CI 触发"])

# Webhook 端点的对外路径。从挂载它的那两个常量算出来，不写死字符串——
# 页面上印给用户去 curl 的地址就是这一份，写死了改前缀时它会静默变成假话。
WEBHOOK_PATH = f"{settings.API_V1_PREFIX}{router.prefix}/trigger"

TARGET_TYPES = ("suite", "case", "perf")


class CiTriggerIn(BaseModel):
    project_id: int
    name: str
    target_type: str = "suite"  # suite / case / perf（perf 时 target_id = 线程组 id）
    target_id: int
    env_id: int | None = None
    # 执行完成后平台主动 POST 终态 JSON 过去（给压测这种跑很久、CI 挂不住长连接的场景）。
    # 空 = 不回调；形状见 `services/ci_callback.build_payload`。
    callback_url: str | None = None
    enabled: bool = True


class CiTriggerUpdate(BaseModel):
    """触发器局部更新：只改传上来的字段。

    界面上最常用的是那个「已启用 / 已停用」开关，它只发 `{"enabled": false}`，
    所以这里每个字段都必须可缺省——照 `CiTriggerIn` 那样必填 `project_id`/`name`
    会让开关一路 422。`project_id` 刻意不给：换项目等于换一个触发器，
    重建即可，不走改。
    """

    name: str | None = None
    target_type: str | None = None
    target_id: int | None = None
    env_id: int | None = None
    callback_url: str | None = None
    enabled: bool | None = None


def _check_target_type(value: str) -> str:
    """`target_type` 只认 suite / case / perf。

    Webhook 端点按 target_type 分支执行，写错值不会报错、
    会静默落到用例分支，拿套件 id 当用例 id 去执行——所以在写入口就挡住。
    """
    if value not in TARGET_TYPES:
        raise BadRequestError(f"target_type 只能是 {' / '.join(TARGET_TYPES)}，收到 {value!r}")
    return value


def _check_callback_url(value: str | None) -> str | None:
    """回调地址写入前校验。空值合法（= 不回调），归一成 None 存。"""
    err = ci_callback.validate_callback_url(value)
    if err:
        raise BadRequestError(err)
    return (value or "").strip() or None


async def _fire_callback(trigger: CiTrigger, data: dict) -> str | None:
    """执行完成后按需回调 → 结果话术；没配地址返回 None。

    必须是 async：没配地址时返回 None，调用方 `await` 一个非协程会直接
    `TypeError: object NoneType can't be used in 'await' expression`——而这条路径
    恰恰是**绝大多数**触发器（没配回调）会走的那条，一写错就是全线 500。

    返回 None（而不是"未配置"这类字面量）是有意的：响应里 `callback` 键**缺席**
    比出现一个"没配"更诚实，前端 `data.callback ? … : …` 也更好写。

    回调体只挑 `data` 里两个 id 空间各自的主键（用例是 `record_id`、压测是 `result_id`），
    不把整个 `data` 透传——那里还挂着 `results`（每条用例的日志），几 MB 的包打到
    CI 的接收端只会超时。
    """
    url = (trigger.callback_url or "").strip()
    if not url:
        return None
    payload = ci_callback.build_payload(
        trigger,
        status=data.get("status"),
        record_id=data.get("record_id"),
        result_id=data.get("result_id"),
        total=data.get("total"),
        passed=data.get("passed"),
        failed=data.get("failed"),
        skipped=data.get("skipped"),
        duration_ms=data.get("duration_ms"),
        report_html=data.get("report_html"),
    )
    return await ci_callback.send_ci_callback(url, payload)


@router.get("/triggers")
async def list_triggers(
    project_id: int | None = None,
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """触发器列表。"""
    stmt = select(CiTrigger)
    if project_id is not None:
        stmt = stmt.where(CiTrigger.project_id == project_id)
    result = await db.execute(stmt.order_by(CiTrigger.id.desc()))
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": t.id,
                "project_id": t.project_id,
                "name": t.name,
                "token": t.token,
                "target_type": t.target_type,
                "target_id": t.target_id,
                "env_id": t.env_id,
                "callback_url": t.callback_url,
                "enabled": bool(t.enabled),
                # 前端那一列「Webhook 地址」读的就是这个字段。以前后端不回它，
                # 于是页面上显示的是 `undefined`、点「复制地址」复制到的是
                # `http://host` + `undefined`（§5.47）——本页存在的唯一目的
                # 就是产出这个地址，所以它必须由后端给，别在前端拼。
                "webhook_url": WEBHOOK_PATH,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in result.scalars().all()
        ],
    }


@router.post("/triggers")
async def create_trigger(
    data: CiTriggerIn,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """创建触发器，自动生成 token。"""
    t = CiTrigger(
        project_id=data.project_id,
        name=data.name,
        token=secrets.token_urlsafe(24),
        target_type=_check_target_type(data.target_type),
        target_id=data.target_id,
        env_id=data.env_id,
        callback_url=_check_callback_url(data.callback_url),
        enabled=1 if data.enabled else 0,
    )
    db.add(t)
    await db.flush()
    await db.refresh(t)
    return {
        "code": 200,
        "message": "已创建",
        "data": {"id": t.id, "name": t.name, "token": t.token, "callback_url": t.callback_url},
    }


@router.put("/triggers/{trigger_id}")
async def update_trigger(
    trigger_id: int,
    data: CiTriggerUpdate,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """局部更新触发器（改名 / 换目标 / 启停）。

    这条路由此前**不存在**：界面的启停开关一直在发 `PUT /ci/triggers/{id}`，
    拿到的是 405，开关弹回原位且一个字的提示都没有（§5.47）。而
    `enabled` 在 webhook 端点是真读的（停用的触发器回「该触发器已禁用」），
    所以缺这条路由等于**停不掉一个已经发出去的 Webhook 地址**——只能删了重建。
    """
    t = await db.get(CiTrigger, trigger_id)
    if not t:
        raise NotFoundError("触发器不存在")
    if data.name is not None:
        name = data.name.strip()
        if not name:
            raise BadRequestError("触发器名称不能为空")
        t.name = name
    if data.target_type is not None:
        t.target_type = _check_target_type(data.target_type)
    if data.target_id is not None:
        t.target_id = data.target_id
    if data.enabled is not None:
        t.enabled = 1 if data.enabled else 0
    if "env_id" in data.model_fields_set:
        t.env_id = data.env_id
    # 与 env_id 同款"可清空"语义：显式传 null 才清掉回调地址。不这么判的话，
    # 前端那个只发 `{"enabled": false}` 的开关会顺手把回调地址抹掉。
    if "callback_url" in data.model_fields_set:
        t.callback_url = _check_callback_url(data.callback_url)
    await db.flush()
    await db.refresh(t)
    # token 不在返回里：改配置不该顺手把凭据再抄一遍给调用方（列表端点已经给了，
    # 那里是用户主动看；这里是开关的回执）。
    return {
        "code": 200,
        "message": "已保存",
        "data": {
            "id": t.id,
            "name": t.name,
            "target_type": t.target_type,
            "target_id": t.target_id,
            "env_id": t.env_id,
            "callback_url": t.callback_url,
            "enabled": bool(t.enabled),
        },
    }


@router.delete("/triggers/{trigger_id}")
async def delete_trigger(
    trigger_id: int,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除触发器。"""
    t = await db.get(CiTrigger, trigger_id)
    if not t:
        raise NotFoundError("触发器不存在")
    await db.delete(t)
    return {"code": 200, "message": "已删除", "data": {"id": trigger_id}}


@router.post("/triggers/{trigger_id}/regenerate")
async def regenerate_token(
    trigger_id: int,
    request: Request,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """重新生成 token。

    轮换凭据是**必须留痕**的动作：旧 token 从这一刻起就废了，
    事后要能回答"什么时候换的、谁换的"。`detail` 里**不带 token 值** ——
    审计表是长期留存物，把新凭据抄进去等于自己开一个泄露面。
    """
    t = await db.get(CiTrigger, trigger_id)
    if not t:
        raise NotFoundError("触发器不存在")
    t.token = secrets.token_urlsafe(24)
    await db.flush()
    mark_audit(
        request,
        action="ci.regenerate_token",
        target_type="ci_trigger",
        target_id=t.id,
        summary=f"轮换 CI Token：{t.name}",
        detail={"name": t.name},
    )
    return {"code": 200, "message": "已重新生成", "data": {"token": t.token}}


# ==================== Webhook 触发（无需登录，token 鉴权）====================
class WebhookIn(BaseModel):
    env_id: int | None = None


def _mark_ci_trigger(request: Request, trigger: CiTrigger, *, env_id: int | None, extra: dict | None = None) -> None:
    """CI 触发成功的审计留痕（性能与用例两条返回路径共用）。

    抽成函数而不是在两处各写一遍：两处一旦分岔，就会出现"压测触发有 target 信息、
    用例触发没有"这种半截记录，而它们本该是同一种事件。
    """
    detail: dict = {
        "env_id": env_id,
        "trigger_target": trigger.target_type,
        "trigger_target_id": trigger.target_id,
    }
    if extra:
        detail.update(extra)
    mark_audit(
        request,
        action="ci.trigger",
        actor_type=ACTOR_CI_TOKEN,
        actor_name=trigger.name,
        target_type="ci_trigger",
        target_id=trigger.id,
        summary=f"CI 触发：{trigger.name}",
        detail=detail,
    )


@router.post("/trigger")
async def webhook_trigger(
    payload: WebhookIn,
    request: Request,
    x_ci_token: str = Header(..., alias="X-CI-Token"),
    db: AsyncSession = Depends(get_db),
):
    """CI Webhook 触发端点。

    调用示例::

        curl -X POST http://host:8000/api/v1/ci/trigger \\
             -H "X-CI-Token: <token>" \\
             -H "Content-Type: application/json" \\
             -d '{"env_id": 1}'

    三条路径都留操作审计（§1.12b）。这里是**唯一一条没有 user 对象**的写入口
    （token 鉴权，见 `tests/test_rbac_guards.py` 的 `TOKEN_AUTH_ENDPOINTS`），
    所以 `actor_type` 显式标成 `ci_token`、`actor_name` 记触发器名 ——
    否则这类调用在审计里全变成 anonymous，"是哪条流水线在打"就查不出来了。
    `detail` 里**绝不带 token 值**，只带触发器名。
    """
    trigger = await db.scalar(select(CiTrigger).where(CiTrigger.token == x_ci_token))
    if not trigger:
        mark_audit(
            request,
            action="ci.trigger",
            actor_type=ACTOR_ANONYMOUS,
            summary="CI 触发被拒：无效 token",
            detail={"reason": "invalid_token"},
        )
        raise UnauthorizedError("无效的 CI Token")
    if not trigger.enabled:
        mark_audit(
            request,
            action="ci.trigger",
            actor_type=ACTOR_CI_TOKEN,
            actor_name=trigger.name,
            target_type="ci_trigger",
            target_id=trigger.id,
            summary=f"CI 触发被拒（触发器已禁用）：{trigger.name}",
            detail={"reason": "disabled"},
        )
        raise UnauthorizedError("该触发器已禁用")

    # 解析待执行对象 → 统一交给 exec_engine 执行（与手动执行同一实现）。
    # build_plan 内部处理套件展开、顺序、环境 base_url、项目变量、UI 元素
    # 预加载与套件 on_failure 策略，因此 CI 不再有自己的简化分支。
    env_id = payload.env_id if payload.env_id is not None else trigger.env_id
    if trigger.target_type == "perf":
        # 性能触发：目标线程组，同步等跑完（CI 要拿终态当退出码）。
        # SLA 越线在引擎落库时已判成 status="failed"，这里原样透传——
        # 调 CI 的流水线看 HTTP 200 + data.status 就能做性能门禁。
        from app.services import perf_runs

        out = await perf_runs.run_perf_group_sync(
            db, trigger.target_id, env_id=env_id, triggered_by="ci"
        )
        out["trigger"] = trigger.name
        message = "CI 压测完成" if out["status"] != "failed" else "CI 压测未达标（SLA 越线或执行失败）"
        callback = await _fire_callback(trigger, out)
        if callback is not None:
            out["callback"] = callback
        _mark_ci_trigger(request, trigger, env_id=env_id, extra={"status": out.get("status")})
        return {"code": 200, "message": message, "data": out}

    if trigger.target_type == "suite":
        plan = await build_plan(db, suite_id=trigger.target_id, env_id=env_id)
    else:
        plan = await build_plan(db, case_ids=[trigger.target_id], env_id=env_id)

    data = await run_execution(
        db,
        plan=plan,
        name=f"CI 触发：{trigger.name}",
        triggered_by="ci",
        # 刻意不传 user_id：本端点是 token 鉴权，根本没有 user 对象。
        # 站内通知因此走"广播给所有启用账号"，否则 CI 跑挂了站内一个人都看不见。
    )
    data["trigger"] = trigger.name
    # 回调放在执行**之后**、响应**之前**：CI 拿到的响应里就能看到回调是否送达
    # （`data.callback`），不必去翻平台日志。回调本身不抛异常（见 ci_callback），
    # 所以一个配错的地址不会把这次执行变成 500。
    callback = await _fire_callback(trigger, data)
    if callback is not None:
        data["callback"] = callback
    _mark_ci_trigger(
        request,
        trigger,
        env_id=env_id,
        extra={"record_id": data.get("id"), "status": data.get("status")},
    )

    return {"code": 200, "message": "CI 执行完成", "data": data}
