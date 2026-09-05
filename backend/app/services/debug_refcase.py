"""调试期代跑「引用用例」（用例级 ``pre_ref_case_id``）。

用例级"先跑另一个用例"的**执行侧**一直是有的（``pytest_driver.exec_case_with_refs``），
但两个调试端点都不跑它——于是「上一个用例提取出来的」变量（登录 token 最典型）在调试里
永远未命中，界面只会说"占位符未命中"。这里把执行期那条路**原样借来**：

    build_plan → ExecSession → exec_case_with_refs

刻意不自己写一遍遍历：另写一套的话，"调试通了"就又一次证明不了"执行能通"——本仓在
body 解析、变量替换、前置脚本上已经栽过三次。

三条与执行期**刻意不同**的地方，都是"人在等"决定的：

1. **整条链有墙钟上限**（``REF_CHAIN_TIMEOUT``）。正式执行没有这个上限（要跑完），
   调试链子长了必须掐断，不能让界面无限转圈。
2. **失败阻断**。执行期是"引用用例失败不阻断主用例"（``except Exception: pass``），
   调试的目的就是定位，所以失败直接回 ``ok=False`` 并说明是**引用用例**失败，
   与"本脚本/本请求失败"分开。
3. **不落任何痕迹**：不建执行记录、不发 SSE、不写 HTML 报告（``progress=None``）。

**它是真跑**：引用用例会真实打被测系统，登录/下单/改数据都会发生一次。这是调试要还原
执行期的代价，界面必须显式告知，不能让人以为"调试是干跑"。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models.testdesign import TestCase

#: 整条引用链的墙钟上限（秒）。
REF_CHAIN_TIMEOUT = 60.0


async def collect_ref_chain(db: AsyncSession, head_id: int) -> list[int]:
    """顺着 ``pre_ref_case_id`` 收集整条链，返回 [head, 它引用的, ……]。

    环在这里自然断开（``seen`` 判重），与执行期 ``visited`` 同口径——不报错，
    因为 A→B→A 在执行期是"跑一次就停"，调试没理由更严。
    """
    ids: list[int] = []
    seen: set[int] = set()
    cur: int | None = head_id
    while cur is not None and cur not in seen:
        seen.add(cur)
        case = await db.get(TestCase, cur)
        if case is None:
            break
        ids.append(case.id)
        cur = case.pre_ref_case_id
    return ids


def _fail(ref_case_id: int, error: str, elapsed_ms: int = 0) -> dict[str, Any]:
    return {
        "ok": False,
        "variables": {},
        "ref_case": {
            "id": ref_case_id,
            "name": "",
            "status": "error",
            "error": error,
            "elapsed_ms": elapsed_ms,
        },
    }


async def run_ref_case_for_debug(
    db: AsyncSession, *, ref_case_id: int, env_id: int | None = None
) -> dict[str, Any]:
    """跑引用用例（含它自己的引用链），返回 ``{ok, variables, ref_case}``。

    ``variables`` 是跑完之后的整份变量表（取自 ``session.runner.variables``，
    与执行期同一个源），调用方把它并进自己的 base 变量即可。
    """
    # 局部导入：exec_engine → pytest_driver 这条链很重（pytest 插件、runner），
    # 而绝大多数调试请求根本不带 ref_case_id，不该为它付导入成本。
    from app.runner.pytest_driver import ExecSession, exec_case_with_refs
    from app.services.exec_engine import build_plan

    chain = await collect_ref_chain(db, ref_case_id)
    if not chain:
        return _fail(ref_case_id, "引用的用例不存在")

    # 整条链都装进 case_map：只装 head 的话，head 自己的引用会因 `case_map.get()`
    # 拿不到而**静默跳过**（递归悄悄断在第一层，比报错更难查）。
    plan = await build_plan(db, case_ids=chain, env_id=env_id)
    head = plan.case_map.get(ref_case_id)
    if head is None:
        return _fail(ref_case_id, "引用的用例不在可执行计划里（可能被禁用或不属于该项目）")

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
        progress=None,  # 调试不发 SSE：这次代跑不属于任何执行记录
        workers=1,  # 跨用例变量传递必须串行（并发模式每个 worker 用变量快照）
    )

    started = time.time()
    try:
        res = await asyncio.wait_for(
            run_in_threadpool(exec_case_with_refs, session, head, set()),
            REF_CHAIN_TIMEOUT,
        )
    except asyncio.TimeoutError:
        return _fail(
            ref_case_id,
            f"引用用例超过 {int(REF_CHAIN_TIMEOUT)} 秒未跑完（调试有墙钟上限，正式执行没有）",
            int((time.time() - started) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        return _fail(ref_case_id, f"引用用例执行异常: {exc}", int((time.time() - started) * 1000))

    elapsed_ms = int((time.time() - started) * 1000)
    # 变量只有一份源：runner 在时以它为准（前置脚本、提取器都写这份）。
    variables = dict(session.runner.variables if session.runner else session.variables)
    status = str((res or {}).get("status") or "")
    return {
        # 只有 passed 才算通：调试里引用用例失败要阻断（与执行期"不阻断"刻意不同）
        "ok": status == "passed",
        "variables": variables,
        "ref_case": {
            "id": ref_case_id,
            "name": str(head.get("name") or ""),
            "status": status or "unknown",
            "error": (res or {}).get("error"),
            "elapsed_ms": elapsed_ms,
        },
    }
