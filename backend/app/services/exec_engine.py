"""执行引擎：手动执行与 CI 触发的唯一公共入口。

此前 `api/v1/execution.py` 与 `api/v1/ci.py` 各写了一套执行逻辑，CI 那套漏了
UI 用例、前置条件、skipped 统计与 SSE 推送，同一批用例两条路径结果不一致。
本模块把「取数据 → 建记录 → 跑 pytest → 回写 → 通知」收敛成一份实现：

    plan = await build_plan(db, case_ids=..., suite_id=...)
    out  = await run_execution(db, plan=plan, name=..., triggered_by=...)

执行本体交给 `app.runner.pytest_driver`（真 pytest 驱动，缺 pytest 时降级直跑）。
所有 DB 访问都在进入线程池之前完成，线程内只碰纯数据，不持有 AsyncSession。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import NotFoundError
from app.core.crypto import decrypt
from app.models.execution import ExecutionRecord, NotifyConfig
from app.models.project import DBConnection, Environment, Variable
from app.models.testdesign import Element, ElementPage, Suite, SuiteItem, TestCase
from app.runner.pytest_driver import ExecSession, run_session
from app.services.dbconn import build_url
from app.services.exec_stream import get_bus
from app.services.notify import notify_for_execution


def case_to_dict(case: TestCase) -> dict:
    """ORM 用例 → 执行器输入结构（手动/CI/Celery 三处共用，字段不再各自漏）。

    透传全部前置条件与 UI 字段：
    - case_type：api / ui 分流
    - ui_steps：UI 步骤（配合 elements 解析定位器）
    - pre_script / pre_language / pre_ref_case_id / pre_dependencies：前置条件
    - db_conn_id：该用例绑定的被测库（db 类型断言据此取连接串，见 build_plan.db_urls）
    """

    def _load(raw: str | None, default):
        if not raw:
            return default
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return default

    return {
        "id": case.id,
        "name": case.name,
        "case_type": case.case_type or "api",
        "method": case.method or "GET",
        "url": case.url or "",
        "api_id": case.api_id,
        "request": _load(case.request, {}),
        "assertions": _load(case.assertions, []),
        "extractors": _load(case.extractors, []),
        "ui_steps": _load(case.ui_steps, []),
        "pre_language": case.pre_language or "python",
        "pre_script": case.pre_script,
        "pre_ref_case_id": case.pre_ref_case_id,
        "pre_dependencies": _load(case.pre_dependencies, []),
        "db_conn_id": case.db_conn_id,
    }


@dataclass
class ExecPlan:
    """一次执行的全部输入（纯数据，可跨线程/进程传递）。"""

    project_id: int
    cases: list[dict]
    case_map: dict[int, dict]
    target_type: str
    target_id: int
    base_url: str = ""
    env_id: int | None = None
    variables: dict = field(default_factory=dict)
    elements: dict[int, dict] = field(default_factory=dict)
    on_failure: str = "continue"
    suite_name: str | None = None
    # db_conn_id -> 解密后的 SQLAlchemy 连接串（db 类型断言按 case.db_conn_id 取用）
    db_urls: dict[int, str] = field(default_factory=dict)


async def build_plan(
    db: AsyncSession,
    *,
    case_ids: list[int] | None = None,
    suite_id: int | None = None,
    env_id: int | None = None,
) -> ExecPlan:
    """把「要执行什么」解析成 ExecPlan：用例、环境、变量、元素、失败策略。"""
    ids = list(case_ids or [])
    target_type = "case"
    on_failure = "continue"
    suite_name = None

    if suite_id:
        target_type = "suite"
        suite = await db.get(Suite, suite_id)
        if not suite:
            raise NotFoundError("套件不存在")
        # 套件失败策略真正生效（此前字段存在但从未被读取）
        on_failure = suite.on_failure or "continue"
        suite_name = suite.name
        rows = await db.execute(
            select(SuiteItem)
            .where(SuiteItem.suite_id == suite_id, SuiteItem.enabled == 1)
            .order_by(SuiteItem.order_no)
        )
        ids = [it.case_id for it in rows.scalars().all()]

    if not ids:
        raise NotFoundError("没有可执行的用例")

    result = await db.execute(select(TestCase).where(TestCase.id.in_(ids)))
    found = {c.id: c for c in result.scalars().all()}
    if not found:
        raise NotFoundError("用例不存在")

    # 保持调用方/套件给定的顺序，DB in_() 不保证顺序
    ordered = [found[i] for i in ids if i in found]

    base_url = ""
    if env_id:
        env = await db.get(Environment, env_id)
        if env:
            base_url = env.base_url

    project_id = ordered[0].project_id

    var_rows = await db.execute(
        select(Variable).where(
            Variable.project_id == project_id, Variable.scope == "global"
        )
    )
    variables = {v.name: v.value for v in var_rows.scalars().all() if v.name}

    # 预加载项目 UI 元素定位器：UI 用例按 element_id 取用，页面改版只改这里
    el_rows = await db.execute(
        select(Element, ElementPage)
        .join(ElementPage, Element.page_id == ElementPage.id)
        .where(ElementPage.project_id == project_id)
    )
    elements: dict[int, dict] = {
        el.id: {
            "id": el.id,
            "name": el.name,
            "locator_type": el.locator_type,
            "locator_value": el.locator_value,
            "page_name": pg.name,
        }
        for el, pg in el_rows.all()
    }

    case_dicts = [case_to_dict(c) for c in ordered]

    # 前置引用用例可能不在本批次内，一并载入 case_map 供递归执行
    ref_ids = {
        cd["pre_ref_case_id"]
        for cd in case_dicts
        if cd.get("pre_ref_case_id") and cd["pre_ref_case_id"] not in found
    }
    case_map = {cd["id"]: cd for cd in case_dicts}
    if ref_ids:
        extra = await db.execute(select(TestCase).where(TestCase.id.in_(list(ref_ids))))
        for c in extra.scalars().all():
            case_map.setdefault(c.id, case_to_dict(c))

    # 数据库断言目标库：收集本批次（含引用用例）涉及的 db_conn_id，解密拼连接串。
    # 仅在此处一次性解密，连接串以纯数据形式跨线程传递，runner 内不再碰密钥。
    db_conn_ids = {cd.get("db_conn_id") for cd in case_map.values() if cd.get("db_conn_id")}
    db_urls: dict[int, str] = {}
    if db_conn_ids:
        conn_rows = await db.execute(
            select(DBConnection).where(DBConnection.id.in_(list(db_conn_ids)))
        )
        for c in conn_rows.scalars().all():
            try:
                pw = decrypt(c.password)  # 兼容旧明文（crypto.decrypt 对非密文原样返回）
            except Exception:  # noqa: BLE001
                pw = c.password
            db_urls[c.id] = build_url(
                c.dialect,
                host=c.host,
                port=c.port,
                username=c.username,
                password=pw,
                database=c.database,
            )

    return ExecPlan(
        project_id=project_id,
        cases=case_dicts,
        case_map=case_map,
        target_type=target_type,
        target_id=suite_id or ordered[0].id,
        base_url=base_url,
        env_id=env_id,
        variables=variables,
        elements=elements,
        on_failure=on_failure,
        suite_name=suite_name,
        db_urls=db_urls,
    )


async def create_record(
    db: AsyncSession, plan: ExecPlan, *, name: str, triggered_by: str
) -> ExecutionRecord:
    """创建 running 状态的执行记录并 flush 出 ID。"""
    record = ExecutionRecord(
        project_id=plan.project_id,
        name=name,
        target_type=plan.target_type,
        target_id=plan.target_id,
        status="running",
        total=len(plan.cases),
        triggered_by=triggered_by,
        env_id=plan.env_id,
    )
    db.add(record)
    await db.flush()
    await db.refresh(record)
    return record


def _allure_dir(record_id: int) -> str:
    """allure-pytest 原生结果目录（装了 allure-pytest 时由 pytest 直接写）。"""
    return os.path.join(
        "reports_output", "allure", f"record-{record_id}", "pytest-results"
    )


async def run_plan(plan: ExecPlan, record_id: int, *, publish_sse: bool = True) -> dict:
    """跑一个 plan，返回结果与计数。SSE 进度实时推送。

    进度回调在线程池的工作线程里触发，必须经 call_soon_threadsafe 回到事件
    循环才能安全操作 SSE 总线。
    """
    bus = get_bus(record_id) if publish_sse else None
    loop = asyncio.get_running_loop()

    if bus:
        bus.publish(
            {
                "event": "started",
                "record_id": record_id,
                "total": len(plan.cases),
                "target_type": plan.target_type,
            }
        )

    def _progress(evt: dict) -> None:
        if bus:
            loop.call_soon_threadsafe(bus.publish, evt)

    session = ExecSession(
        cases=plan.cases,
        case_map=plan.case_map,
        base_url=plan.base_url,
        variables=dict(plan.variables),
        elements=plan.elements,
        on_failure=plan.on_failure,
        db_urls=plan.db_urls,
        progress=_progress if bus else None,
    )

    started = time.time()
    engine_info = await run_in_threadpool(
        run_session, session, _allure_dir(record_id)
    )
    duration_ms = int((time.time() - started) * 1000)

    return {
        "results": session.results,
        "passed": session.passed,
        "failed": session.failed,
        "skipped": session.skipped,
        "duration_ms": duration_ms,
        "engine": engine_info.get("engine"),
        "aborted": session.aborted,
    }


async def finalize(
    db: AsyncSession,
    record: ExecutionRecord,
    plan: ExecPlan,
    out: dict,
    *,
    publish_sse: bool = True,
) -> list[dict]:
    """回写记录、触发通知、收口 SSE。返回通知摘要。"""
    # 有 failed 才报红；skipped（诚实降级/套件中止）不影响状态
    record.status = "failed" if out["failed"] else "passed"
    record.passed = out["passed"]
    record.failed = out["failed"]
    record.skipped = out["skipped"]
    record.duration_ms = out["duration_ms"]
    record.logs = json.dumps(out["results"], ensure_ascii=False)
    await db.flush()

    notify_summary: list[dict] = []
    try:
        notify_rows = await db.execute(
            select(NotifyConfig).where(
                NotifyConfig.enabled == 1,
                (NotifyConfig.project_id == plan.project_id)
                | (NotifyConfig.project_id.is_(None)),
            )
        )
        notify_summary = await notify_for_execution(notify_rows.scalars().all(), record)
    except Exception as exc:  # noqa: BLE001
        notify_summary = [{"success": False, "message": f"通知触发失败: {exc}"}]

    if publish_sse:
        get_bus(record.id).complete(
            {
                "event": "done",
                "record_id": record.id,
                "status": record.status,
                "total": len(plan.cases),
                "passed": out["passed"],
                "failed": out["failed"],
                "skipped": out["skipped"],
                "duration_ms": out["duration_ms"],
                "engine": out.get("engine"),
                "notifications": len([n for n in notify_summary if n.get("success")]),
            }
        )

    return notify_summary


async def run_execution(
    db: AsyncSession,
    *,
    plan: ExecPlan,
    name: str,
    triggered_by: str,
    record: ExecutionRecord | None = None,
    publish_sse: bool = True,
) -> dict:
    """一站式执行：建记录（或复用）→ 跑 → 回写 → 通知。返回响应 data。"""
    if record is None:
        record = await create_record(db, plan, name=name, triggered_by=triggered_by)

    out = await run_plan(plan, record.id, publish_sse=publish_sse)
    notify_summary = await finalize(db, record, plan, out, publish_sse=publish_sse)

    return {
        "record_id": record.id,
        "status": record.status,
        "total": len(plan.cases),
        "passed": out["passed"],
        "failed": out["failed"],
        "skipped": out["skipped"],
        "duration_ms": out["duration_ms"],
        "engine": out.get("engine"),
        "on_failure": plan.on_failure,
        "aborted": out.get("aborted", False),
        "results": out["results"],
        "notifications": notify_summary,
    }
