"""执行引擎：手动执行与 CI 触发的唯一公共入口。

把「取数据 → 建记录 → 跑 pytest → 回写 → 通知」收敛成一份实现：

    plan = await build_plan(db, case_ids=..., suite_id=...)
    out  = await run_execution(db, plan=plan, name=..., triggered_by=...)

执行本体交给 `app.runner.pytest_driver`（缺 pytest 时降级直跑）。所有 DB 访问在进入
线程池之前完成，线程内只碰纯数据、不持有 AsyncSession。
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import BadRequestError, NotFoundError
from app.core.body import parse_body_payload
from app.core.crypto import decrypt, decrypt_or_none
from app.core.kv import parse_kv_map
from app.models.execution import ExecutionRecord, NotifyConfig
from app.models.ai_testing import AITestCaseCredential, AITestCredential
from app.models.notification import CATEGORY_EXECUTION, LEVEL_FAILURE, LEVEL_SUCCESS
from app.models.project import DBConnection, Environment, ParamDataset, Variable
from app.models.testdesign import (
    Api,
    ApiFixture,
    Element,
    ElementPage,
    Suite,
    SuiteItem,
    TestCase,
)
from app.runner.pytest_driver import ExecItem, ExecSession, case_label, run_session
from app.services import allure, html_report, param_data
from app.services.dbconn import build_url
from app.services.exec_stream import get_bus
from app.services.inbox import push_notification
from app.services.notify import build_exec_inapp, notify_for_execution
from app.services.variables import load_project_variables

# 单个参数化数据集最多驱动的行数（实现在 param_data，此处再导出保持 import 路径有效）。
PARAM_MAX_ROWS = param_data.PARAM_MAX_ROWS
# 数据行值转文本：与数据管理页的归一化共用同一份实现，避免预览与执行两套口径。
_to_text = param_data.to_text


def _parse_json_field(raw, fallback):
    """元素 api_match / api_extractors 落库是 JSON 文本，执行前解析成结构。坏数据回 fallback。"""
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return fallback


def case_to_dict(case: TestCase) -> dict:
    """ORM 用例 → 执行器输入结构（手动/CI/Celery 三处共用）。

    透传前置条件与 UI 字段：case_type、ui_steps、api_steps、pre_*/post_* 前后置、
    db_conn_id（db 断言取连接串）、param_dataset_id / param_row_ids（参数化）。
    """

    def _load(raw: str | None, default):
        if not raw:
            return default
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return default

    row_ids = _load(case.param_row_ids, [])
    return {
        "id": case.id,
        "name": case.name,
        "case_type": case.case_type or "api",
        "method": case.method or "GET",
        "url": case.url or "",
        "api_id": case.api_id,
        "request": _load(case.request, {}),
        "assertions": _load(case.assertions, []),
        # 提取器刻意不从用例带出（§5.35 单源）：只有接口模板那份会被执行器读到。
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
        "param_dataset_id": case.param_dataset_id,
        "param_row_ids": row_ids if isinstance(row_ids, list) else [],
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
    # 环境级默认请求头（§3.6）：最低优先级层，接口资产/步骤/用例同名头覆盖它。
    env_headers: dict[str, str] = field(default_factory=dict)
    variables: dict = field(default_factory=dict)
    elements: dict[int, dict] = field(default_factory=dict)
    on_failure: str = "continue"
    suite_name: str | None = None
    # db_conn_id -> 解密后的 SQLAlchemy 连接串（db 类型断言按 case.db_conn_id 取用）
    db_urls: dict[int, str] = field(default_factory=dict)
    # api_id -> 接口定义；api_steps 据此组装请求模板。此处一次性从 DB 载入，runner 纯消费。
    apis: dict[int, dict] = field(default_factory=dict)
    # 并发 worker 数；1 保持跨用例变量顺序语义。
    workers: int = 1
    # UI 用例的浏览器选型；headless=True / browser_channel=None 是历史默认，不传则照旧。
    headless: bool = True
    # "msedge" / "chrome" / None（None = Playwright 自带 chromium）
    browser_channel: str | None = None
    # 计划期提示（参数化展开条数、数据集截断等）；随 SSE started 事件下发，不静默
    notes: list[str] = field(default_factory=list)
    # 接口夹具（§5.39）：conftest 式共享前后置，纯数据；每项含 scope/setup_*/teardown_*。
    fixtures: list[dict] = field(default_factory=list)
    # 真正要跑的执行项：一行参数化数据 = 一项。cases 保持未展开的基础用例，总数一律看 items。
    items: list[ExecItem] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.items:
            self.items = [ExecItem(case=c) for c in self.cases]


def build_param_datasets(
    rows: list[Variable],
) -> tuple[dict[str, list[dict[str, str]]], dict[str, str], list[str]]:
    """把 `scope="param"` 的变量解析成数据集（§3.7 参数化数据驱动）。

    值的形态 → 语义：
    - JSON 对象数组：每个对象一行，键即变量名；
    - JSON 标量数组：每个元素一行，变量名取 param 名；
    - JSON 对象：一行多变量（只驱动一次）；
    - 其它（普通字符串/非法 JSON）：退化为常量变量，至少让 ``${名字}`` 能渲染。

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


