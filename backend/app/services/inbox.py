"""站内通知收件箱：把"刚发生了什么"写进 :class:`Notification`，供右上角铃铛读。

与 :mod:`app.services.notify`（站外邮件/钉钉/飞书）分工明确：那边负责把消息**送出去**，
这边负责在平台内**留一条账**。两边的文案共用 `notify.build_exec_*`，不各写一套。

**本模块的写入一律不接调用方的 session**，见 :func:`push_notification` 的说明。
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai import ChatSession
from app.models.execution import ExecutionRecord
from app.models.mixins import utcnow
from app.models.notification import (
    CATEGORY_AI_CHAT,  # noqa: F401  供调用方 from inbox import 用，别删
    CATEGORY_EXECUTION,  # noqa: F401
    LEVEL_FAILURE,  # noqa: F401
    LEVEL_SUCCESS,  # noqa: F401
    Notification,
)
from app.models.system import User

# 每人保留的通知条数上限。超出后从最旧的开始裁。
# 铃铛是"最近发生了什么"的提示，不是历史台账——完整历史在执行记录页和 AI 会话列表里，
# 所以这里按业务要求只留 10 条：**保存的条数与铃铛展示的条数是同一个数**
# （`api.v1.notifications.list_notifications` 的 limit 默认值直接取本常量）。
# 两者相等不是巧合而是必须：未读数统计的是全部未读，若保存 200 而只展示 10，
# 角标就能大于列表条数（点开看到 10 条、角标写 27）。
RETENTION_PER_USER = 10


async def resolve_recipients(db: AsyncSession, user_id: int | None) -> list[int]:
    """把"这条通知该给谁"解析成用户 id 列表。

    - 有归属人 → 只给他。
    - ``None`` → **广播给所有启用账号**。这不是兜底而是明确语义：CI / 定时触发的执行
      没有触发人（`ci.webhook_trigger` 是 token 鉴权、根本没有 user 对象），
      历史上的 `chat_sessions.user_id` 也允许为空。若这种事件不落给任何人，
      CI 跑挂了站内一个人都看不见——那恰恰是最需要被看见的一类。
      停用账号不收：登不进来的人没有收件箱。
    """
    if user_id is not None:
        return [user_id]
    rows = await db.execute(select(User.id).where(User.is_active.is_(True)))
    return list(rows.scalars().all())


# 通知的「源」在哪张表里找：category → 模型。新增一个 category 就在这里加一行，
# 否则 resolve_dead_sources 认不出它的源，那一类通知会被当成"从来没有源"（永远可点）。
_SOURCE_MODELS: dict[str, type] = {
    CATEGORY_EXECUTION: ExecutionRecord,
    CATEGORY_AI_CHAT: ChatSession,
}


async def resolve_dead_sources(
    db: AsyncSession, items: Sequence[Notification]
) -> set[int]:
    """挑出「源已经不在了」的通知 id —— 也就是点下去无处可跳的那些。

    **为什么在读的时候算，而不是删记录时把 source_id 清掉：**

    - ``Notification.source_id`` 刻意没有外键（见模型注释）：通知是流水账，删掉一条执行
      记录不该把"它当初失败过"这段历史一起抹掉。所以库里那一列**原样保留**，
      "还能不能点"是读的时候的问题，不是写的时候的问题。
    - 记录消失的路径不止一条：``DELETE /execution/records/{id}`` 和
      ``services.project_purge`` 的项目级联各一条，将来还可能有保留期清理。
      在读的一侧算一次，比在每条删除路径上各挂一个钩子可靠——漏一条钩子就多一个哑链接。
      顺带**库里已经存在的孤儿也一并被认出来**，不用写迁移。

    ``created_at`` 那句比较不是可有可无的保险，是因为 **SQLite 会复用 id**：删掉 id 最大的
    那一行，下一次插入又拿到同一个 id。只判"这个 id 还在不在"的话，旧通知会静默指向一条
    毫不相干的新记录（第三十九轮就真撞上了：记录 1/2 删掉后重跑，新记录又拿到 1/2/3，
    旧通知于是"点得开"，开出来的却是别人）。源一定先于它的通知诞生
    （``exec_engine.finalize`` 是先有记录、再推通知），所以
    ``源.created_at > 通知.created_at`` 只可能是 id 被复用了。

    一个 category 一次 ``IN`` 查询（最多两次，且都走主键），不按行去问——
    铃铛每 20 秒轮一次，逐行查会把条数变成往返次数。
    """
    wanted: dict[str, set[int]] = {}
    for n in items:
        if n.source_id is None or n.category not in _SOURCE_MODELS:
            continue
        wanted.setdefault(n.category, set()).add(n.source_id)

    born: dict[str, dict[int, datetime]] = {}
    for category, ids in wanted.items():
        model = _SOURCE_MODELS[category]
        rows = await db.execute(
            select(model.id, model.created_at).where(model.id.in_(ids))
        )
        born[category] = {sid: created for sid, created in rows.all()}

    dead: set[int] = set()
    for n in items:
        if n.source_id is None or n.category not in _SOURCE_MODELS:
            continue
        created = born.get(n.category, {}).get(n.source_id)
        if created is None or (n.created_at is not None and created > n.created_at):
            dead.add(n.id)
    return dead


async def _trim_retention(db: AsyncSession, user_id: int) -> None:
    """把某人超出 :data:`RETENTION_PER_USER` 的旧通知删掉。

    先取"保留窗口里最旧那条"的 id，再删比它更旧的。刻意**不用**
    ``id NOT IN (SELECT ... LIMIT n)``：MySQL 不支持 IN/ALL/ANY 子查询带 LIMIT
    （报 "This version of MySQL doesn't yet support ..."），生产库上会直接炸。
    不足 N 条时 offset 取不到行，cutoff 为 None，什么都不做。
    """
    cutoff = await db.scalar(
        select(Notification.id)
        .where(Notification.user_id == user_id)
        .order_by(Notification.id.desc())
        .offset(RETENTION_PER_USER - 1)
        .limit(1)
    )
    if cutoff is None:
        return
    await db.execute(
        delete(Notification).where(
            Notification.user_id == user_id, Notification.id < cutoff
        )
    )


async def enforce_retention_all_users() -> int:
    """把**所有人**超出保留上限的历史通知裁掉，返回删了几条。启动时调一次。

    为什么需要它：:func:`_trim_retention` 只在有新通知进来时顺手裁一次，
    收不到新通知的账号会一直挂着旧行。上限从 200 调到 10 的那一刻，老库里几乎每个人
    都超额——列表只取最近 10 条、未读数却数全部未读，角标于是能大于列表条数。
    这正是 `list_notifications` 注释里警惕的"角标和内容对不上"，只不过成因在数据不在代码。

    先按 user_id 聚合筛出超额的人，再逐个走同一套裁剪逻辑：没超额的账号一行不碰。
    失败由调用方兜着（启动流程不因它中断）。
    """
    from app.database import async_session_maker

    async with async_session_maker() as db:
        rows = await db.execute(
            select(Notification.user_id, func.count(Notification.id))
            .group_by(Notification.user_id)
            .having(func.count(Notification.id) > RETENTION_PER_USER)
        )
        over = rows.all()
        if not over:
            return 0
        for uid, _cnt in over:
            await _trim_retention(db, uid)
        await db.commit()
        return sum(cnt - RETENTION_PER_USER for _uid, cnt in over)


async def push_notification(
    *,
    user_id: int | None,
    category: str,
    level: str,
    title: str,
    body: str | None = None,
    source_id: int | None = None,
    merge: bool = False,
) -> None:
    """写一条站内通知。**永不抛异常、永不使用调用方的 session。**

    为什么自己开 session（照 `ai._write_generation_terminal` 已立的规矩）：
    本函数的调用点全在关键路径上——`exec_engine.finalize()` 正在回写执行记录状态，
    `ai.py` 的终态族正在把会话从 processing 改成终态，而后者整段 `except: rollback`
    兜底。若通知与它们同事务，一次通知写失败（SQLite 写锁、字段超长……）就会连着把
    **执行状态或生成终态一起回滚掉**，会话从此永久停在 processing——那是 `ai.py`
    守得最紧的不变量。独立事务让这件事在结构上不可能发生。
    代价是极端并发下可能丢一条通知：拿"丢通知"换"终态永不被通知拖坏"，方向明确。
    正文用调用方传进来的内存值拼、不回读库，所以也不依赖调用方是否已 commit。

    `async_session_maker` 在**函数体内** import：单测靠
    `monkeypatch.setattr("app.database.async_session_maker", maker)` 换库，
    模块顶层 import 会把它钉死在导入时刻的那个对象上。

    连 **建 session 这一步本身**也在 try 里：库挂了 / 连接池耗尽时异常出在
    `async_session_maker()` 上，若它露在 try 之外，"永不抛异常"就成了有条件的承诺——
    而这正是通知能反噬终态的那条缝。

    :param merge: 同 ``(user_id, category, level, source_id)`` 的旧条目**就地顶替**
        而不新增行：更新正文、把 `created_at` 顶到现在、`read_at` 置回未读。
        AI 会话的成功通知靠它保持"一个会话最多占一行"。合并键**带 level**，
        所以成功通知不会盖掉同一会话的失败通知。`source_id` 为空时不合并
        （`source_id IS NULL` 会匹配上所有无源条目，那是错的语义）。
    """
    try:
        from app.database import async_session_maker

        async with async_session_maker() as db:
            try:
                recipients = await resolve_recipients(db, user_id)
                if not recipients:
                    return

                inserted_for: list[int] = []
                for uid in recipients:
                    if merge and source_id is not None:
                        existing = await db.scalar(
                            select(Notification)
                            .where(
                                Notification.user_id == uid,
                                Notification.category == category,
                                Notification.level == level,
                                Notification.source_id == source_id,
                            )
                            .order_by(Notification.id.desc())
                            .limit(1)
                        )
                        if existing is not None:
                            existing.title = title
                            existing.body = body
                            existing.created_at = utcnow()  # 顶到列表最前
                            existing.read_at = None  # 有新进展 → 退回未读
                            continue
                    db.add(
                        Notification(
                            user_id=uid,
                            category=category,
                            level=level,
                            title=title[:255],
                            body=body,
                            source_id=source_id,
                        )
                    )
                    inserted_for.append(uid)

                await db.commit()

                # 裁剪放在 commit 之后：新行得先落库，否则 offset 数不到它。
                # 合并命中的收件人没有新增行，不必裁。
                if inserted_for:
                    for uid in inserted_for:
                        await _trim_retention(db, uid)
                    await db.commit()
            except Exception:  # noqa: BLE001  见上：通知失败绝不能反噬调用方
                await db.rollback()
    except Exception:  # noqa: BLE001
        # 兜住"连 session 都开不出来"，以及 rollback 自己在死连接上再抛一次的情况。
        return
