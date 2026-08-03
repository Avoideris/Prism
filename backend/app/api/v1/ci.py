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
from app.core.exceptions import NotFoundError, UnauthorizedError
from app.database import get_db
from app.models.execution import CiTrigger
from app.models.system import User
from app.services.exec_engine import build_plan, run_execution

router = APIRouter(prefix="/ci", tags=["CI 触发"])


class CiTriggerIn(BaseModel):
    project_id: int
    name: str
    target_type: str = "suite"  # suite / case
    target_id: int
    enabled: bool = True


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
                "enabled": bool(t.enabled),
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
        target_type=data.target_type,
        target_id=data.target_id,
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
    if trigger.target_type == "suite":
        plan = await build_plan(db, suite_id=trigger.target_id, env_id=payload.env_id)
    else:
        plan = await build_plan(db, case_ids=[trigger.target_id], env_id=payload.env_id)

    data = await run_execution(
        db,
        plan=plan,
        name=f"CI 触发：{trigger.name}",
        triggered_by="ci",
    )
    data["trigger"] = trigger.name

    return {"code": 200, "message": "CI 执行完成", "data": data}