def _dataset_keys(data_rows: list[dict[str, str]]) -> set[str]:
    keys: set[str] = set()
    for row in data_rows:
        keys.update(row.keys())
    return keys


def expand_param_cases(
    cases: list[dict], datasets: dict[str, list[dict[str, str]]]
) -> tuple[list[dict], list[str]]:
    """把引用了参数化数据集的用例按数据行展开成多次执行（§3.7）。

    判定"引用"= 用例序列化文本里出现 ``${键}`` 或 ``{{键}}``（键取自数据集行键）。
    多数据集按行号对齐、迭代取最大行数、较短的循环取用（不做笛卡尔积，避免指数膨胀）。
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


# ==================== 显式绑定的参数化数据集（§3.7） ====================
@dataclass
class ResolvedDataset:
    """一个数据集在本次执行里已取好的数据行（纯数据，跨线程安全）。

    取数只做一次，同一数据集被多用例绑定时共用。``error`` 非空表示驱动不了（SQL 失败/空集），
    绑定它的用例得到一个 skip 执行项而非静默按无参数跑。
    """

    id: int
    name: str
    rows: list[dict] = field(default_factory=list)
    error: str = ""


async def load_bound_datasets(db: AsyncSession, cases: list[dict]) -> list[ParamDataset]:
    """载入本批次用例显式绑定的数据集 ORM 行。

    与取数分两步：``source=sql`` 的数据集自带 ``db_conn_id``，得先收进 build_plan 的
    db_conn_ids 一起解密，取数才有连接串。
    """
    ids = {
        cd["param_dataset_id"]
        for cd in cases
        if isinstance(cd.get("param_dataset_id"), int) and cd["param_dataset_id"]
    }
    if not ids:
        return []
    rows = await db.execute(select(ParamDataset).where(ParamDataset.id.in_(list(ids))))
    return list(rows.scalars().all())


async def resolve_bound_datasets(
    datasets: list[ParamDataset],
    db_urls: dict[int, str],
) -> tuple[dict[int, ResolvedDataset], list[str]]:
    """给每个绑定的数据集取好数据行（取数只做一次，多用例共用）。

    ``source=sql`` 要连被测库，放线程池执行——本函数在事件循环里跑，同步连库会卡住后端。
    """
    resolved: dict[int, ResolvedDataset] = {}
    notes: list[str] = []
    for ds in datasets:
        if (ds.source or "manual").lower() == "sql":
            data_rows, ds_notes = await run_in_threadpool(
                param_data.resolve_rows, ds, db_urls=db_urls
            )
        else:
            data_rows, ds_notes = param_data.resolve_rows(ds, db_urls=db_urls)
        notes.extend(ds_notes)
        resolved[ds.id] = ResolvedDataset(
            id=ds.id,
            name=ds.name or f"数据集{ds.id}",
            rows=data_rows,
            # 一行都没取到时，第一条提示就是原因（取数失败/空集），直接当理由用
            error="" if data_rows else (ds_notes[0] if ds_notes else "数据集没有数据行"),
        )
    return resolved, notes


def build_exec_items(
    cases: list[dict],
    resolved: dict[int, ResolvedDataset],
    param_sets: dict[str, list[dict[str, str]]],
) -> tuple[list[ExecItem], list[str]]:
    """把用例列表编译成执行项列表（一项 = 一个 pytest 测试项）。

    两条路径，显式绑定优先，同一用例绝不被两条都展开：
    1. 显式绑定（``param_dataset_id``）：每数据行一项，行级开关编译成 mark（未启用→skip，预期失败→xfail）；
    2. 未绑定：走 :func:`expand_param_cases` 的隐式 ``${}`` 兜底。
    逐条处理以保持原始顺序。
    """
    items: list[ExecItem] = []
    notes: list[str] = []

    for case in cases:
        ds_id = case.get("param_dataset_id")
        if isinstance(ds_id, int) and ds_id:
            rd = resolved.get(ds_id)
            if rd is None:
                # 绑定的数据集被删了：明确跳过并说清，不能悄悄退化成无参数跑一次
                reason = f"用例绑定的参数化数据集（id={ds_id}）不存在，可能已被删除"
                items.append(
                    ExecItem(case=case, pytest_id=case_label(case), skip_reason=reason)
                )
                notes.append(f"用例「{case.get('name', '')}」{reason}")
                continue
            sub_items, sub_notes = _items_for_dataset(case, rd)
            items.extend(sub_items)
            notes.extend(sub_notes)
            continue

        expanded, expand_notes = expand_param_cases([case], param_sets)
        items.extend(ExecItem(case=c) for c in expanded)
        notes.extend(expand_notes)

    return items, notes


def _items_for_dataset(
    case: dict, rd: ResolvedDataset
) -> tuple[list[ExecItem], list[str]]:
    """一条显式绑定用例 → N 个执行项（N = 勾选后的可用行数）。"""
    name = case.get("name", "")
    rows, notes = param_data.pick_rows(rd.rows, case.get("param_row_ids"), rd.name)

    if not rows:
        # 刻意产出 skip 项而非零项：零项会让用例从执行记录里消失，跑没跑分不清
        reason = f"绑定数据集「{rd.name}」无可用数据行：{rd.error or (notes[0] if notes else '勾选的行不存在')}"
        notes.append(f"用例「{name}」{reason}")
        return [
            ExecItem(
                case=case,
                pytest_id=case_label(case),
                skip_reason=reason,
                dataset=rd.name,
            )
        ], notes

    total = len(rows)
    items: list[ExecItem] = []
    for index, row in enumerate(rows, start=1):
        label = param_data.row_label(row, index)
        values = dict(row.get("values") or {})
        materialized = {
            **case,
            "param_values": values,
            "param_index": index,
            "param_total": total,
            "param_dataset_name": rd.name,
            "param_row_label": label,
            # 结果页/通知靠这个名字辨认是哪一行
            "name": f"{name} [{rd.name}:{label}]",
        }
        note = str(row.get("note") or "").strip()
        items.append(
            ExecItem(
                case=materialized,
                pytest_id=f"{case_label(case)}-row{index}",
                skip_reason=(
                    "" if row.get("enabled", True) else f"数据行「{label}」未启用"
                ),
                xfail_reason=(
                    f"数据行「{label}」标记为预期失败" + (f"（{note}）" if note else "")
                    if row.get("expect_fail")
                    else ""
                ),
                dataset=rd.name,
                row_label=label,
            )
        )

    disabled = sum(1 for it in items if it.skip_reason)
    xfailed = sum(1 for it in items if it.xfail_reason)
    detail = "".join(
        [f"，其中 {disabled} 行未启用" if disabled else "", f"，{xfailed} 行预期失败" if xfailed else ""]
    )
    notes.append(f"用例「{name}」绑定数据集「{rd.name}」，展开为 {total} 个执行项{detail}")
    return items, notes


async def load_fixtures(
    db: AsyncSession, project_id: int, suite_id: int | None
) -> tuple[list[dict], list[str]]:
    """装载本次执行生效的接口夹具（§5.39），返回 (夹具纯数据, 计划期提示)。

    夹具是 conftest 式隐式生效的前后置。正因隐式，"装载了哪些"必须说清（否则"没装载"与
    "装载了没生效"现场同症状），提示走 `plan.notes`。
    `apply_to="suite"` 的只在勾中的套件执行里装载；直接执行用例（suite_id=None）时不装载。
    """
    rows = await db.execute(
        select(ApiFixture)
        .where(ApiFixture.project_id == project_id, ApiFixture.enabled == 1)
        .order_by(ApiFixture.order_no.asc(), ApiFixture.id.asc())
    )
    fixtures: list[dict] = []
    for f in rows.scalars().all():
        if f.apply_to == "suite":
            if suite_id is None:
                continue
            try:
                bound = json.loads(f.suite_ids or "[]")
            except (TypeError, ValueError):
                bound = []
            if not isinstance(bound, list) or suite_id not in bound:
                continue
        fixtures.append(
            {
                "id": f.id,
                "name": f.name,
                "scope": f.scope or "session",
                "order_no": f.order_no or 0,
                "setup_kind": f.setup_kind or "api",
                "setup_api_id": f.setup_api_id,
                "setup_language": f.setup_language or "python",
                "setup_script": f.setup_script,
                "teardown_kind": f.teardown_kind or "none",
                "teardown_api_id": f.teardown_api_id,
                "teardown_language": f.teardown_language or "python",
                "teardown_script": f.teardown_script,
                "teardown_db_conn_id": f.teardown_db_conn_id,
            }
        )

    notes: list[str] = []
    if fixtures:
        session_n = sum(1 for f in fixtures if f["scope"] == "session")
        notes.append(
            f"本次执行装载 {len(fixtures)} 个接口夹具："
            f"会话级 {session_n}、用例级 {len(fixtures) - session_n}"
            f"（{'、'.join(f['name'] for f in fixtures)}）"
        )
    return fixtures, notes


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
    suite_project_id: int | None = None

    if suite_id:
        target_type = "suite"
        suite = await db.get(Suite, suite_id)
        if not suite:
            raise NotFoundError("套件不存在")
        # 套件失败策略真正生效
        on_failure = suite.on_failure or "continue"
        suite_name = suite.name
        suite_project_id = suite.project_id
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
    missing_case_ids = sorted(set(ids) - set(found))
    if missing_case_ids:
        raise NotFoundError(f"用例不存在：{missing_case_ids}")

    # 保持调用方/套件给定的顺序，DB in_() 不保证顺序
    ordered = [found[i] for i in ids]
    project_ids = {case.project_id for case in ordered}
    if len(project_ids) != 1:
        raise BadRequestError("一次执行不能混用多个项目的用例")
    project_id = next(iter(project_ids))
    if suite_project_id is not None and suite_project_id != project_id:
        raise BadRequestError("套件包含了其他项目的用例，请先修正套件内容")

    base_url = ""
    env_headers: dict[str, str] = {}
    if env_id:
        env = await db.get(Environment, env_id)
        if env is None:
            raise NotFoundError("执行环境不存在")
        if env.project_id != project_id:
            raise BadRequestError("执行环境与用例不属于同一个项目")
        base_url = env.base_url
        # 环境级默认请求头随计划下发，runner 内合并进每个请求（§3.6）
        env_headers = parse_kv_map(env.headers)

    # 变量表与参数化数据集统一从 services/variables 取（§3.7），与接口调试端点同源避免漂移
    variables, param_sets, plan_notes = await load_project_variables(db, project_id)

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
            # 接口类型元素：capture_api 步骤要用匹配条件 + 提取规则
            "element_kind": getattr(el, "element_kind", "element") or "element",
            "api_match": _parse_json_field(getattr(el, "api_match", None), None),
            "api_extractors": _parse_json_field(getattr(el, "api_extractors", None), []),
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
        extra_cases = list(extra.scalars().all())
        missing_ref_ids = sorted(ref_ids - {case.id for case in extra_cases})
        if missing_ref_ids:
            raise NotFoundError(f"前置引用用例不存在：{missing_ref_ids}")
        if any(case.project_id != project_id for case in extra_cases):
            raise BadRequestError("前置引用用例必须与当前用例属于同一个项目")
        for c in extra_cases:
            case_map.setdefault(c.id, case_to_dict(c))

    # 显式绑定的参数化数据集（§3.7）：先只载入 ORM 行，取数要等连接串解密完
    bound_datasets = await load_bound_datasets(db, case_dicts)
    expected_dataset_ids = {
        cd["param_dataset_id"]
        for cd in case_dicts
        if isinstance(cd.get("param_dataset_id"), int) and cd["param_dataset_id"]
    }
    missing_dataset_ids = sorted(expected_dataset_ids - {ds.id for ds in bound_datasets})
    if missing_dataset_ids:
        raise NotFoundError(f"参数化数据集不存在：{missing_dataset_ids}")
    if any(ds.project_id != project_id for ds in bound_datasets):
        raise BadRequestError("参数化数据集必须与用例属于同一个项目")

    # 接口夹具（§5.39）：在收集库连接/接口 id 之前装载，好把夹具依赖折进同两个收集器
    # （漏折会导致线程池里 self.apis[api_id] KeyError 或清理 SQL 静默跳过）。
    fixtures, fixture_notes = await load_fixtures(db, project_id, suite_id)
    plan_notes.extend(fixture_notes)

    # 目标库连接串收集：断言库 db_conn_id、后置清理库、参数化取数库、夹具清理库。
    # 仅此处一次性解密，连接串以纯数据跨线程传递，runner/后置内不再碰密钥。
    db_conn_ids = set()
    for cd in case_map.values():
        if cd.get("db_conn_id"):
            db_conn_ids.add(cd["db_conn_id"])
        if cd.get("post_db_conn_id"):
            db_conn_ids.add(cd["post_db_conn_id"])
    for ds in bound_datasets:
        if ds.db_conn_id:
            db_conn_ids.add(ds.db_conn_id)
    for fx in fixtures:
        if fx.get("teardown_db_conn_id"):
            db_conn_ids.add(fx["teardown_db_conn_id"])
    db_urls: dict[int, str] = {}
    if db_conn_ids:
        conn_rows = await db.execute(
            select(DBConnection).where(DBConnection.id.in_(list(db_conn_ids)))
        )
        connections = list(conn_rows.scalars().all())
        missing_conn_ids = sorted(db_conn_ids - {conn.id for conn in connections})
        if missing_conn_ids:
            raise NotFoundError(f"数据库连接不存在：{missing_conn_ids}")
        if any(c.project_id not in (None, project_id) for c in connections):
            raise BadRequestError("数据库连接必须属于当前项目或为全局连接")
        for c in connections:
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

    # 编译执行项（§3.7）：放在 case_map 构建之后（case_map 保留未展开的原始用例供前置递归）。
    resolved_datasets, resolve_notes = await resolve_bound_datasets(bound_datasets, db_urls)
    plan_notes.extend(resolve_notes)
    exec_items, item_notes = build_exec_items(case_dicts, resolved_datasets, param_sets)
    plan_notes.extend(item_notes)

    credential_rows = await db.execute(
        select(AITestCaseCredential.case_id, AITestCredential)
        .join(AITestCredential, AITestCaseCredential.credential_id == AITestCredential.id)
        .where(AITestCaseCredential.case_id.in_(list(case_map)))
    )
    private_by_case: dict[int, dict[str, str]] = {}
    for case_id, credential in credential_rows.all():
        if credential.project_id != project_id:
            raise BadRequestError("登录凭据不属于当前项目")
        username = decrypt_or_none(credential.username_encrypted)
        password = decrypt_or_none(credential.password_encrypted)
        if not username or not password:
            raise BadRequestError("登录凭据不可用，请重新配置")
        private_by_case[case_id] = {
            "AI_LOGIN_USERNAME": username,
            "AI_LOGIN_PASSWORD": password,
        }
    for cd in [*case_map.values(), *(item.case for item in exec_items)]:
        if cd["id"] in private_by_case:
            cd["_private_variables"] = private_by_case[cd["id"]]

    # 载入 api_steps 引用的接口定义：收集所有 api_id，一次拉 Api 行、解 JSON 供 runner 组装。
    api_ids: set[int] = set()
    for cd in case_map.values():
        for step in cd.get("api_steps") or []:
            api_id = step.get("api_id")
            if isinstance(api_id, int):
                api_ids.add(api_id)
            for aid in step.get("api_ids") or []:
                if isinstance(aid, int):
                    api_ids.add(aid)
    # 夹具的 setup/teardown 接口也要进 apis（走同一条合成单步路径），不折进来会 KeyError。
    fixture_api_ids: set[int] = {
        aid
        for fx in fixtures
        for aid in (fx.get("setup_api_id"), fx.get("teardown_api_id"))
        if isinstance(aid, int)
    }
    api_ids |= fixture_api_ids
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
        api_models = list(api_rows.scalars().all())
        missing_api_ids = sorted(api_ids - {api.id for api in api_models})
        if missing_api_ids:
            # 分开报出处：夹具引用的接口不存在时，去用例步骤里翻是找不到的
            from_fixture = sorted(set(missing_api_ids) & fixture_api_ids)
            if from_fixture:
                raise NotFoundError(f"接口夹具引用的接口不存在：{from_fixture}")
            raise NotFoundError(f"接口步骤引用的接口不存在：{missing_api_ids}")
        if any(api.project_id != project_id for api in api_models):
            raise BadRequestError("接口步骤/夹具引用的接口必须与用例属于同一个项目")
        for a in api_models:
            # Body 选「表单」/「raw」时库里存 {"_t":…} 包装对象，不解析直接 json= 会发出平台
            # 内部结构、回无关 4xx。解析口径与调试端点共用 app.core.body。
            body_kind, body_payload = parse_body_payload(a.body)
            apis[a.id] = {
                "id": a.id,
                "name": a.name,
                "method": a.method,
                "path": a.path,
                # headers / params 存的是 KV 行数组，必须走 app.core.kv 解析（直接 dict()
                # 会把行变成 {"key":"value"}、带注释的三键行更会 ValueError）。
                "headers": parse_kv_map(a.headers),
                "params": parse_kv_map(a.params),
                "body": body_payload,
                # 用哪个 httpx 关键字由它决定（none/json/data/content），runner 不许按内容猜
                "body_kind": body_kind,
                "assertions": _jload(a.assertions, []),
                # 响应提取器（§5.35）：只有这一份会被执行器读到
                "extractors": _jload(a.extractors, []),
                # 接口级前置脚本：runner 在发请求前执行（§3.9）。pre_dependencies 不随计划下发。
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
        fixtures=fixtures,
        notes=plan_notes,
        items=exec_items,
    )


async def create_record(
    db: AsyncSession,
    plan: ExecPlan,
    *,
    name: str,
    triggered_by: str,
    status: str = "running",
) -> ExecutionRecord:
    """创建执行记录并 flush 出 ID。

    ``status`` 默认 `running`（同步 `/run` 与 CI）；异步 `/run-async` 传 `queued`，
    由持久化队列消费循环认领（§1.3）。
    """
    record = ExecutionRecord(
        project_id=plan.project_id,
        name=name,
        target_type=plan.target_type,
        target_id=plan.target_id,
        status=status,
        # 总数按执行项算：一条用例参数化成 N 行即 N 项，否则进度条走不满
        total=len(plan.items),
        triggered_by=triggered_by,
        env_id=plan.env_id,
    )
    db.add(record)
    await db.flush()
    await db.refresh(record)
    return record


def _allure_dir(record_id: int) -> str:
    """allure-pytest 原生结果目录（装了 allure-pytest 时由 pytest 直接写）。

    与 services/allure.pytest_results_dir 同源：`--alluredir` 与报告读取都指这里，避免路径偏移。
    """
    return allure.pytest_results_dir(record_id)


def html_report_path(record_id: int) -> str:
    """pytest-xhtml 的 HTML 报告落地路径（绝对路径，见 services/html_report）。"""
    return html_report.report_path(record_id)


async def run_plan(
    plan: ExecPlan, record_id: int, *, publish_sse: bool = True, record_name: str = ""
) -> dict:
    """跑一个 plan，返回结果与计数，SSE 实时推送进度。

    进度回调在线程池工作线程触发，须经 call_soon_threadsafe 回事件循环才能安全操作 SSE 总线。
    ``record_name`` 只用于 HTML 报告标题。
    """
    bus = get_bus(record_id) if publish_sse else None
    loop = asyncio.get_running_loop()

    if bus:
        bus.publish(
            {
                "event": "started",
                "record_id": record_id,
                "total": len(plan.items),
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
        items=plan.items,
        case_map=plan.case_map,
        base_url=plan.base_url,
        env_headers=dict(getattr(plan, "env_headers", None) or {}),
        variables=dict(plan.variables),
        elements=plan.elements,
        on_failure=plan.on_failure,
        db_urls=plan.db_urls,
        apis=plan.apis,
        fixtures=list(getattr(plan, "fixtures", None) or []),
        progress=_progress if bus else None,
        workers=getattr(plan, "workers", 1),
        headless=getattr(plan, "headless", True),
        browser_channel=getattr(plan, "browser_channel", None),
    )

    started = time.time()
    engine_info = await run_in_threadpool(
        run_session,
        session,
        _allure_dir(record_id),
        html_report_path(record_id),
        f"执行 #{record_id} · {record_name}" if record_name else f"执行 #{record_id}",
    )
    duration_ms = int((time.time() - started) * 1000)

    # 夹具执行期提示并回 plan.notes：这是链上唯一有前端消费方的可见通道，不能只留日志
    if session.fixture_notes:
        plan.notes = list(plan.notes) + list(session.fixture_notes)

    return {
        "results": session.results,
        "passed": session.passed,
        "failed": session.failed,
        "skipped": session.skipped,
        "duration_ms": duration_ms,
        "engine": engine_info.get("engine"),
        # 真 pytest-xhtml 报告路径；非 pytest 路径为 None，由 finalize 改画兜底页
        "html_report": engine_info.get("html_report"),
        # 会话档夹具结构化记录，给报告用（§5.43）；notes 那份是字符串且全 ok 时为空，不能当数据源
        "session_fixtures": list(session.session_fixture_records),
        "aborted": session.aborted,
    }


def _attach_html_report(record: ExecutionRecord, out: dict) -> None:
    """定这次执行的 HTML 报告：pytest-xhtml 产物优先，否则画平台自绘兜底页。

    `out["html_report"]` 有值 = pytest 真跑过且装了 pytest-xhtml；没值 = 没经 pytest
    （workers>1 或降级直跑），事后补不出真报告，只能自绘并如实标注。
    """
    produced = out.get("html_report")
    session_fixtures = out.get("session_fixtures") or []
    if produced:
        # 就地给产物补截图查看器（插件的 window.open(data:...) 会被浏览器拦）+ 会话级夹具面板
        # （teardown 记录在 pytest 写完报告后才齐，只能事后补，§5.43）。补不上不影响报告本体。
        html_report.patch_xhtml_report(produced, session_fixtures)
        record.report_html = html_report.report_url(record.id)
        record.report_html_kind = html_report.KIND_XHTML
        return
    try:
        record.report_html = html_report.build_fallback_report(
            record.id,
            record.name,
            out.get("results") or [],
            html_report.fallback_reason(out.get("engine")),
            session_fixtures,
        )
        record.report_html_kind = html_report.KIND_BUILTIN
    except OSError:
        # 报告只是附属产物，写不出不该把执行状态拖红
        record.report_html = None
        record.report_html_kind = None


async def finalize(
    db: AsyncSession,
    record: ExecutionRecord,
    plan: ExecPlan,
    out: dict,
    *,
    publish_sse: bool = True,
    user_id: int | None = None,
) -> list[dict]:
    """回写记录、触发通知、收口 SSE。返回通知摘要。

    ``user_id`` = 触发人，用于站内通知归属；表里不记触发人，只能从路由层传进来，
    为 None 时广播给所有启用账号（CI/定时触发）。
    """
    # 有 failed 才报红；skipped（诚实降级/套件中止）不影响状态
    record.status = "failed" if out["failed"] else "passed"
    record.passed = out["passed"]
    record.failed = out["failed"]
    record.skipped = out["skipped"]
    record.duration_ms = out["duration_ms"]
    record.logs = json.dumps(out["results"], ensure_ascii=False)
    # 计划期提示随记录落库：事后点开记录时最需要，只放即时响应里深链和列表看不到
    plan_notes = list(getattr(plan, "notes", None) or [])
    record.notes = json.dumps(plan_notes, ensure_ascii=False) if plan_notes else None
    _attach_html_report(record, out)
    await db.flush()
    # 就地提交，不等请求收尾统一提交。两个理由：(1) 站外扇出走网络，别让 SQLite 写锁横跨
    # 网络 I/O 堵住其它写请求；(2) push_notification 自己开连接，调用方事务没提交时那条
    # INSERT 会干等到 busy_timeout 再静默失败、丢通知。规矩：提交之后才通知。
    await db.commit()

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

    # 站内收件箱（铃铛）：commit 之后、自己开事务，永不抛异常也不卷进回滚
    inapp_title, inapp_body = build_exec_inapp(record)
    await push_notification(
        user_id=user_id,
        category=CATEGORY_EXECUTION,
        level=LEVEL_FAILURE if out["failed"] else LEVEL_SUCCESS,
        title=inapp_title,
        body=inapp_body,
        source_id=record.id,
    )

    if publish_sse:
        get_bus(record.id).complete(
            {
                "event": "done",
                "record_id": record.id,
                "status": record.status,
                "total": len(plan.items),
                "passed": out["passed"],
                "failed": out["failed"],
                "skipped": out["skipped"],
                "duration_ms": out["duration_ms"],
                "engine": out.get("engine"),
                "report_html": record.report_html,
                "report_html_kind": record.report_html_kind,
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
    user_id: int | None = None,
) -> dict:
    """一站式执行：建记录（或复用）→ 跑 → 回写 → 通知。返回响应 data。

    ``user_id`` 只为站内通知的归属而透传，见 :func:`finalize`。
    """
    if record is None:
        record = await create_record(db, plan, name=name, triggered_by=triggered_by)

    requested_workers = max(1, min(int(workers), 16))
    # "失败即停止"依赖严格执行顺序；并发预提交后无法撤回已启动的用例，故降为串行并说明
    if plan.on_failure == "stop" and requested_workers > 1:
        plan.workers = 1
        plan.notes.append("套件启用了失败即停止，本次执行已自动切换为串行")
    else:
        plan.workers = requested_workers
    out = await run_plan(
        plan, record.id, publish_sse=publish_sse, record_name=record.name
    )
    notify_summary = await finalize(
        db, record, plan, out, publish_sse=publish_sse, user_id=user_id
    )

    return {
        "record_id": record.id,
        "status": record.status,
        "total": len(plan.items),
        "passed": out["passed"],
        "failed": out["failed"],
        "skipped": out["skipped"],
        "duration_ms": out["duration_ms"],
        "engine": out.get("engine"),
        "on_failure": plan.on_failure,
        "aborted": out.get("aborted", False),
        "results": out["results"],
        # HTML 报告（§3.14）：kind=xhtml 是真 pytest-xhtml 产物，builtin 是平台自绘兜底
        "report_html": record.report_html,
        "report_html_kind": record.report_html_kind,
        "notifications": notify_summary,
        # 计划期提示，前端执行结果回显；同一份也落进 execution_records.notes
        "notes": list(getattr(plan, "notes", None) or []),
    }
