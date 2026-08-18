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
from app.core.kv import parse_kv_map
from app.models.execution import ExecutionRecord, NotifyConfig
from app.models.project import DBConnection, Environment, Variable
from app.models.testdesign import Api, Element, ElementPage, Suite, SuiteItem, TestCase
from app.runner.pytest_driver import ExecSession, run_session
from app.services.dbconn import build_url
from app.services.exec_stream import get_bus
from app.services.notify import notify_for_execution


def case_to_dict(case: TestCase) -> dict:
    """ORM 用例 → 执行器输入结构（手动/CI/Celery 三处共用，字段不再各自漏）。

    透传全部前置条件与 UI 字段：
    - case_type：api / ui 分流
    - ui_steps：UI 步骤（配合 elements 解析定位器）
    - api_steps：有序接口步骤（每步引用一个 api_id；批量选择只发生在编辑器创建步骤时）
    - pre_script / pre_language / pre_ref_case_id / pre_dependencies：前置条件
    - post_script / post_language / post_dependencies / post_db_conn_id：后置处理（Teardown）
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
        "script_source": case.script_source,
        "api_steps": _load(case.api_steps, []),
        "pre_language": case.pre_language or "python",
        "pre_script": case.pre_script,
        "pre_ref_case_id": case.pre_ref_case_id,
        "pre_dependencies": _load(case.pre_dependencies, []),
        "post_language": case.post_language or "python",
        "post_script": case.post_script,
        "post_dependencies": _load(case.post_dependencies, []),
        "post_db_conn_id": case.post_db_conn_id,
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
    # 环境级默认请求头（§3.6）：由 Environment.headers JSON 解析而来，作为
    # 最低优先级层下发——接口资产/步骤/用例的同名头覆盖它。
    env_headers: dict[str, str] = field(default_factory=dict)
    variables: dict = field(default_factory=dict)
    elements: dict[int, dict] = field(default_factory=dict)
    on_failure: str = "continue"
    suite_name: str | None = None
    # db_conn_id -> 解密后的 SQLAlchemy 连接串（db 类型断言按 case.db_conn_id 取用）
    db_urls: dict[int, str] = field(default_factory=dict)
    # api_id -> 接口定义（method/path/headers/params/body）；api_steps 步骤据此组装请求模板。
    # 仅在此处一次性从 DB 载入，runner 内纯消费、不再碰 DB。
    apis: dict[int, dict] = field(default_factory=dict)
    # 并发 worker 数；1 保持跨用例变量顺序语义。
    workers: int = 1
    # 计划期提示（参数化展开条数、数据集截断等）；随 SSE started 事件下发，不静默
    notes: list[str] = field(default_factory=list)


# 单个参数化数据集最多驱动的行数。防一份脏数据把一次执行放大成上千条用例。
PARAM_MAX_ROWS = 200


def build_param_datasets(
    rows: list[Variable],
) -> tuple[dict[str, list[dict[str, str]]], dict[str, str], list[str]]:
    """把 `scope="param"` 的变量解析成数据集（§3.7 参数化数据驱动）。

    值的形态 → 语义：
    - JSON 对象数组 ``[{"username":"a","pwd":"1"}, ...]``：每个对象是一行，
      对象的键就是变量名（Postman/JMeter 的 CSV 数据集心智模型）。
    - JSON 标量数组 ``["a","b"]``：每个元素是一行，变量名取该 param 的名字。
    - JSON 对象 ``{"k":"v"}``：一行多变量（只驱动一次迭代）。
    - 其它（普通字符串 / 非法 JSON）：驱动不了迭代，退化为普通变量常量，
      至少让 ``${名字}`` 能渲染（此前 param 在执行期完全不可见）。

    返回 (数据集, 常量变量, 提示)。
    """
    datasets: dict[str, list[dict[str, str]]] = {}
    consts: dict[str, str] = {}
    notes: list[str] = []

    for v in rows:
        if not v.name:
            continue
        raw = (v.value or "").strip()
        if not raw:
            consts[v.name] = ""
            continue
        try:
            parsed = json.loads(raw)
        except Exception:  # noqa: BLE001
            consts[v.name] = raw
            continue

        if isinstance(parsed, dict):
            data_rows = [{str(k): _to_text(x) for k, x in parsed.items()}]
        elif isinstance(parsed, list) and parsed:
            data_rows = []
            for item in parsed:
                if isinstance(item, dict):
                    data_rows.append({str(k): _to_text(x) for k, x in item.items()})
                else:
                    data_rows.append({v.name: _to_text(item)})
        else:
            consts[v.name] = raw
            continue

        if len(data_rows) > PARAM_MAX_ROWS:
            notes.append(
                f"参数化数据集「{v.name}」共 {len(data_rows)} 行，"
                f"超过单集上限 {PARAM_MAX_ROWS} 行，本次只取前 {PARAM_MAX_ROWS} 行"
            )
            data_rows = data_rows[:PARAM_MAX_ROWS]
        datasets[v.name] = data_rows

    return datasets, consts, notes


def _to_text(value: object) -> str:
    """数据行的值统一转文本：${var} 替换与请求头/查询串都只吃字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _dataset_keys(data_rows: list[dict[str, str]]) -> set[str]:
    keys: set[str] = set()
    for row in data_rows:
        keys.update(row.keys())
    return keys


