"""接口夹具执行（§5.39）：conftest 式共享前后置的执行体。

平台原有三层前后置各自都不是 conftest：用例级 ``pre_*``/``post_*`` 每条用例各写一份、
接口资产级 ``pre_script`` 每次被步骤引用都跑一次、脚本模板库引用即拷贝。夹具补的是
「装载后隐式生效 + 按作用域只跑一次 + 自动倒序收尾」这三件事。

本模块**不写任何新的 HTTP / 沙箱 / 数据库代码**，三种夹具体全部复用现成能力：

===========  ==================================================================
夹具体        复用
===========  ==================================================================
接口          造一个合成单步用例喂 ``ApiCaseRunner.run``——断言、提取器、``${}`` 渲染、
             §5.33 硬拒发、环境头合并全部自动继承，不会与普通步骤长出两套行为
脚本          ``runner/precondition.py`` 的 ``run_pre_python`` / ``run_pre_js``
             （隔离子进程 / QuickJS，``set_var`` 已有）
清理 SQL      ``pytest_driver.run_postcondition``，一行不改地当函数用
===========  ==================================================================

挂载点只有两处（见 ``pytest_driver``）：``run_session`` 顶部（会话档，三条引擎路都在它
下面）与 ``exec_item``（用例档，三条路唯一公共入口）。

**失败语义**（刻意与既有各层对齐，不另立一套）：

- setup 失败 → 该档往下不再跑（pytest 语义：setup 链断了后面的 fixture 不会被请求），
  已经进入的夹具照样倒序 teardown。会话档失败时一个用例请求都不发。
- setup 被**跳过**（如 JS 未装 quickjs）→ 记 warn 并**继续**。诚实降级是本仓通例，
  谎报 failed 会把"环境缺件"说成"用例挂了"。
- 任何 teardown 失败 → 只记 warn/error，**绝不改用例状态**（对齐 run_postcondition）。

**已知边界**（实现事实，不是偏好）：用例档夹具在参数化数据注入**之前**跑，因此夹具体里
引用不到 ``${列名}``；夹具产生的变量进 ``runner.variables``（跨用例共享），不做 per-case
隔离——``ApiCaseRunner.run()`` 进门就清 ``temp_variables``，真隔离需要另加一套交接机制。
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 避免与 pytest_driver 形成 import 环
    from app.runner.pytest_driver import ExecItem, ExecSession


def _ms(start: float) -> int:
    return int((time.time() - start) * 1000)


def _rec(fx: dict, phase: str, kind: str, status: str, start: float, message: str = "") -> dict:
    """一条夹具执行记录。

    ``status`` 取 ok / warn / error / skipped，与 ``res["teardown"]`` 同一套取值——
    报告与日志两处渲染因此能共用一个色板，不用为夹具再认一种状态词。
    """
    return {
        "fixture_id": fx.get("id"),
        "name": fx.get("name") or "",
        "scope": fx.get("scope") or "session",
        "phase": phase,          # setup / teardown
        "kind": kind,            # api / script / sql / none
        "status": status,
        "duration_ms": _ms(start),
        "message": message,
    }


def _case_error_text(cr: Any) -> str:
    """从 CaseResult 里摘一句能定位的失败原因。

    先看步骤自己的 error（请求异常 / 接口前置炸了 / 硬拒发），再看第一条没过的断言——
    只说"夹具失败了"的话，现场还得再翻一层才知道是没连上还是断言不符。
    """
    for step in getattr(cr, "steps", None) or []:
        if step.error:
            return str(step.error)
        for a in step.assertions or []:
            if not a.get("passed"):
                return (
                    f"断言失败[{a.get('type')}]："
                    f"期望 {a.get('expected')!r}，实际 {a.get('actual')!r}"
                )
    return "未给出原因"


def _run_api_body(session: "ExecSession", fx: dict, api_id: int | None, phase: str) -> tuple[bool, str]:
    """把一个接口资产当「合成单步用例」跑一遍，返回 (成功, 说明)。

    走 ``ApiCaseRunner.run`` 而不是自己拼 httpx 请求：断言/提取/渲染/硬拒发全在那条路上，
    自己拼就等于让夹具和普通步骤长出两套行为（"用例里能跑、夹具里不能跑"）。
    """
    if not isinstance(api_id, int):
        return False, "夹具配置为「接口」但没有指定接口"
    runner = session.runner
    if runner is None:
        return False, "会话没有 runner，无法执行接口型夹具"
    tmpl = (session.apis or {}).get(api_id)
    if not tmpl:
        # 计划期已把夹具的 api_id 折进 plan.apis，走到这儿说明那条折叠断了
        return False, f"接口 #{api_id} 未随执行计划下发（计划期未装载）"

    synthetic = {
        "id": 0,
        "name": f"[夹具·{'setup' if phase == 'setup' else 'teardown'}] {fx.get('name') or ''}",
        "case_type": "api",
        "api_steps": [{"api_id": api_id}],
        # 刻意传空的 param_values：run() 进门会 `temp_variables = {}` 再 update 它，
        # 于是上一个执行项遗留的行变量不会渗进夹具的渲染上下文。
        "param_values": {},
    }
    cr = runner.run(synthetic)
    if cr.extracted:
        # 提取到的变量升格为跨用例变量。夹具的全部意义就是"后面的用例能用 ${token}"，
        # 而 scope=temp 的提取只落在 temp_variables 里、下一个 run() 进门就被清掉——
        # 那样夹具会静默失效。这里按夹具语义统一升格，并在文档里写明。
        runner.variables.update(cr.extracted)
    if cr.status == "passed":
        extra = f"，提取 {'、'.join(cr.extracted)}" if cr.extracted else ""
        return True, f"接口「{tmpl.get('name') or api_id}」执行通过{extra}"
    return False, f"接口「{tmpl.get('name') or api_id}」{cr.status}：{_case_error_text(cr)}"


def _run_script_body(session: "ExecSession", script: str, language: str | None) -> tuple[str, str]:
    """跑一段夹具脚本，返回 (status, 说明)。status ∈ ok / warn / error。"""
    from app.runner.precondition import run_pre_js, run_pre_python

    runner = session.runner
    variables = runner.variables if runner is not None else session.variables
    lang = (language or "python").lower()
    if lang == "python":
        res = run_pre_python(script, variables)
    elif lang in ("js", "javascript"):
        res = run_pre_js(script, variables)
    else:
        return "warn", f"未知脚本语言：{lang}"
    if res.get("skipped"):
        # 环境缺件（典型是没装 quickjs）：诚实记 warn 并继续，不谎报 failed
        return "warn", str(res.get("error") or "脚本被跳过")
    if not res.get("ok"):
        return "error", f"脚本执行失败：{res.get('error')}"
    new_vars = res.get("variables") or {}
    if isinstance(new_vars, dict):
        variables.update(new_vars)
    return "ok", "脚本执行完成"


def _run_sql_body(session: "ExecSession", fx: dict) -> tuple[str, str]:
    """跑夹具的清理 SQL。直接借用 run_postcondition，不另写一份 SQL 执行。"""
    from app.runner.pytest_driver import run_postcondition

    sink: dict = {}
    run_postcondition(
        session,
        {
            "post_language": "sql",
            "post_script": fx.get("teardown_script"),
            "post_db_conn_id": fx.get("teardown_db_conn_id"),
        },
        sink,
    )
    td = sink.get("teardown") or {}
    return str(td.get("status") or "skipped"), str(td.get("message") or "")


def run_fixtures_setup(
    session: "ExecSession", scope: str, item: "ExecItem | None" = None
) -> tuple[bool, list[dict], list[dict]]:
    """按 ``order_no`` 正序跑 ``scope`` 档夹具的 setup。

    :return: ``(ok, 记录列表, 已进入的夹具列表)``。``ok=False`` 时**后续夹具不再跑**；
        ``已进入的夹具`` 供调用方倒序 teardown（setup 失败的那个自己不 teardown，
        pytest 语义：它没成功进入过，收尾无从谈起）。
    """
    del item  # 目前不按执行项区分；留参数是为了让调用点的意图可读
    records: list[dict] = []
    entered: list[dict] = []
    for fx in session.fixtures or []:
        if (fx.get("scope") or "session") != scope:
            continue
        start = time.time()
        kind = fx.get("setup_kind") or "api"
        if kind == "api":
            ok, msg = _run_api_body(session, fx, fx.get("setup_api_id"), "setup")
            status = "ok" if ok else "error"
        elif kind == "script":
            script = (fx.get("setup_script") or "").strip()
            if not script:
                status, msg = "skipped", "夹具配置为「脚本」但脚本为空"
            else:
                status, msg = _run_script_body(session, script, fx.get("setup_language"))
        else:
            status, msg = "skipped", f"未知 setup 类型：{kind}"
        records.append(_rec(fx, "setup", kind, status, start, msg))
        if status == "error":
            return False, records, entered
        entered.append(fx)
    return True, records, entered


def run_fixtures_teardown(session: "ExecSession", entered: list[dict]) -> list[dict]:
    """LIFO 倒序跑 teardown。任何失败只记录、不抛、不改用例状态。"""
    records: list[dict] = []
    for fx in reversed(entered or []):
        kind = fx.get("teardown_kind") or "none"
        if kind == "none":
            continue
        start = time.time()
        try:
            if kind == "api":
                ok, msg = _run_api_body(session, fx, fx.get("teardown_api_id"), "teardown")
                status = "ok" if ok else "error"
            elif kind == "script":
                script = (fx.get("teardown_script") or "").strip()
                if not script:
                    status, msg = "skipped", "夹具 teardown 配置为「脚本」但脚本为空"
                else:
                    status, msg = _run_script_body(session, script, fx.get("teardown_language"))
            elif kind == "sql":
                status, msg = _run_sql_body(session, fx)
            else:
                status, msg = "skipped", f"未知 teardown 类型：{kind}"
        except Exception as exc:  # noqa: BLE001  收尾里的任何意外都不该波及执行结论
            status, msg = "error", f"teardown 异常：{exc}"
        records.append(_rec(fx, "teardown", kind, status, start, msg))
    return records


def fixture_notes(records: list[dict], *, prefix: str) -> list[str]:
    """把夹具记录里**需要用户知道的那些**转成计划提示行。

    只报 warn / error / skipped：全 ok 时逐条报会把 notes 刷成噪音，而"装载了几个"
    在计划期那行里已经说过。失败反过来必须每条都露出来——夹具是隐式生效的，
    不说出来的话现场只看到"变量没有"。
    """
    out: list[str] = []
    for r in records:
        if r.get("status") == "ok":
            continue
        phase = "前置" if r.get("phase") == "setup" else "后置"
        out.append(
            f"{prefix}夹具「{r.get('name')}」{phase}"
            f"（{r.get('status')}）：{r.get('message') or '无说明'}"
        )
    return out
