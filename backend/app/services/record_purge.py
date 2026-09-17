"""删除执行记录时的附属物清理：截图文件 / 站内通知 / 报告行 / 定时任务指针。

背景：SQLite 的 ``PRAGMA foreign_keys`` 在本项目里是关的（实测 0），所以
``test_reports.record_id`` 上的 ``ondelete="CASCADE"`` **根本不会触发**。删一条
执行记录会留下三种孤儿：报告行、站内通知、截图文件。用户库里的实况是
test_reports 2/2 全是孤儿、execution 类通知 16/20 是孤儿——报告管理页列着一堆
点开 404 的报告，铃铛里一串跳不过去的死链。

所以清理必须在应用层显式做，不能依赖数据库。

截图路径的提取直接复用 ``project_purge.screenshot_files``：那份已经把
"logs 里的 path 是数据、不能无条件 unlink"这层边界处理干净了（含 Windows
跨盘符比较抛 ValueError 的坑），再写一份迟早会走差。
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

    # 通知原先刻意不加外键（"通知是流水账而非投影"），但那条决定的代价是铃铛里
    # 堆着一串点进去 404 的死链。记录都删了，指向它的通知就没有意义了。
    # 必须同时限定 category：source_id 在 execution 与 ai_chat 两类里是两个
    # 命名空间，只按 id 删会连带干掉编号相同的 AI 会话通知。
    notif = await db.execute(
        delete(Notification).where(
            Notification.category == CATEGORY_EXECUTION,
            Notification.source_id == record_id,
        )
    )

    # 不能指望 ondelete=CASCADE：SQLite 的外键约束在本项目是关的。
    reports = await db.execute(delete(TestReport).where(TestReport.record_id == record_id))

    # 定时任务上的"上次执行"指针：留着它前端就会画一个点进去打不开的入口。
    # 在后端清而不是让前端比对记录列表——列表接口默认只回最近 50 条，
    # 前端拿它判存在会把"老但仍在"的记录误判成已删。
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
    """清掉指向已删记录的孤儿：报告行、站内通知、定时任务指针。

    ``purge_record_side_effects`` 只管"从现在起删记录不再留孤儿"，追不回历史。
    这个函数补的是存量，另外「删项目」那条路至今不清通知，孤儿还会从那边进来。

    磁盘产物不在这里管，但**不是"无从查起"**——原注释这么写是错的。目录名本身编码了
    归属 id（``record-N`` / ``result-N``），不靠 ``report_path`` 也能判定主人还在不在，
    所以存量清理一直是可做的。盘上孤儿归 `services/report_lifecycle.sweep_orphan_report_dirs`，
    运维入口是 ``scripts/purge_project_orphans.py``。

    两件事分开是有理由的：**产生原因不同**。库行孤儿来自"删父行没级联"（本机 SQLite 的
    外键是关的），盘上孤儿来自"删除路径漏了一支"（``reports_output/perf`` 长期不在任何
    清理路径里，§1.6）。按原因分头修，比在一个函数里混着做更容易看出漏了哪边。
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
