"""Agent 只读工具集：把平台数据以工具调用的形式暴露给大模型。

设计约束（安全边界，改动本文件时务必保持）：
- **只读**：所有执行器只做 SQLAlchemy `select`，不 add/delete/flush，不碰文件系统与 shell。
  唯一的"写"是 `emit_artifact`，但它只把产物回传前端，不落任何平台业务表。
- **无裸 SQL**：不接受模型传入的 SQL 片段，避免注入。
- **结果截断**：单次工具结果序列化后截到 `MAX_RESULT_BYTES`，防上下文膨胀与成本失控。

工具定义与 provider 协议解耦：这里只出「中性」schema（name/description/parameters），
由 app.services.agent_loop 转成 OpenAI 的 `tools` 或 Anthropic 的 `input_schema`。
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.execution import ExecutionRecord
from app.models.project import Environment, Project, Variable
from app.models.testdesign import Api, ApiModule, Suite, SuiteItem, TestCase
from app.services.knowledge import search_kb

# 单个工具结果的序列化上限（字节）。超出则截断并显式告知模型已截断。
MAX_RESULT_BYTES = 8 * 1024
# 列表类工具的默认/最大返回条数
DEFAULT_LIMIT = 30
MAX_LIMIT = 100


def _load(raw: str | None, default: Any = None) -> Any:
    """安全反序列化 JSON 文本列；解析失败回落默认值（与 execution.py 的处理一致）。"""
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


def _clamp_limit(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(n, MAX_LIMIT))


# ==================== 执行器 ====================
async def _list_projects(db: AsyncSession, args: dict) -> Any:
    rows = await db.execute(select(Project).order_by(Project.id))
    return [
        {"id": p.id, "name": p.name, "description": p.description}
        for p in rows.scalars().all()
    ]


async def _list_apis(db: AsyncSession, args: dict) -> Any:
    stmt = select(Api)
    if args.get("project_id"):
        stmt = stmt.where(Api.project_id == int(args["project_id"]))
    kw = (args.get("keyword") or "").strip()
    if kw:
        stmt = stmt.where(Api.name.contains(kw) | Api.path.contains(kw))
    stmt = stmt.order_by(Api.id.desc()).limit(_clamp_limit(args.get("limit")))
    rows = await db.execute(stmt)
    apis = rows.scalars().all()

    # 附带模块名，便于模型理解接口归属
    module_names: dict[int, str] = {}
    module_ids = {a.module_id for a in apis if a.module_id}
    if module_ids:
        mods = await db.execute(select(ApiModule).where(ApiModule.id.in_(module_ids)))
        module_names = {m.id: m.name for m in mods.scalars().all()}

    return [
        {
            "id": a.id,
            "project_id": a.project_id,
            "name": a.name,
            "method": a.method,
            "path": a.path,
            "module": module_names.get(a.module_id or 0),
        }
        for a in apis
    ]


async def _get_api(db: AsyncSession, args: dict) -> Any:
    api = await db.get(Api, int(args["api_id"]))
    if not api:
        return {"error": "接口不存在"}
    return {
        "id": api.id,
        "project_id": api.project_id,
        "name": api.name,
        "method": api.method,
        "path": api.path,
        "headers": _load(api.headers, {}),
        "params": _load(api.params, {}),
        "body": _load(api.body, {}),
        "response_schema": _load(api.response_schema, {}),
    }


async def _list_cases(db: AsyncSession, args: dict) -> Any:
    stmt = select(TestCase)
    if args.get("project_id"):
        stmt = stmt.where(TestCase.project_id == int(args["project_id"]))
    if args.get("case_type"):
        stmt = stmt.where(TestCase.case_type == str(args["case_type"]))
    kw = (args.get("keyword") or "").strip()
    if kw:
        stmt = stmt.where(TestCase.name.contains(kw))
    stmt = stmt.order_by(TestCase.id.desc()).limit(_clamp_limit(args.get("limit")))
    rows = await db.execute(stmt)
    return [
        {
            "id": c.id,
            "project_id": c.project_id,
            "name": c.name,
            "case_type": c.case_type,
            "method": c.method,
            "url": c.url,
            "api_id": c.api_id,
            "assertion_count": len(_load(c.assertions, []) or []),
        }
        for c in rows.scalars().all()
    ]


async def _get_case(db: AsyncSession, args: dict) -> Any:
    case = await db.get(TestCase, int(args["case_id"]))
    if not case:
        return {"error": "用例不存在"}
    return {
        "id": case.id,
        "project_id": case.project_id,
        "name": case.name,
        "case_type": case.case_type,
        "method": case.method,
        "url": case.url,
        "api_id": case.api_id,
        "request": _load(case.request, {}),
        "assertions": _load(case.assertions, []),
        "extractors": _load(case.extractors, []),
        "ui_steps": _load(case.ui_steps, []),
        "pre_language": case.pre_language,
        "pre_script": case.pre_script,
        "pre_ref_case_id": case.pre_ref_case_id,
    }


async def _list_suites(db: AsyncSession, args: dict) -> Any:
    stmt = select(Suite)
    if args.get("project_id"):
        stmt = stmt.where(Suite.project_id == int(args["project_id"]))
    stmt = stmt.order_by(Suite.id.desc()).limit(_clamp_limit(args.get("limit")))
    rows = await db.execute(stmt)
    suites = rows.scalars().all()

    out = []
    for s in suites:
        items = await db.execute(
            select(SuiteItem)
            .where(SuiteItem.suite_id == s.id)
            .order_by(SuiteItem.order_no)
        )
        item_list = items.scalars().all()
        case_names: dict[int, str] = {}
        case_ids = {i.case_id for i in item_list}
        if case_ids:
            cs = await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))
            case_names = {c.id: c.name for c in cs.scalars().all()}
        out.append(
            {
                "id": s.id,
                "project_id": s.project_id,
                "name": s.name,
                "description": s.description,
                "on_failure": s.on_failure,
                "cases": [
                    {
                        "case_id": i.case_id,
                        "name": case_names.get(i.case_id),
                        "order_no": i.order_no,
                        "enabled": bool(i.enabled),
                    }
                    for i in item_list
                ],
            }
        )
    return out


async def _list_environments(db: AsyncSession, args: dict) -> Any:
    project_id = int(args["project_id"])
    envs = await db.execute(
        select(Environment).where(Environment.project_id == project_id).order_by(Environment.id)
    )
    variables = await db.execute(
        select(Variable).where(Variable.project_id == project_id).order_by(Variable.id)
    )
    return {
        "environments": [
            {
                "id": e.id,
                "name": e.name,
                "base_url": e.base_url,
                "headers": _load(e.headers, {}),
            }
            for e in envs.scalars().all()
        ],
        # 变量值可能含敏感信息，只回名称与作用域，不回 value
        "variables": [
            {"id": v.id, "name": v.name, "scope": v.scope, "description": v.description}
            for v in variables.scalars().all()
        ],
    }


async def _list_exec_records(db: AsyncSession, args: dict) -> Any:
    stmt = select(ExecutionRecord)
    if args.get("project_id"):
        stmt = stmt.where(ExecutionRecord.project_id == int(args["project_id"]))
    if args.get("status"):
        stmt = stmt.where(ExecutionRecord.status == str(args["status"]))
    stmt = stmt.order_by(ExecutionRecord.id.desc()).limit(_clamp_limit(args.get("limit")))
    rows = await db.execute(stmt)
    return [
        {
            "id": r.id,
            "name": r.name,
            "target_type": r.target_type,
            "target_id": r.target_id,
            "status": r.status,
            "total": r.total,
            "passed": r.passed,
            "failed": r.failed,
            "skipped": r.skipped,
            "duration_ms": r.duration_ms,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows.scalars().all()
    ]


async def _get_exec_record(db: AsyncSession, args: dict) -> Any:
    rec = await db.get(ExecutionRecord, int(args["record_id"]))
    if not rec:
        return {"error": "执行记录不存在"}
    return {
        "id": rec.id,
        "name": rec.name,
        "target_type": rec.target_type,
        "target_id": rec.target_id,
        "status": rec.status,
        "total": rec.total,
        "passed": rec.passed,
        "failed": rec.failed,
        "skipped": rec.skipped,
        "duration_ms": rec.duration_ms,
        "triggered_by": rec.triggered_by,
        # 日志是失败分析的关键，但可能很长——交给统一截断兜底
        "logs": _load(rec.logs, rec.logs),
    }


async def _search_knowledge(db: AsyncSession, args: dict) -> Any:
    hits = await search_kb(
        db,
        int(args["kb_id"]),
        str(args.get("query") or ""),
        top_k=_clamp_limit(args.get("top_k") or 5),
    )
    return hits


ARTIFACT_KINDS = ("markdown", "python", "json", "yaml", "http", "text")


async def _emit_artifact(db: AsyncSession, args: dict) -> Any:
    """产出建议物。不写平台业务表——由 agent_loop 捕获后经 SSE 回前端，人工决定是否采纳。"""
    kind = str(args.get("kind") or "markdown").lower()
    if kind not in ARTIFACT_KINDS:
        kind = "text"
    title = str(args.get("title") or "未命名产物")
    content = str(args.get("content") or "")
    return {
        "__artifact__": {"title": title, "kind": kind, "content": content},
        "ok": True,
        "message": f"产物「{title}」已生成并展示给用户（尚未保存到平台，需用户确认）",
    }


# ==================== 注册表 ====================
Executor = Callable[[AsyncSession, dict], Awaitable[Any]]

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": "列出平台上的所有项目（id、名称、描述）。需要 project_id 时先调用它。",
        "parameters": {"type": "object", "properties": {}, "required": []},
        "executor": _list_projects,
    },
    {
        "name": "list_apis",
        "description": "列出接口定义（方法、路径、所属模块）。可按项目过滤、按名称或路径关键字搜索。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "项目 ID，不传则跨项目"},
                "keyword": {"type": "string", "description": "名称或路径关键字"},
                "limit": {"type": "integer", "description": f"返回条数，默认 {DEFAULT_LIMIT}，上限 {MAX_LIMIT}"},
            },
            "required": [],
        },
        "executor": _list_apis,
    },
    {
        "name": "get_api",
        "description": "获取单个接口的完整定义，含 headers / params / body / response_schema。",
        "parameters": {
            "type": "object",
            "properties": {"api_id": {"type": "integer", "description": "接口 ID"}},
            "required": ["api_id"],
        },
        "executor": _get_api,
    },
    {
        "name": "list_cases",
        "description": "列出测试用例（名称、类型 api/ui、方法、URL、断言数）。可按项目、类型、关键字过滤。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "项目 ID"},
                "case_type": {"type": "string", "enum": ["api", "ui"], "description": "用例类型"},
                "keyword": {"type": "string", "description": "用例名关键字"},
                "limit": {"type": "integer", "description": f"返回条数，默认 {DEFAULT_LIMIT}"},
            },
            "required": [],
        },
        "executor": _list_cases,
    },
    {
        "name": "get_case",
        "description": "获取单个用例的完整内容：请求、断言、提取器、UI 步骤、前置脚本。分析或改进用例前先调用它。",
        "parameters": {
            "type": "object",
            "properties": {"case_id": {"type": "integer", "description": "用例 ID"}},
            "required": ["case_id"],
        },
        "executor": _get_case,
    },
    {
        "name": "list_suites",
        "description": "列出用例套件及其内部用例编排顺序与失败策略。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "项目 ID"},
                "limit": {"type": "integer", "description": f"返回条数，默认 {DEFAULT_LIMIT}"},
            },
            "required": [],
        },
        "executor": _list_suites,
    },
    {
        "name": "list_environments",
        "description": "列出项目的环境（base_url、请求头）与变量名清单。注意：变量值不会返回。",
        "parameters": {
            "type": "object",
            "properties": {"project_id": {"type": "integer", "description": "项目 ID"}},
            "required": ["project_id"],
        },
        "executor": _list_environments,
    },
    {
        "name": "list_exec_records",
        "description": "列出测试执行记录（状态、通过/失败数、耗时）。排查失败趋势时使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "description": "项目 ID"},
                "status": {
                    "type": "string",
                    "enum": ["pending", "running", "passed", "failed", "error"],
                    "description": "按状态过滤",
                },
                "limit": {"type": "integer", "description": f"返回条数，默认 {DEFAULT_LIMIT}"},
            },
            "required": [],
        },
        "executor": _list_exec_records,
    },
    {
        "name": "get_exec_record",
        "description": "获取单条执行记录的详情与执行日志，用于定位失败原因。",
        "parameters": {
            "type": "object",
            "properties": {"record_id": {"type": "integer", "description": "执行记录 ID"}},
            "required": ["record_id"],
        },
        "executor": _get_exec_record,
    },
    {
        "name": "search_knowledge",
        "description": "在指定知识库中做语义检索，返回最相关的文档片段。回答依赖内部文档时使用。",
        "parameters": {
            "type": "object",
            "properties": {
                "kb_id": {"type": "integer", "description": "知识库 ID"},
                "query": {"type": "string", "description": "检索语句"},
                "top_k": {"type": "integer", "description": "命中条数，默认 5"},
            },
            "required": ["kb_id", "query"],
        },
        "executor": _search_knowledge,
    },
    {
        "name": "emit_artifact",
        "description": (
            "产出一份完整的建议物给用户，会在右侧面板中展示，用户可复制/下载/保存。"
            "生成测试用例 JSON、脚本代码、测试计划文档等成体量内容时**必须**用本工具，"
            "不要把长内容直接写在回复正文里。你没有权限修改平台数据，所有变更都以产物形式建议。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "产物标题"},
                "kind": {
                    "type": "string",
                    "enum": list(ARTIFACT_KINDS),
                    "description": "内容类型，决定前端高亮方式",
                },
                "content": {"type": "string", "description": "产物完整内容"},
            },
            "required": ["title", "kind", "content"],
        },
        "executor": _emit_artifact,
    },
]

_TOOL_MAP: dict[str, dict[str, Any]] = {t["name"]: t for t in TOOLS}


def tool_specs() -> list[dict[str, Any]]:
    """对外的中性工具描述（不含 executor），供 API 展示与 provider 适配。"""
    return [
        {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}
        for t in TOOLS
    ]


def truncate_result(payload: Any) -> str:
    """把工具结果序列化为文本，超限则截断并显式标注（模型据此知道数据不完整）。"""
    try:
        text = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(payload)
    raw = text.encode("utf-8")
    if len(raw) <= MAX_RESULT_BYTES:
        return text
    clipped = raw[:MAX_RESULT_BYTES].decode("utf-8", errors="ignore")
    return clipped + f"\n…（结果过长已截断至 {MAX_RESULT_BYTES} 字节，请缩小查询范围或分批查询）"


async def execute_tool(
    db: AsyncSession, name: str, args: dict[str, Any]
) -> tuple[bool, Any]:
    """执行工具，返回 (是否成功, 结果)。

    异常不外抛：转成 `{"error": ...}` 交给模型自行纠正（错误的参数、不存在的 ID 等），
    避免一次工具失败就中断整个 Agent 回合。
    """
    tool = _TOOL_MAP.get(name)
    if not tool:
        return False, {"error": f"未知工具：{name}"}
    try:
        result = await tool["executor"](db, args or {})
        return True, result
    except Exception as exc:  # noqa: BLE001
        return False, {"error": f"{type(exc).__name__}: {exc}"}