def expand_param_cases(
    cases: list[dict], datasets: dict[str, list[dict[str, str]]]
) -> tuple[list[dict], list[str]]:
    """把引用了参数化数据集的用例按数据行展开成多次执行（§3.7）。

    判定「引用」= 用例序列化文本里出现 ``${键}`` 或 ``{{键}}``，键取自数据集的行键。
    因此没有用例引用某数据集时，行为与展开前完全一致（零影响）。

    同一用例引用多个数据集时按行号对齐，迭代次数取最大行数，较短的数据集循环取用
    （JMeter 多 CSV 的行为）——**不做笛卡尔积**，避免执行量指数膨胀。
    """
    if not datasets:
        return cases, []

    keys_by_ds = {name: _dataset_keys(rows) for name, rows in datasets.items()}
    out: list[dict] = []
    notes: list[str] = []

    for case in cases:
        text = json.dumps(case, ensure_ascii=False)
        hit = [
            name
            for name in sorted(datasets)
            if any(f"${{{k}}}" in text or f"{{{{{k}}}}}" in text for k in keys_by_ds[name])
        ]
        if not hit:
            out.append(case)
            continue

        iterations = max(len(datasets[name]) for name in hit)
        for i in range(iterations):
            row: dict[str, str] = {}
            for name in hit:
                ds = datasets[name]
                row.update(ds[i % len(ds)])
            expanded = dict(case)
            expanded["param_values"] = row
            expanded["param_index"] = i + 1
            expanded["name"] = f"{case.get('name', '')} [参数 {i + 1}/{iterations}]"
            out.append(expanded)
        notes.append(
            f"用例「{case.get('name', '')}」引用数据集 {'、'.join(hit)}，展开为 {iterations} 次执行"
        )

    return out, notes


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
    env_headers: dict[str, str] = {}
    if env_id:
        env = await db.get(Environment, env_id)
        if env:
            base_url = env.base_url
            # 环境级默认请求头随计划下发，runner 内合并进每个请求（§3.6）
            env_headers = parse_kv_map(env.headers)

    project_id = ordered[0].project_id

    var_rows = await db.execute(
        select(Variable).where(Variable.project_id == project_id)
    )
    all_vars = list(var_rows.scalars().all())
    global_vars = {v.name: v.value for v in all_vars if v.name and v.scope == "global"}
    # 参数化数据集（§3.7）：解析成可驱动迭代的数据行；驱动不了的退化为常量变量。
    # 同名时全局变量优先，保证既有项目行为不被 param 悄悄改写。
    param_sets, param_consts, plan_notes = build_param_datasets(
        [v for v in all_vars if (v.scope or "") == "param"]
    )
    variables = {**param_consts, **global_vars}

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

    # 参数化数据驱动展开（§3.7）：放在 case_map 构建之后——case_map 要保留未展开的
    # 原始用例供前置引用递归取用，展开只影响本次真正要跑的 cases 列表与执行条数。
    case_dicts, expand_notes = expand_param_cases(case_dicts, param_sets)
    plan_notes.extend(expand_notes)

    # 数据库目标库连接串收集：含断言目标库 db_conn_id 与后置清理目标库 post_db_conn_id。
    # 仅在此处一次性解密，连接串以纯数据形式跨线程传递，runner/后置处理内不再碰密钥。
    db_conn_ids = set()
    for cd in case_map.values():
        if cd.get("db_conn_id"):
            db_conn_ids.add(cd["db_conn_id"])
        if cd.get("post_db_conn_id"):
            db_conn_ids.add(cd["post_db_conn_id"])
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

    # 载入 api_steps 引用的接口定义：收集本批次含引用用例内所有步骤的 api_id，
    # 一次性从 DB 拉 Api 行，解 JSON 字段后以 {id: 模板} 形式供 runner 组装步骤请求。
    api_ids: set[int] = set()
    for cd in case_map.values():
        for step in cd.get("api_steps") or []:
            api_id = step.get("api_id")
            if isinstance(api_id, int):
                api_ids.add(api_id)
            for aid in step.get("api_ids") or []:
                if isinstance(aid, int):
                    api_ids.add(aid)
    apis: dict[int, dict] = {}
    if api_ids:
        def _jload(raw: str | None, default):
            if not raw:
                return default
            try:
                return json.loads(raw)
            except Exception:  # noqa: BLE001
                return default
        api_rows = await db.execute(select(Api).where(Api.id.in_(list(api_ids))))
        for a in api_rows.scalars().all():
            apis[a.id] = {
                "id": a.id,
                "name": a.name,
                "method": a.method,
                "path": a.path,
                "headers": _jload(a.headers, {}),
                "params": _jload(a.params, {}),
                "body": _jload(a.body, None),
                "assertions": _jload(a.assertions, []),
                # 接口级前置脚本：runner 在发起引用本接口的步骤请求前执行（§3.9）。
                # pre_dependencies 不随计划下发——基线只要求"维护"，执行侧不自动安装。
                "pre_language": a.pre_language,
                "pre_script": a.pre_script,
            }

    return ExecPlan(
        project_id=project_id,
        cases=case_dicts,
        case_map=case_map,
        target_type=target_type,
        target_id=suite_id or ordered[0].id,
        base_url=base_url,
        env_id=env_id,
        env_headers=env_headers,
        variables=variables,
        elements=elements,
        on_failure=on_failure,
        suite_name=suite_name,
        db_urls=db_urls,
        apis=apis,
        notes=plan_notes,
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
                # 参数化展开/截断等计划期提示：不静默，随开始事件一起下发
                "notes": list(getattr(plan, "notes", None) or []),
            }
        )

    def _progress(evt: dict) -> None:
        if bus:
            loop.call_soon_threadsafe(bus.publish, evt)

    session = ExecSession(
        cases=plan.cases,
        case_map=plan.case_map,
        base_url=plan.base_url,
        env_headers=dict(getattr(plan, "env_headers", None) or {}),
        variables=dict(plan.variables),
        elements=plan.elements,
        on_failure=plan.on_failure,
        db_urls=plan.db_urls,
        apis=plan.apis,
        progress=_progress if bus else None,
        workers=getattr(plan, "workers", 1),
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
    workers: int = 1,
) -> dict:
    """一站式执行：建记录（或复用）→ 跑 → 回写 → 通知。返回响应 data。"""
    if record is None:
        record = await create_record(db, plan, name=name, triggered_by=triggered_by)

    plan.workers = max(1, min(int(workers), 16))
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
        # 参数化展开/数据集截断提示，前端执行结果里回显
        "notes": list(getattr(plan, "notes", None) or []),
    }
