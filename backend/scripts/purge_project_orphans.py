"""清理历史遗留的项目孤儿数据（一次性维护脚本，默认只看不删）。

**为什么会有孤儿**：删项目在 2026-08-20 之前只删了 `projects` 一行 —— 各表虽然写了
`ondelete="CASCADE"`，但 SQLite 默认不开 `PRAGMA foreign_keys`，DB 级级联是死的。
于是被删项目名下的用例 / 接口 / 套件 / 脚本 / 数据集全留在库里：页面按"当前项目"过滤，
所以看不见，但它们确实在项目文件（atp_dev.db）里，而且

  · SQLite 会**复用被删的 id**。库里 `projects` 最大 id 是 1 时，第 3 个新建的项目
    就会拿到 id=3，凭空继承 project_id=3 的那批孤儿 —— 页面上表现为"刚建的空项目里
    已经有用例了"。
  · 磁盘同理：`reports_output/allure/record-N` 与 uploads 里的截图不跟着执行记录走。

删除路径本身已在 `app/services/project_purge.py` 修好（新的删除会一次清干净），
这支脚本只负责把**历史欠账**扫掉。

用法（在 backend/ 目录下，用仓内 venv 的解释器）：
    python scripts/purge_project_orphans.py           # 只报告，不动任何数据
    python scripts/purge_project_orphans.py --apply   # 真删

注意：本脚本直连 DATABASE_URL，请在后端**停服**时跑，避免与在跑的执行任务抢写锁。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import delete, func, select, update  # noqa: E402

from app.database import async_session_maker, engine  # noqa: E402
from app.models.execution import (  # noqa: E402
    ExecutionRecord,
    PerfPlan,
    PerfResult,
    PerfThreadGroup,
    ScheduleTask,
    TestReport,
)
from app.models.notification import CATEGORY_EXECUTION, Notification  # noqa: E402
from app.models.project import Project  # noqa: E402
from app.models.testdesign import Element, ElementPage, Suite, SuiteItem, TestCase  # noqa: E402
from app.services.allure import ALLURE_ROOT  # noqa: E402
from app.services.html_report import HTML_ROOT  # noqa: E402
from app.services.project_purge import (  # noqa: E402
    _STEPS,
    _count_items,
    purge_disk,
    purge_project_data,
    screenshot_files,
)
from app.config import settings  # noqa: E402

# 刚生成的截图不碰：正在跑的那次执行还没把 logs 写回库，此刻它的图看着就"没人引用"。
# 脚本本来要求停服再跑，这条只是兜底，别让一次误用把在跑的执行的证据删了。
FRESH_SECONDS = 3600

# 断链子表：父行已经不在了，光按 project_id 扫不到（它们自己没有 project_id 列）
_DANGLING = (
    ("test_reports", "测试报告（执行记录已不存在）", TestReport,
     lambda: TestReport.record_id.not_in(select(ExecutionRecord.id))),
    # 通知的 source_id 上没有外键，所以删记录/删项目都不会带走它 —— 铃铛里那串
    # 点进去 404 的死链就是这么来的。必须同时限定 category：source_id 在
    # execution 与 ai_chat 是两个命名空间，只按 id 比会误删 AI 会话通知。
    ("notifications", "站内通知（执行记录已不存在）", Notification,
     lambda: (Notification.category == CATEGORY_EXECUTION)
     & Notification.source_id.is_not(None)
     & Notification.source_id.not_in(select(ExecutionRecord.id))),
    ("perf_results", "性能结果（计划已不存在）", PerfResult,
     lambda: PerfResult.plan_id.not_in(select(PerfPlan.id))),
    ("perf_thread_groups", "性能线程组（计划已不存在）", PerfThreadGroup,
     lambda: PerfThreadGroup.plan_id.not_in(select(PerfPlan.id))),
    ("suite_items", "套件条目（套件或用例已不存在）", SuiteItem,
     lambda: SuiteItem.suite_id.not_in(select(Suite.id))
     | SuiteItem.case_id.not_in(select(TestCase.id))),
    ("elements", "UI 元素（所属页面已不存在）", Element,
     lambda: Element.page_id.not_in(select(ElementPage.id))),
)


def _orphan_report_dirs(live_record_ids: set[int]) -> list[str]:
    """`record-N` 目录里 N 不在 execution_records 中的，全是历史遗留。"""
    found: list[str] = []
    for root in (HTML_ROOT, os.path.join(ALLURE_ROOT)):
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            path = os.path.join(root, name)
            if not os.path.isdir(path) or not name.startswith("record-"):
                continue
            try:
                record_id = int(name.removeprefix("record-"))
            except ValueError:
                continue
            if record_id not in live_record_ids:
                found.append(path)
    return found


def _orphan_screenshots(referenced: set[str]) -> list[str]:
    """uploads/ui-screenshots 里没有任何执行记录引用的图。

    引用关系只存在于 `execution_records.logs`（报告页把图 base64 内嵌，不再依赖原文件），
    所以"没被任何 logs 提到"就等于没人能再看到它。
    """
    root = os.path.abspath(os.path.join(settings.UPLOAD_DIR, "ui-screenshots"))
    if not os.path.isdir(root):
        return []
    now = time.time()
    found: list[str] = []
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if not os.path.isfile(path) or path in referenced:
            continue
        try:
            if now - os.path.getmtime(path) < FRESH_SECONDS:
                continue
        except OSError:
            continue
        found.append(path)
    return found


async def main(apply: bool) -> int:
    # .env 里 DEBUG=true 会让引擎 echo 每条 SQL，把这份报告冲得没法读。
    # 只能关引擎自己的 echo 开关，`setLevel` 那条路是死的：echo=True 时 SQLAlchemy 把
    # logger 包成 InstanceLogger，它的 getEffectiveLevel() 直接返回 INFO，根本不看
    # 底下那个 logger 设的级别。赋值 engine.echo 会走 echo_property 把 logger 换回原样。
    engine.echo = False

    async with async_session_maker() as db:
        live_projects = set(
            (await db.execute(select(Project.id))).scalars().all()
        )
        # 1) 幽灵项目：project_id 指向已不存在的项目
        ghost_ids: set[int] = set()
        for step in _STEPS:
            model = step.model
            if not hasattr(model, "project_id"):
                continue
            ids = (
                await db.execute(
                    select(model.project_id)
                    .where(model.project_id.is_not(None))
                    .distinct()
                )
            ).scalars().all()
            ghost_ids.update(i for i in ids if i not in live_projects)

        print(f"现存项目 id: {sorted(live_projects) or '（无）'}")
        print(f"幽灵 project_id: {sorted(ghost_ids) or '（无）'}\n")

        total = 0
        for pid in sorted(ghost_ids):
            if apply:
                items = await purge_project_data(db, pid)
                head = f"[已删] 幽灵项目 {pid}"
            else:
                items = await _count_items(db, pid)
                head = f"[待删] 幽灵项目 {pid}"
            count = sum(i["count"] for i in items)
            total += count
            detail = "、".join(f"{i['label']} {i['count']}" for i in items) or "（无数据）"
            print(f"{head}：{count} 项 —— {detail}")

        # 2) 断链子表
        for key, label, model, where in _DANGLING:
            n = (
                await db.execute(select(func.count()).select_from(model).where(where()))
            ).scalar_one()
            if not n:
                continue
            total += n
            print(f"{'[已删]' if apply else '[待删]'} {label}：{n} 行（{key}）")
            if apply:
                await db.execute(delete(model).where(where()))

        # 2.5) 定时任务上指向已删记录的"上次执行"指针。
        # 这条不能进 _DANGLING：那里一律是 delete 整行，而这里要保住任务本身、
        # 只把指针清成 NULL —— 执行记录可以被单独删（所以 last_record_id 刻意没建外键），
        # 定时任务不该跟着消失。留着死指针的表现是前端画一个点进去打不开的入口。
        dead_ptr = (
            ScheduleTask.last_record_id.is_not(None)
            & ScheduleTask.last_record_id.not_in(select(ExecutionRecord.id))
        )
        n = (
            await db.execute(select(func.count()).select_from(ScheduleTask).where(dead_ptr))
        ).scalar_one()
        if n:
            total += n
            print(f"{'[已清]' if apply else '[待清]'} 定时任务的失效执行记录指针：{n} 行（schedule_tasks）")
            if apply:
                await db.execute(
                    update(ScheduleTask).where(dead_ptr).values(last_record_id=None)
                )


        # 3) 磁盘：record-N 目录已经没有对应执行记录
        rows = (
            await db.execute(select(ExecutionRecord.id, ExecutionRecord.logs))
        ).all()
        live_records = {r[0] for r in rows}
        referenced: set[str] = set()
        for _, logs in rows:
            referenced.update(screenshot_files(logs))

        dirs = _orphan_report_dirs(live_records)
        if dirs:
            total += len(dirs)
            print(f"{'[已删]' if apply else '[待删]'} 无主报告目录：{len(dirs)} 个")
            for path in dirs[:10]:
                print(f"        {path}")
            if len(dirs) > 10:
                print(f"        …… 其余 {len(dirs) - 10} 个同类")
            if apply:
                purge_disk(dirs, [])

        # 4) 磁盘：没有任何执行记录引用的 UI 截图
        shots = _orphan_screenshots(referenced)
        if shots:
            size_mb = sum(os.path.getsize(p) for p in shots if os.path.exists(p)) / 1024 / 1024
            total += len(shots)
            print(
                f"{'[已删]' if apply else '[待删]'} 无主 UI 截图：{len(shots)} 个"
                f"（约 {size_mb:.1f} MB）"
            )
            if apply:
                purge_disk([], shots)

        if apply:
            await db.commit()
            print(f"\n合计清理 {total} 项。")
        else:
            print(f"\n合计发现 {total} 项可清理（未改动任何数据，加 --apply 才真删）。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="清理历史遗留的项目孤儿数据")
    parser.add_argument("--apply", action="store_true", help="真正删除（默认只报告）")
    raise SystemExit(asyncio.run(main(parser.parse_args().apply)))
