"""AI 任务式对话：目标 → LLM 生成计划 → 后台逐步执行 → SSE 进度 → 可验收成果。

设计要点：
- 执行搬后台 asyncio task（与 chat_runs 同思路）：创建请求立刻返回，进度靠
  ``GET /ai/tasks/{id}/stream`` 轮询式 SSE 补齐，关页面不中断执行。
- 每步是一次非流式 _call_llm_failover（带故障转移与本地降级），步骤产出写回
  plan_json（含半途崩溃也能看到跑到第几步），终态把最后一步产出记为 result。
- 终态三选一：completed / failed / aborted（用户 stop → cancel 后台协程）。
"""
from __future__ import annotations

import asyncio
import json
import re

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.core.sse import SSE_HEADERS, sse as _sse
from app.database import async_session_maker, get_db
from app.models.ai import AIChatTask, AIExpert, AIProject, ChatMessage, ChatSession, LLMConfig
from app.models.notification import CATEGORY_AI_CHAT, LEVEL_FAILURE, LEVEL_SUCCESS
from app.models.system import User
from app.services.inbox import push_notification

from .chat_artifacts import _extract_artifacts, _persist_artifacts, _strip_artifact_blocks
from .llm_client import _call_llm_failover

router = APIRouter(prefix="/tasks")

# 运行中的后台执行：task_id -> asyncio.Task（stop 端点靠它 cancel）
_task_runs: dict[int, asyncio.Task] = {}

_MAX_STEPS = 6
_MAX_STEP_OUTPUT_CHARS = 20000
_MAX_RESULT_CHARS = 20000

_PLAN_SYSTEM = (
    "你是自动化测试平台的任务规划器。把用户目标拆成 1-6 个步骤，识别步骤间的依赖关系，"
    "能并行的步骤尽量并行。只输出 JSON（不要 markdown 代码块之外的任何文字）："
    '{"steps":[{"title":"步骤标题","depends_on":[1]}]}'
    "字段说明：title 为步骤标题；depends_on 为依赖的步骤序号（从 1 开始，可多个），"
    "表示本步骤需等这些步骤全部完成后才能执行；无依赖的步骤省略 depends_on（隐式依赖前一步）。"
)


class PlanStepIn(BaseModel):
    """手动/模板提供的计划步骤：可指定该步用哪个专家、与哪些步骤并行。"""

    title: str = Field(min_length=1, max_length=200)
    expert_id: int | None = None
    # 相邻且 parallel_group 相同的步骤会并行执行；null/0 表示独立串行。
    parallel_group: int | None = None
    # 依赖的步骤序号（1-based）；这些步骤完成后本步才能执行，可表达跨步骤并行。
    depends_on: list[int] | None = None


class TaskIn(BaseModel):
    goal: str = Field(min_length=1)
    expert_id: int | None = None
    llm_config_id: int | None = None
    session_id: int | None = None
    # 协同项目空间：把任务挂进某个 AIProject。
    project_id: int | None = None
    # 显式计划：给了就跳过 LLM 规划直接按 steps 执行（多 Agent 分工/模板复用走这里）。
    plan_steps: list[PlanStepIn] | None = None


def _normalize_steps(raw: list) -> list[dict]:
    """把计划步骤整成运行态形状：补 index/status/output，保留 expert_id/parallel_group。"""
    out: list[dict] = []
    for i, s in enumerate(raw, 1):
        title = (s.get("title") if isinstance(s, dict) else str(s)) or f"步骤 {i}"
        step = {"index": i, "title": str(title)[:200], "status": "pending", "output": None}
        if isinstance(s, dict):
            if s.get("expert_id"):
                step["expert_id"] = int(s["expert_id"])
            if s.get("parallel_group"):
                step["parallel_group"] = int(s["parallel_group"])
            if s.get("depends_on"):
                step["depends_on"] = [int(d) for d in s["depends_on"]]
        out.append(step)
    return out


