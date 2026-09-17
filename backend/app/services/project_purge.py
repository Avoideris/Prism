"""项目级联删除（§3.5）：一处定义「一个项目名下都有什么」。

删除前的**影响预览**与真正的**删除**共用下面这一份 `_STEPS` 定义。分两份写的话，
弹窗上的数与实际删掉的数一定会各自漂移——最典型的坏样子是预览说 3 条、删完还剩 2 条，
而用户是照着弹窗上的数字做决定的。

**为什么不能只靠数据库外键**：各表都写了 ``ondelete="CASCADE"``，但
1. 本机 SQLite 默认不开 ``PRAGMA foreign_keys``，DB 级级联整条是死的；
2. ORM 侧只有 ``Project.environments`` 这类少数关系挂了 ``cascade="all, delete-orphan"``。

于是原来的 ``db.delete(project)`` 实际只删了项目行 + 环境，用例 / 接口 / 执行记录 /
报告全留在库里。留下来不只是占空间：SQLite 会**复用被删的 id**，下一个恰好拿到同一个
``project_id`` 的新项目就凭空继承了这批孤儿数据，页面上表现为"刚建的空项目里已经有
用例了"。这也是本模块顺带给 ``scripts/purge_project_orphans.py`` 复用的原因——历史上
删掉的项目已经在库里留了一批这样的行。
"""
from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import NotFoundError
from app.models.execution import (
    CiTrigger,
    ExecutionRecord,
    NotifyConfig,
    PerfPlan,
    PerfResult,
    PerfThreadGroup,
    ScheduleTask,
    TestReport,
)
from app.models.notification import CATEGORY_EXECUTION, Notification
from app.models.project import DBConnection, Environment, ParamDataset, Project, Variable
from app.models.testdesign import (
    Api,
    ApiFixture,
    ApiModule,
    Element,
    ElementPage,
    Suite,
    SuiteItem,
    TestCase,
    TestScript,
)
from app.services.report_lifecycle import existing_perf_dirs, existing_report_dirs

# ---- 子表定位用的相关子查询 ------------------------------------------------
# 一律用子查询而不是"先把 id 查到内存再 IN (...)"：大项目的记录/用例可能上千条，
# 摊平成绑定参数会撞 SQLite 的变量上限（SQLITE_MAX_VARIABLE_NUMBER）。
# 例外是自引用列，见 _clear_external_refs 的注释。
_record_ids = lambda pid: select(ExecutionRecord.id).where(ExecutionRecord.project_id == pid)  # noqa: E731
_plan_ids = lambda pid: select(PerfPlan.id).where(PerfPlan.project_id == pid)  # noqa: E731
_suite_ids = lambda pid: select(Suite.id).where(Suite.project_id == pid)  # noqa: E731
_case_ids = lambda pid: select(TestCase.id).where(TestCase.project_id == pid)  # noqa: E731
_page_ids = lambda pid: select(ElementPage.id).where(ElementPage.project_id == pid)  # noqa: E731
_api_ids = lambda pid: select(Api.id).where(Api.project_id == pid)  # noqa: E731
_dataset_ids = lambda pid: select(ParamDataset.id).where(ParamDataset.project_id == pid)  # noqa: E731
_conn_ids = lambda pid: select(DBConnection.id).where(DBConnection.project_id == pid)  # noqa: E731


@dataclass(frozen=True)
class _Step:
    """一类要清掉的数据。``key`` 进接口返回，``label`` 直接上弹窗（跟菜单用词对齐）。"""

    key: str
    label: str
    model: Any
    where: Callable[[int], Any]


