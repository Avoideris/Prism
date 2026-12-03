"""站内通知 API：右上角铃铛的收件箱。

只读 + 标已读（单条 / 全部）三件事。写入不在这里——事件由 `services.inbox.push_notification`
在执行收口（`services.exec_engine.finalize`）与 AI 生成终态（`api.v1.ai`）处推进来。
"""
from typing import Annotated
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.mixins import utcnow
from app.models.notification import Notification
from app.models.system import User
from app.services.inbox import RETENTION_PER_USER, resolve_dead_sources

router = APIRouter(prefix="/notifications", tags=["站内通知"])


def _to_dict(n: Notification, source_deleted: bool = False) -> dict:
    return {
        "id": n.id,
        "category": n.category,
        "level": n.level,
        "title": n.title,
        "body": n.body,
        "source_id": n.source_id,
        # 源还在不在。True = 当初有源、现在没了（记录被删或 SQLite 复用 id），前端退化成"只标已读、不跳转"并写「已删除」。
        # 不抹成 null 生效老分支：因为"当初就没有源"（允许 source_id=None）与"源被删了"是两件事，抹平会把无源通知也标成"已删除"
        "source_deleted": source_deleted,
        "read_at": n.read_at,
        "created_at": n.created_at,
    }


@router.get("")
async def list_notifications(
    limit: Annotated[int, Query(ge=1, le=100)] = RETENTION_PER_USER,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """最近若干条通知 + 未读总数。

    未读数**跟列表一趟返回**：铃铛角标和列表是同一个下拉里的两件事，分两个请求
    只会让角标和内容在轮询间隙里对不上（点开看到 3 条未读、角标却写 2）。
    未读数统计的是全部未读而不只是这 limit 条内的，否则超过 limit 后角标会静默封顶。

    `limit` 默认值直接取 :data:`RETENTION_PER_USER`（每人只保存这么多条），
    不另写一个字面量：两个数一旦分家，"保存 N 条、展示 M 条"就会让上面那句
    "未读数统计全部未读"退化成角标大于列表条数。上限仍留 le=100，
    是给取证脚本/排查时多要几条的余量——库里本来就不会超过保留上限。
    """
    rows = await db.execute(
        select(Notification)
        .where(Notification.user_id == current.id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
    )
    items = list(rows.scalars().all())
    # 哪几条的源已经没了（记录被删 / id 被复用）——见 inbox.resolve_dead_sources
    dead = await resolve_dead_sources(db, items)
    unread = await db.scalar(
        select(func.count(Notification.id)).where(
            Notification.user_id == current.id, Notification.read_at.is_(None)
        )
    )
    return {
        "code": 200,
        "message": "success",
        "data": {
            "items": [_to_dict(n, n.id in dead) for n in items],
            "unread": unread or 0,
        },
    }


@router.post("/read-all")
async def mark_all_read(
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """一键把自己的未读全标已读，返回这次真正标掉的条数。

    与 `/{notification_id}/read` **不会撞路由**：那条要两段路径（id + read），
    `read-all` 只有一段，不存在把 "read-all" 当成 notification_id 解析的可能。

    一条 UPDATE，不查出来逐个改：未读能堆到保留上限（每人 :data:`RETENTION_PER_USER` 条），
    逐条改会把行数变成往返次数。`read_at.is_(None)` 留在 where 里是为了**不动已读行的时间**
    ——已读保留首次读的时刻，与 `mark_read` 的幂等语义一致；顺带 `updated` 也就成了
    "这次真的改了几条"，重复点第二下返 0。

    `where user_id == current.id` 把范围锁死在自己名下：这是唯一一个不带 id 的写端点，
    漏了它就成了「一键把全站通知标已读」。
    """
    result = await db.execute(
        update(Notification)
        .where(Notification.user_id == current.id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    # rowcount 在个别驱动上会给 -1（"未知"）；对外只承诺非负条数
    return {
        "code": 200,
        "message": "success",
        "data": {"updated": max(result.rowcount or 0, 0)},
    }


@router.post("/{notification_id}/read")
async def mark_read(
    notification_id: int,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """标记一条已读。已读的再点一次不改时间（保留首次读的时刻）。

    `user_id` 进 where 条件而不是查出来再比：别人的通知 id 一律 404，不透露它存在。
    """
    n = await db.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == current.id
        )
    )
    if n is None:
        raise NotFoundError("通知不存在")
    if n.read_at is None:
        n.read_at = utcnow()
    # 单条也过一遍：这个响应会被前端拿去更新那一行，两处的 source_deleted 得是同一个口径
    dead = await resolve_dead_sources(db, [n])
    return {"code": 200, "message": "success", "data": _to_dict(n, n.id in dead)}
