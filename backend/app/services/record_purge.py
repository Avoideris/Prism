"""删除执行记录时的附属物清理：截图文件 / 站内通知 / 报告行 / 定时任务指针。

SQLite 的 `PRAGMA foreign_keys` 在本项目关着，`test_reports.record_id` 的 CASCADE 不触发，
删一条执行记录会留下报告行/站内通知/截图三种孤儿，所以清理必须在应用层显式做。

截图路径提取复用 `project_purge.screenshot_files`（已处理"logs 里的 path 是数据、不能无条件 unlink"
及 Windows 跨盘符比较抛 ValueError 的边界）。
"""
from __future__ import annotations

import os

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution import ExecutionRecord, ScheduleTask, TestReport
from app.models.notification import CATEGORY_EXECUTION, Notification
from app.services.project_purge import screenshot_files


async def purge_record_side_effects(db: AsyncSession, record: ExecutionRecord) -> dict[str, int]:
    """删记录之前先清它的附属物。返回各类清理数量，供接口回吐与测试断言。

    必须在删行**之前**调用：截图路径只存在于 ``record.logs`` 里，行删了就无从查起。

    截图删不掉（被占用 / 无权限）只是少一张图，不该让整个删除失败；但数据库层面的
    三件事必须做成，否则孤儿照旧。
    """
    record_id = record.id

    removed = 0
    for path in screenshot_files(record.logs):
        try:
            os.remove(path)
            removed += 1
        except FileNotFoundError:
            pass  # 已经不在了也算达成目的
        except OSError:
            pass  # 被占用/无权限：留着比让删除失败好

    # 记录删了指向它的通知就没意义了。必须同时限定 category：source_id 在 execution 与
    # ai_chat 是两个命名空间，只按 id 删会连带删掉编号相同的 AI 会话通知。
    notif = await db.execute(
        delete(Notification).where(
            Notification.category == CATEGORY_EXECUTION,
            Notification.source_id == record_id,
        )
    )

    # 不能指望 ondelete=CASCADE：SQLite 的外键约束在本项目是关的。
    reports = await db.execute(delete(TestReport).where(TestReport.record_id == record_id))

    # 定时任务的"上次执行"指针：留着前端会画一个点不开的入口。在后端清而非让前端比对
    # 记录列表（列表默认只回最近 50 条，会把"老但仍在"的记录误判成已删）。
    sched = await db.execute(
        update(ScheduleTask)
        .where(ScheduleTask.last_record_id == record_id)
        .values(last_record_id=None)
    )

    return {
        "screenshots": removed,
        "notifications": notif.rowcount or 0,
        "reports": reports.rowcount or 0,
        "schedules": sched.rowcount or 0,
    }


async def purge_orphans(db: AsyncSession) -> dict[str, int]:
    """清掉指向已删记录的孤儿：报告行、站内通知、定时任务指针（补存量，追不回历史的 side_effects）。

    磁盘产物不在这里管：目录名编码了归属 id（record-N / result-N），盘上孤儿归
    `report_lifecycle.sweep_orphan_report_dirs`。分开是因为产生原因不同（库行孤儿=删父没级联，
    盘上孤儿=删除路径漏了一支）。
    """
    alive = select(ExecutionRecord.id)
    reports = await db.execute(delete(TestReport).where(TestReport.record_id.not_in(alive)))
    notifs = await db.execute(
        delete(Notification).where(
            Notification.category == CATEGORY_EXECUTION,
            Notification.source_id.is_not(None),
            Notification.source_id.not_in(alive),
        )
    )
    scheds = await db.execute(
        update(ScheduleTask)
        .where(
            ScheduleTask.last_record_id.is_not(None),
            ScheduleTask.last_record_id.not_in(alive),
        )
        .values(last_record_id=None)
    )
    return {
        "reports": reports.rowcount or 0,
        "notifications": notifs.rowcount or 0,
        "schedules": scheds.rowcount or 0,
    }



async def count_orphans(db: AsyncSession) -> dict[str, int]:
    """统计历史遗留的孤儿（本次清理逻辑上线前删掉的记录留下的）。"""
    alive = select(ExecutionRecord.id)
    reports = await db.execute(select(TestReport.id).where(TestReport.record_id.not_in(alive)))
    notifs = await db.execute(
        select(Notification.id).where(
            Notification.category == CATEGORY_EXECUTION,
            Notification.source_id.is_not(None),
            Notification.source_id.not_in(alive),
        )
    )
    scheds = await db.execute(
        select(ScheduleTask.id).where(
            ScheduleTask.last_record_id.is_not(None),
            ScheduleTask.last_record_id.not_in(alive),
        )
    )
    return {
        "reports": len(reports.all()),
        "notifications": len(notifs.all()),
        "schedules": len(scheds.all()),
    }