# **顺序敏感**：子表在前、父表在后。SQLite 上外键没生效所以顺序无所谓，但生产是
# MySQL（DATABASE_URL 默认 mysql+aiomysql），那里删父表前必须先清引用它的子表。
_STEPS: tuple[_Step, ...] = (
    # 站内通知：source_id 上刻意没有外键（原设计"通知是流水账而非投影"），所以
    # 删项目不会带走它们，铃铛里会留一串点进去 404 的死链。必须**同时限定 category**：
    # source_id 在 execution 与 ai_chat 是两个命名空间，只按 id 删会连带干掉编号
    # 恰好相同的 AI 会话通知。判据与 record_purge 那条路保持一致。
    # 位置在 execution_records 之前：子查询要能拉到 record id。
    _Step("notifications", "站内通知", Notification,
          lambda pid: and_(Notification.category == CATEGORY_EXECUTION,
                           Notification.source_id.in_(_record_ids(pid)))),
    _Step("test_reports", "测试报告", TestReport,
          lambda pid: TestReport.record_id.in_(_record_ids(pid))),
    # 定时任务必须删，而且必须排在 environments **之前**：
    # 1. 不删的后果是删掉项目后它的定时任务还在按点触发——调度循环只看 enabled +
    #    next_run_at，不校验项目是否还在，比留几条孤儿数据严重得多。
    # 2. schedule_tasks.env_id 是指向 environments 的外键且**没写 ondelete**，
    #    MySQL 上删 environments 会直接报外键约束错误、整个删除事务失败。本机
    #    SQLite 因为外键是关的所以看不出来。
    _Step("schedule_tasks", "定时任务", ScheduleTask,
          lambda pid: ScheduleTask.project_id == pid),
    _Step("execution_records", "执行记录", ExecutionRecord,
          lambda pid: ExecutionRecord.project_id == pid),
    _Step("perf_results", "性能测试结果", PerfResult,
          lambda pid: PerfResult.plan_id.in_(_plan_ids(pid))),
    _Step("perf_thread_groups", "性能线程组", PerfThreadGroup,
          lambda pid: PerfThreadGroup.plan_id.in_(_plan_ids(pid))),
    _Step("perf_plans", "性能测试计划", PerfPlan,
          lambda pid: PerfPlan.project_id == pid),
    # 套件条目按「套件属于本项目」**或**「用例属于本项目」两头清：跨项目引用页面上
    # 走不出来，但真出现了只清一头就会留下指向已删用例的死条目。
    _Step("suite_items", "套件内用例条目", SuiteItem,
          lambda pid: or_(SuiteItem.suite_id.in_(_suite_ids(pid)),
                          SuiteItem.case_id.in_(_case_ids(pid)))),
    _Step("suites", "用例套件", Suite, lambda pid: Suite.project_id == pid),
    _Step("test_cases", "测试用例", TestCase, lambda pid: TestCase.project_id == pid),
    _Step("elements", "UI 元素", Element, lambda pid: Element.page_id.in_(_page_ids(pid))),
    _Step("element_pages", "元素页面", ElementPage, lambda pid: ElementPage.project_id == pid),
    # 接口夹具引用 apis 与 db_connections 两张表，必须排在它们**之前**
    _Step("api_fixtures", "接口夹具", ApiFixture, lambda pid: ApiFixture.project_id == pid),
    _Step("apis", "接口", Api, lambda pid: Api.project_id == pid),
    _Step("api_modules", "接口模块", ApiModule, lambda pid: ApiModule.project_id == pid),
    _Step("test_scripts", "脚本模板", TestScript, lambda pid: TestScript.project_id == pid),
    _Step("param_datasets", "参数化数据集", ParamDataset, lambda pid: ParamDataset.project_id == pid),
    _Step("variables", "全局变量", Variable, lambda pid: Variable.project_id == pid),
    _Step("db_connections", "数据库连接", DBConnection, lambda pid: DBConnection.project_id == pid),
    _Step("ci_triggers", "CI 触发配置", CiTrigger, lambda pid: CiTrigger.project_id == pid),
    _Step("notify_configs", "通知配置", NotifyConfig, lambda pid: NotifyConfig.project_id == pid),
    _Step("environments", "环境", Environment, lambda pid: Environment.project_id == pid),
)

# 磁盘产物的两个条目（不在 _STEPS 里：它们不是表）
DISK_KEYS = {"report_dirs": "报告文件目录", "screenshots": "UI 截图文件"}


@dataclass
class ProjectImpact:
    """一次删除会波及什么。预览与删除返回同一个结构，前端一套渲染。"""

    project_id: int
    project_name: str
    items: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(int(i["count"]) for i in self.items)

    def as_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_name": self.project_name,
            "total": self.total,
            "items": self.items,
        }