def _parse_plan(reply: str, goal: str) -> list[dict]:
    """从模型回复里抠出步骤清单；抠不出就退化为「直接完成」单步，绝不因为规划失败而整个任务失败。"""
    text = (reply or "").strip()
    candidates: list[str] = []
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        candidates.append(fence.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for cand in candidates:
        try:
            data = json.loads(cand)
        except (TypeError, ValueError):
            continue
        steps = data.get("steps") if isinstance(data, dict) else None
        if isinstance(steps, list) and steps:
            return _normalize_steps(steps[:_MAX_STEPS])
    return [{"index": 1, "title": f"直接完成：{goal[:60]}", "status": "pending", "output": None}]


def _step_messages(
    goal: str,
    steps: list[dict],
    outputs: list[str],
    index: int,
    expert: AIExpert | None,
) -> list[dict]:
    base = "你是自动化测试平台的 AI 助手，擅长接口测试、UI 自动化、性能测试与测试用例设计。"
    system = f"【领域专家】{expert.name}\n{expert.system_prompt}" if expert else base
    plan_lines = "\n".join(f"{s['index']}. {s['title']}" for s in steps)
    done = (
        "\n\n".join(f"【步骤 {i + 1} 输出】\n{o[:4000]}" for i, o in enumerate(outputs))
        or "（无）"
    )
    user = (
        f"总体目标：{goal}\n\n执行计划：\n{plan_lines}\n\n"
        f"已完成步骤的输出：\n{done}\n\n"
        f"现在执行第 {index + 1} 步：{steps[index]['title']}。"
        "请只产出这一步的具体结果，不要重复整个计划。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _decode_plan(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        steps = data.get("steps") if isinstance(data, dict) else None
        return steps if isinstance(steps, list) else []
    except (TypeError, ValueError):
        return []


def _task_view(row: AIChatTask) -> dict:
    return {
        "id": row.id,
        "session_id": row.session_id,
        "expert_id": row.expert_id,
        "goal": row.goal,
        "steps": _decode_plan(row.plan_json),
        "status": row.status,
        "current_step": row.current_step,
        "result": row.result,
        "error": row.error,
        "project_id": row.project_id,
        "flow_id": row.flow_id,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _resolve_cfg(db: AsyncSession, llm_config_id: int | None) -> LLMConfig | None:
    cfg = None
    if llm_config_id:
        cfg = await db.get(LLMConfig, llm_config_id)
    if cfg is None:
        cfg = await db.scalar(
            select(LLMConfig).where(LLMConfig.is_default == 1, LLMConfig.enabled == 1)
        )
    if cfg is None:
        cfg = await db.scalar(select(LLMConfig).where(LLMConfig.enabled == 1))
    return cfg


def _step_groups(steps: list[dict]) -> list[list[int]]:
    """把步骤按下标分组：相邻且 parallel_group 相同（非空非 0）的步骤进同一组并行执行。"""
    groups: list[list[int]] = []
    for i, s in enumerate(steps):
        pg = s.get("parallel_group")
        if pg and groups and steps[groups[-1][-1]].get("parallel_group") == pg:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def _batch_groups(steps: list[dict], groups: list[list[int]]) -> list[list[int]]:
    """在基础分组之上按 depends_on 再分批：依赖满足的组提前并行（跨步骤并行）。

    - 无 depends_on 时：每组一批，组间串行（向后兼容）。
    - 有 depends_on 时：依赖步骤所在组全部完成后，该组即可入批并行。
    """
    step_group: dict[int, int] = {}
    for gi, g in enumerate(groups):
        for i in g:
            step_group[i] = gi

    batches: list[list[int]] = []
    done: set[int] = set()
    pending = list(range(len(groups)))

    while pending:
        ready: list[int] = []
        rest: list[int] = []
        for gi in pending:
            deps: set[int] = set()
            has_dep = False
            for i in groups[gi]:
                for d in steps[i].get("depends_on") or []:
                    has_dep = True
                    d_idx = int(d) - 1  # 1-based -> 0-based
                    if 0 <= d_idx < len(steps) and d_idx in step_group:
                        deps.add(step_group[d_idx])
            # 无显式依赖 -> 隐式依赖紧邻前一组（保持「组间串行」语义）
            if not has_dep:
                if gi > 0:
                    deps = {gi - 1}
            if deps <= done:
                ready.append(gi)
            else:
                rest.append(gi)
        if not ready:
            raise ValueError("步骤依赖存在环或引用了不存在的步骤，无法调度")
        batches.append(ready)
        done.update(ready)
        pending = rest
    return batches


async def _execute(
    task_id: int,
    *,
    goal: str,
    expert_id: int | None,
    llm_config_id: int | None,
    session_id: int | None,
    user_id: int,
    maker=None,
    steps_override: list[dict] | None = None,
) -> None:
    """后台执行体：规划 → 逐步执行 → 落终态。测试可注入自己的 session maker。

    steps_override 非空时跳过 LLM 规划（模板/手动计划），步骤可带 expert_id
    （多 Agent 分工）与 parallel_group（相邻同组步骤 asyncio.gather 并行）。
    """
    maker = maker or async_session_maker
    try:
        async with maker() as db:
            base_expert = await db.get(AIExpert, expert_id) if expert_id else None
            cfg = await _resolve_cfg(db, llm_config_id)
            if steps_override:
                steps = _normalize_steps(steps_override)
            else:
                plan_reply, _ = await _call_llm_failover(
                    db,
                    cfg,
                    [{"role": "system", "content": _PLAN_SYSTEM}, {"role": "user", "content": f"目标：{goal}"}],
                    {},
                )
                steps = _parse_plan(plan_reply, goal)
            # 步骤级专家：一次性取齐（取不到的运行时回退 base_expert）。
            step_expert_ids = {s["expert_id"] for s in steps if s.get("expert_id")}
            step_experts: dict[int, AIExpert] = {}
            if step_expert_ids:
                rows = (
                    await db.scalars(select(AIExpert).where(AIExpert.id.in_(step_expert_ids)))
                ).all()
                step_experts = {r.id: r for r in rows}
            row = await db.get(AIChatTask, task_id)
            row.plan_json = json.dumps({"steps": steps}, ensure_ascii=False)
            row.status = "running"
            await db.commit()

            outputs: list[str] = []
            groups = _step_groups(steps)
            for batch in _batch_groups(steps, groups):
                batch_indices = [i for gi in batch for i in groups[gi]]
                row = await db.get(AIChatTask, task_id)
                row.current_step = batch_indices[0] + 1
                await db.commit()
                if len(batch_indices) == 1:
                    i = batch_indices[0]
                    out, _used = await _call_llm_failover(
                        db,
                        cfg,
                        _step_messages(goal, steps, outputs, i, step_experts.get(steps[i].get("expert_id")) or base_expert),
                        {},
                    )
                    batch_outputs = [out or ""]
                else:
                    # 并行组：共享 AsyncSession 不能并发用，每步各开一个会话。
                    async def _run_one(i: int) -> str:
                        async with maker() as sdb:
                            out, _u = await _call_llm_failover(
                                sdb,
                                cfg,
                                _step_messages(goal, steps, outputs, i, step_experts.get(steps[i].get("expert_id")) or base_expert),
                                {},
                            )
                            return out or ""

                    batch_outputs = list(await asyncio.gather(*[_run_one(i) for i in batch_indices]))
                outputs.extend(batch_outputs)
                for i, out in zip(batch_indices, batch_outputs):
                    steps[i]["status"] = "done"
                    steps[i]["output"] = out[:_MAX_STEP_OUTPUT_CHARS]
                row = await db.get(AIChatTask, task_id)
                row.plan_json = json.dumps({"steps": steps}, ensure_ascii=False)
                await db.commit()

            row = await db.get(AIChatTask, task_id)
            row.result = (outputs[-1] if outputs else None) or None
            if row.result:
                row.result = row.result[:_MAX_RESULT_CHARS]
            row.status = "completed"
            # 产物落库：结果里的 PRISM-ARTIFACT 围栏块存入 Skills 产物库（可下载交付物），
            # 正文替换成「📦 产物已落库」提示行；失败不拖垮任务终态。
            artifact_count = 0
            if row.result:
                try:
                    arts = _extract_artifacts(row.result)
                    if arts:
                        artifact_count = await _persist_artifacts(
                            db, arts, skill_id=None, session_id=session_id
                        )
                        row.result = _strip_artifact_blocks(row.result)
                except Exception:  # noqa: BLE001
                    artifact_count = 0
            # 成果同步进所属会话（存在且不在生成中才写，避免与 chat 的 run 抢历史）
            if session_id:
                try:
                    s = await db.get(ChatSession, session_id)
                    if s is not None and (s.generation_status or "idle") != "processing":
                        db.add(
                            ChatMessage(
                                session_id=session_id,
                                role="assistant",
                                content=row.result or goal,
                                meta=json.dumps({"task": task_id}, ensure_ascii=False),
                            )
                        )
                        await db.commit()
                except Exception:  # noqa: BLE001 成果落会话失败不影响任务终态
                    pass
            await db.commit()
            # 终态通知：completed/failed 进铃铛；aborted 是用户自己停的，不通知
            # （与 generation_state._notify_generation 同口径）。
            try:
                await push_notification(
                    user_id=user_id,
                    category=CATEGORY_AI_CHAT,
                    level=LEVEL_SUCCESS,
                    title=f"✅ AI 任务已完成：{goal[:40]}",
                    body=(
                        f"{len(steps)} 个步骤执行完毕"
                        + (f"，{artifact_count} 个产物已存入 Skills 产物库" if artifact_count else "")
                    ),
                    source_id=session_id,
                )
            except Exception:  # noqa: BLE001 通知失败不影响终态
                pass
    except asyncio.CancelledError:
        try:
            async with maker() as db:
                row = await db.get(AIChatTask, task_id)
                if row is not None and row.status not in ("completed", "failed"):
                    row.status = "aborted"
                    row.error = "用户终止"
                    await db.commit()
        finally:
            raise
    except Exception as exc:  # noqa: BLE001
        async with maker() as db:
            row = await db.get(AIChatTask, task_id)
            if row is not None:
                row.status = "failed"
                row.error = str(exc)[:2000] or type(exc).__name__
                await db.commit()
                try:
                    await push_notification(
                        user_id=user_id,
                        category=CATEGORY_AI_CHAT,
                        level=LEVEL_FAILURE,
                        title=f"❌ AI 任务失败：{goal[:40]}",
                        body=(str(exc) or type(exc).__name__)[:160],
                        source_id=session_id,
                    )
                except Exception:  # noqa: BLE001
                    pass


def _pop_run(task_id: int) -> None:
    _task_runs.pop(task_id, None)


@router.post("")
async def create_chat_task(
    payload: TaskIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    if payload.session_id:
        s = await db.scalar(
            select(ChatSession).where(
                ChatSession.id == payload.session_id, ChatSession.user_id == current.id
            )
        )
        if s is None:
            raise NotFoundError("会话不存在")
    steps_override = None
    if payload.plan_steps:
        steps_override = [
            {"title": st.title, "expert_id": st.expert_id, "parallel_group": st.parallel_group}
            for st in payload.plan_steps[:_MAX_STEPS]
        ]
    if payload.project_id:
        p = await db.scalar(
            select(AIProject).where(AIProject.id == payload.project_id, AIProject.created_by == current.id)
        )
        if p is None:
            raise NotFoundError("协同项目不存在")
    row = AIChatTask(
        session_id=payload.session_id,
        expert_id=payload.expert_id,
        goal=payload.goal.strip(),
        plan_json=json.dumps({"steps": []}, ensure_ascii=False),
        status="planning",
        project_id=payload.project_id,
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    task = asyncio.create_task(
        _execute(
            row.id,
            goal=row.goal,
            expert_id=payload.expert_id,
            llm_config_id=payload.llm_config_id,
            session_id=payload.session_id,
            user_id=current.id,
            steps_override=steps_override,
        )
    )
    _task_runs[row.id] = task
    task.add_done_callback(lambda _t, tid=row.id: _pop_run(tid))
    return {"code": 200, "message": "任务已创建并开始执行", "data": _task_view(row)}


async def _get_owned_task(db: AsyncSession, task_id: int, user_id: int) -> AIChatTask:
    row = await db.scalar(
        select(AIChatTask).where(AIChatTask.id == task_id, AIChatTask.created_by == user_id)
    )
    if row is None:
        raise NotFoundError("任务不存在")
    return row


@router.get("")
async def list_tasks(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(AIChatTask)
            .where(AIChatTask.created_by == current.id)
            .order_by(AIChatTask.id.desc())
            .limit(50)
        )
    ).scalars().all()
    return {"code": 200, "message": "success", "data": [_task_view(row) for row in rows]}


@router.get("/{task_id}")
async def get_task(
    task_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned_task(db, task_id, current.id)
    return {"code": 200, "message": "success", "data": _task_view(row)}


@router.get("/{task_id}/stream")
async def stream_task(
    task_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    await _get_owned_task(db, task_id, current.id)

    async def gen():
        last = None
        # 上限 3600 秒：到点还没终态就断流，前端可再拉详情；绝不无限吊连接。
        for _ in range(3600):
            async with async_session_maker() as s:
                row = await s.get(AIChatTask, task_id)
            if row is None:
                yield _sse({"error": "任务不存在"})
                break
            snap = _task_view(row)
            cur = json.dumps(snap, ensure_ascii=False, sort_keys=True, default=str)
            if cur != last:
                yield _sse({"task": snap})
                last = cur
            if row.status in ("completed", "failed", "aborted"):
                break
            await asyncio.sleep(1)
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/{task_id}/stop")
async def stop_task(
    task_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned_task(db, task_id, current.id)
    task = _task_runs.get(task_id)
    cancelled = False
    if task is not None and not task.done():
        task.cancel()
        cancelled = True
    else:
        if row.status not in ("completed", "failed", "aborted"):
            row.status = "aborted"
            row.error = "用户终止"
            await db.commit()
    return {
        "code": 200,
        "message": "已请求终止任务" if cancelled else "任务不在运行中",
        "data": {"id": task_id, "cancelled": cancelled},
    }
