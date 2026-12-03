"""通知配置 API：CRUD + 真实发送（邮箱 SMTP / 钉钉 / 飞书）。"""
import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.execution import NotifyConfig
from app.models.system import User
from app.services.notify import send_email, send_webhook
from app.services.notify_rules import PLACEHOLDERS, WHEN_LABEL, WHEN_VALUES, validate_rules

router = APIRouter(prefix="/notify", tags=["通知配置"])


class NotifyIn(BaseModel):
    project_id: int | None = None
    name: str
    channel: str  # email / dingtalk / feishu
    # 渠道配置：email={host,port,username,password,to}; dingtalk/feishu={webhook,secret}
    config: dict
    enabled: bool = True


class NotifyUpdate(BaseModel):
    name: str | None = None
    channel: str | None = None
    config: dict | None = None
    enabled: bool | None = None


def _to_out(n: NotifyConfig) -> dict:
    try:
        cfg = json.loads(n.config) if n.config else {}
    except Exception:  # noqa: BLE001
        cfg = {}
    # 脱敏：不回传密码/密钥明文
    safe = {k: v for k, v in cfg.items() if k not in ("password", "secret")}
    safe["has_secret"] = bool(cfg.get("password") or cfg.get("secret"))
    return {
        "id": n.id,
        "project_id": n.project_id,
        "name": n.name,
        "channel": n.channel,
        "config": safe,
        "enabled": bool(n.enabled),
    }


def _check_rules(config: dict) -> None:
    """规则/模板的写入校验。

    规则（`when` / `min_pass_rate`）与模板（`template_success` / `template_failure`）
    都住在 `config` 这个自由 JSON 里，**没有列也没有 schema 兜着**——所以校验只能
    显式做。必须做：`parse_rules` 读的时候是容错的（错字静默退回默认），
    不在这儿拦的话，"仅失败时通知"写错一个字母就变成"每次都通知"，页面上毫无痕迹。
    """
    err = validate_rules(config)
    if err:
        raise BadRequestError(err)


@router.get("/meta")
async def notify_meta(
    _: User = Depends(require_permission("notify:manage")),
):
    """规则/模板的可选值与占位符。

    前端据此渲染下拉项与占位符提示，**别在前端再抄一份词表**——抄出去的那份会在
    后端加占位符时变成假话（提示里没有、但实际可用；或反过来，提示里有、后端不认）。
    """
    return {
        "code": 200,
        "message": "success",
        "data": {
            "when_values": list(WHEN_VALUES),
            "when_labels": dict(WHEN_LABEL),
            "placeholders": dict(PLACEHOLDERS),
        },
    }


@router.get("")
async def list_notify(
    project_id: int | None = None,
    _: User = Depends(require_permission("notify:manage")),
    db: AsyncSession = Depends(get_db),
):
    """通知配置列表（密码/密钥已脱敏）。"""
    stmt = select(NotifyConfig)
    if project_id is not None:
        stmt = stmt.where(NotifyConfig.project_id == project_id)
    result = await db.execute(stmt.order_by(NotifyConfig.id.desc()))
    return {
        "code": 200,
        "message": "success",
        "data": [_to_out(n) for n in result.scalars().all()],
    }


@router.post("")
async def create_notify(
    data: NotifyIn,
    _: User = Depends(require_permission("notify:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新增通知配置。"""
    n = NotifyConfig(
        project_id=data.project_id,
        name=data.name,
        channel=data.channel,
        config=json.dumps(data.config, ensure_ascii=False),
        enabled=1 if data.enabled else 0,
    )
    db.add(n)
    await db.flush()
    await db.refresh(n)
    return {"code": 200, "message": "已创建", "data": _to_out(n)}


@router.put("/{notify_id}")
async def update_notify(
    notify_id: int,
    data: NotifyUpdate,
    _: User = Depends(require_permission("notify:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新通知配置。config 传入时整体覆盖（保留原密码若新值为空）。"""
    n = await db.get(NotifyConfig, notify_id)
    if not n:
        raise NotFoundError("配置不存在")

    if data.name is not None:
        n.name = data.name
    if data.channel is not None:
        n.channel = data.channel
    if data.enabled is not None:
        n.enabled = 1 if data.enabled else 0
    if data.config is not None:
        try:
            old = json.loads(n.config) if n.config else {}
        except Exception:  # noqa: BLE001
            old = {}
        merged = {**old, **data.config}
        # 空值不覆盖原密钥
        for key in ("password", "secret"):
            if not data.config.get(key) and old.get(key):
                merged[key] = old[key]
        # 校验合并后的 config 而非这一包 delta：规则是整体的（when 可能没传沿用库里），只验 delta 会放过"库里存着坏值、这次没碰它"的行
        _check_rules(merged)
        n.config = json.dumps(merged, ensure_ascii=False)

    await db.flush()
    await db.refresh(n)
    return {"code": 200, "message": "已更新", "data": _to_out(n)}


@router.delete("/{notify_id}")
async def delete_notify(
    notify_id: int,
    _: User = Depends(require_permission("notify:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除通知配置。"""
    n = await db.get(NotifyConfig, notify_id)
    if not n:
        raise NotFoundError("配置不存在")
    await db.delete(n)
    return {"code": 200, "message": "已删除", "data": {"id": notify_id}}


# ==================== 发送实现（复用 app.services.notify）====================
class TestSendIn(BaseModel):
    content: str = "【ATP 自动化测试平台】这是一条测试通知。"


@router.post("/{notify_id}/test")
async def test_send(
    notify_id: int,
    payload: TestSendIn,
    _: User = Depends(require_permission("notify:manage")),
    db: AsyncSession = Depends(get_db),
):
    """测试发送通知。"""
    from starlette.concurrency import run_in_threadpool

    n = await db.get(NotifyConfig, notify_id)
    if not n:
        raise NotFoundError("配置不存在")

    try:
        cfg = json.loads(n.config) if n.config else {}
    except Exception:  # noqa: BLE001
        cfg = {}

    if n.channel == "email":
        msg = await run_in_threadpool(
            send_email, cfg, "ATP 测试通知", payload.content
        )
    elif n.channel in ("dingtalk", "feishu"):
        msg = await send_webhook(n.channel, cfg, payload.content)
    else:
        msg = f"不支持的渠道: {n.channel}"

    success = "成功" in msg
    return {"code": 200, "message": msg, "data": {"success": success}}