def _chunks(seq: Sequence[int], size: int = 400) -> Iterable[Sequence[int]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def _screenshot_root() -> str:
    return os.path.abspath(os.path.join(settings.UPLOAD_DIR, "ui-screenshots"))


def screenshot_files(logs: str | None) -> list[str]:
    """从一条执行记录的 ``logs``（JSON 结果数组）里挑出它产出的截图文件。

    **只认落在 uploads/ui-screenshots 下的路径**：logs 是执行期写进去的数据，
    照着里面的 ``path`` 无条件删，等于把"删项目"做成了一个任意文件删除的入口。
    解析失败一律当"没有截图"，删项目不该被一段坏 JSON 挡住。
    """
    try:
        results = json.loads(logs) if logs else []
    except (TypeError, ValueError):
        return []
    if not isinstance(results, list):
        return []

    root = _screenshot_root()
    found: list[str] = []
    for res in results:
        if not isinstance(res, dict):
            continue
        for step in res.get("steps") or []:
            if not isinstance(step, dict):
                continue
            for art in step.get("artifacts") or []:
                if not isinstance(art, dict) or art.get("type") != "screenshot":
                    continue
                raw = art.get("path")
                if not raw or not isinstance(raw, str):
                    continue
                path = os.path.abspath(raw)
                try:
                    inside = os.path.commonpath([path, root]) == root and path != root
                except ValueError:
                    # Windows 上跨盘符比较会抛 ValueError，那种路径本身就不是我们的截图
                    inside = False
                if inside:
                    found.append(path)
    return found


async def _disk_targets(db: AsyncSession, project_id: int) -> tuple[list[str], list[str]]:
    """(报告目录, 截图文件)。都只收**当下真实存在**的路径，好让预览的数字对得上磁盘。

    报告目录走 `report_lifecycle` 那套枚举，**不是**在这里手写 html/allure 两条路径：
    原先正是这么写的，于是压测那支（``reports_output/perf/result-N``）掉在了所有清理
    路径之外——删项目不清、存量脚本也不扫（§1.6）。目录名的 id 前缀与根目录都收在
    那个模块里，加第四支报告时这里一行都不用改。
    """
    rows = (
        await db.execute(
            select(ExecutionRecord.id, ExecutionRecord.logs).where(
                ExecutionRecord.project_id == project_id
            )
        )
    ).all()
    record_ids = [r[0] for r in rows]
    # 压测结果要经 plan 绕一道（PerfResult 没有 project_id 列），与 `_STEPS` 里
    # 删 perf_results 的判据保持同源，别在这里另写一个 join。
    result_ids = list(
        (
            await db.execute(
                select(PerfResult.id).where(PerfResult.plan_id.in_(_plan_ids(project_id)))
            )
        )
        .scalars()
        .all()
    )

    dirs = existing_report_dirs(record_ids) + existing_perf_dirs(result_ids)
    shots: set[str] = set()
    for _, logs in rows:
        shots.update(p for p in screenshot_files(logs) if os.path.isfile(p))
    return dirs, sorted(shots)


async def _count_items(db: AsyncSession, project_id: int) -> list[dict[str, Any]]:
    """按 `_STEPS` + 磁盘产物数一遍。只留 count > 0 的条目——列一屏的 0 会把真正要看的数淹掉。"""
    items: list[dict[str, Any]] = []
    for step in _STEPS:
        count = (
            await db.execute(
                select(func.count()).select_from(step.model).where(step.where(project_id))
            )
        ).scalar_one()
        if count:
            items.append({"key": step.key, "label": step.label, "count": int(count)})

    dirs, shots = await _disk_targets(db, project_id)
    if dirs:
        items.append({"key": "report_dirs", "label": DISK_KEYS["report_dirs"], "count": len(dirs)})
    if shots:
        items.append({"key": "screenshots", "label": DISK_KEYS["screenshots"], "count": len(shots)})
    return items


async def collect_impact(db: AsyncSession, project_id: int) -> ProjectImpact:
    """删除前的影响预览。项目不存在直接 404，别让弹窗显示一份空清单。"""
    row = (
        await db.execute(select(Project.id, Project.name).where(Project.id == project_id))
    ).first()
    if not row:
        raise NotFoundError("项目不存在")
    return ProjectImpact(
        project_id=row[0], project_name=row[1], items=await _count_items(db, project_id)
    )


async def _clear_external_refs(db: AsyncSession, project_id: int) -> None:
    """把**项目外**的行对本项目资源的引用置空，否则 MySQL 上删本体会撞外键。

    自引用列（``test_cases.pre_ref_case_id`` / ``api_modules.parent_id``）必须先把 id
    取到内存再 UPDATE：MySQL 不允许 UPDATE 的目标表出现在它自己的子查询里（错误 1093），
    SQLite 允许——按更严的那个写，两边都能跑。
    """
    case_ids = list((await db.execute(_case_ids(project_id))).scalars().all())
    for part in _chunks(case_ids):
        await db.execute(
            update(TestCase)
            .where(TestCase.pre_ref_case_id.in_(part))
            .values(pre_ref_case_id=None)
        )
    module_ids = list(
        (await db.execute(select(ApiModule.id).where(ApiModule.project_id == project_id)))
        .scalars()
        .all()
    )
    for part in _chunks(module_ids):
        await db.execute(
            update(ApiModule).where(ApiModule.parent_id.in_(part)).values(parent_id=None)
        )

    # 跨表引用可以直接吃子查询
    await db.execute(
        update(TestCase).where(TestCase.api_id.in_(_api_ids(project_id))).values(api_id=None)
    )
    await db.execute(
        update(TestCase)
        .where(TestCase.param_dataset_id.in_(_dataset_ids(project_id)))
        .values(param_dataset_id=None, param_row_ids=None)
    )
    await db.execute(
        update(TestCase)
        .where(TestCase.db_conn_id.in_(_conn_ids(project_id)))
        .values(db_conn_id=None)
    )
    await db.execute(
        update(TestCase)
        .where(TestCase.post_db_conn_id.in_(_conn_ids(project_id)))
        .values(post_db_conn_id=None)
    )
    await db.execute(
        update(ParamDataset)
        .where(ParamDataset.db_conn_id.in_(_conn_ids(project_id)))
        .values(db_conn_id=None)
    )


def purge_disk(dirs: Iterable[str], shots: Iterable[str]) -> None:
    """删磁盘产物。删不掉不抛异常：库里已经清了，卡在一个占用中的文件上更糟。"""
    for path in dirs:
        shutil.rmtree(path, ignore_errors=True)
    for path in shots:
        try:
            os.remove(path)
        except OSError:
            pass


async def purge_project_data(db: AsyncSession, project_id: int) -> list[dict[str, Any]]:
    """清一个 project_id 名下的全部派生数据，**不动 projects 表本身**。

    单独拆出来是给 ``scripts/purge_project_orphans.py`` 用的：历史上删项目只删了项目行，
    库里留了一批 project_id 指向已不存在项目的孤儿行，那时候已经没有项目名可查了。
    """
    items = await _count_items(db, project_id)
    dirs, shots = await _disk_targets(db, project_id)

    await _clear_external_refs(db, project_id)
    for step in _STEPS:
        await db.execute(delete(step.model).where(step.where(project_id)))

    purge_disk(dirs, shots)
    return items


async def purge_project(db: AsyncSession, project_id: int) -> ProjectImpact:
    """删项目 + 名下全部派生数据，返回**删掉了什么**（与预览同一套计数）。

    计数在删之前算：删完就没法再数了，而调用方要拿这些数字回给用户看。
    同一个事务里算完就删，中间不会有别人插进来改变结果。
    """
    row = (
        await db.execute(select(Project.id, Project.name).where(Project.id == project_id))
    ).first()
    if not row:
        raise NotFoundError("项目不存在")

    items = await purge_project_data(db, project_id)
    # 用 Core 的 DELETE 而不是 ORM 的 db.delete(proj)：Project.environments 挂着
    # cascade="all, delete-orphan" 且是 selectin 预加载，先批量删过 environments
    # 再让 ORM 去级联那批已经不存在的行，会撞 StaleDataError。
    await db.execute(delete(Project).where(Project.id == project_id))
    return ProjectImpact(project_id=row[0], project_name=row[1], items=items)
