"""CI 触发 API：触发器配置 CRUD + 无认证 Webhook 触发端点。

Webhook 端点通过 token 鉴权，供 Jenkins / GitLab CI / GitHub Actions 调用。

执行本体不在本模块实现：统一走 `app.services.exec_engine`，与手动执行
（`api/v1/execution.py`）共用同一份实现。此前本模块自带一套简化执行逻辑，
漏掉了 UI 用例、前置条件、skipped 统计与 SSE 推送，导致同一套件走 CI 与走
手动结果不一致。
"""
import secrets

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError, UnauthorizedError
from app.database import get_db
from app.models.execution import CiTrigger
from app.models.system import User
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
    enabled: bool | None = None


def _check_target_type(value: str) -> str:
    """`target_type` 只认 suite / case / perf。

    Webhook 端点按 target_type 分支执行，写错值不会报错、
    会静默落到用例分支，拿套件 id 当用例 id 去执行——所以在写入口就挡住。
    """
    if value not in TARGET_TYPES:
        raise BadRequestError(f"target_type 只能是 {' / '.join(TARGET_TYPES)}，收到 {value!r}")
    return value


@router.get("/triggers")
async def list_triggers(
    project_id: int | None = None,
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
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
        enabled=1 if data.enabled else 0,
    )
    db.add(t)
    await db.flush()
    await db.refresh(t)
    return {
        "code": 200,
        "message": "已创建",
        "data": {"id": t.id, "name": t.name, "token": t.token},
    }


@router.put("/triggers/{trigger_id}")
async def update_trigger(
    trigger_id: int,
    data: CiTriggerUpdate,
    _: User = Depends(get_current_user_dep),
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
            "enabled": bool(t.enabled),
        },
    }


@router.delete("/triggers/{trigger_id}")
async def delete_trigger(
    trigger_id: int,
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """重新生成 token。"""
    t = await db.get(CiTrigger, trigger_id)
    if not t:
        raise NotFoundError("触发器不存在")
    t.token = secrets.token_urlsafe(24)
    await db.flush()
    return {"code": 200, "message": "已重新生成", "data": {"token": t.token}}


# ==================== Webhook 触发（无需登录，token 鉴权）====================
class WebhookIn(BaseModel):
    env_id: int | None = None


@router.post("/trigger")
async def webhook_trigger(
    payload: WebhookIn,
    x_ci_token: str = Header(..., alias="X-CI-Token"),
    db: AsyncSession = Depends(get_db),
):
    """CI Webhook 触发端点。

    调用示例::

        curl -X POST http://host:8000/api/v1/ci/trigger \\
             -H "X-CI-Token: <token>" \\
             -H "Content-Type: application/json" \\
             -d '{"env_id": 1}'
    """
    trigger = await db.scalar(select(CiTrigger).where(CiTrigger.token == x_ci_token))
    if not trigger:
        raise UnauthorizedError("无效的 CI Token")
    if not trigger.enabled:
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

    return {"code": 200, "message": "CI 执行完成", "data": data}
