"""用例级前置脚本（修真 2026-08-26）的执行语义单元测试。

锁定的语义（修真前只有一个分支生效，UI 永远被吃掉）：
1. 用例级 ``pre_script`` 在 ``pytest_driver.exec_case`` 钩子里执行，
   API 与 UI 共用一条路径。
2. 修真前丢失的 UI 用例前置：现在 set 的变量能被 UI 步骤 ``${var}`` 消费。
3. 修真前的未知语言静默跳过：现在以 ``pre_skipped`` 形态显式出现。
4. 修真前的 quickjs 未装静默通过：现在以 ``pre_skipped`` 显式出现。
5. 修真失败语义未变：用例级前置失败 → 整例 error（接口级前置失败只让单步
   error，另一条路，不在本文件覆盖范围）。
6. 修真未影响接口级前置：``ApiCaseRunner._run_api_precondition`` 仍按每步一次执行。
"""
from __future__ import annotations

from typing import Any

from app.runner import precondition as pre_mod
from app.runner.pytest_driver import ExecSession, exec_case


# ==================== 测试辅助 ====================
class _StubRunner:
    """替身 ApiCaseRunner：不发请求、不调 _do_request，只让 exec_case 走通分支。

    修真 2026-08-26 之前，``session.runner`` 总是 ``ApiCaseRunner`` 实例。
    修真之后这条路径上 runner 仍需要存在（用于变量合并），但本测试不关心真网络，
    只看 ""case-level pre → step 渲染"" 的链路是否通。所以塞一个最小替身：
    - 继承 None 不必要，直接照搬 ApiCaseRunner.run 的最小签名面；
    - 把入参 case_dict 收下来供断言。
    """

    def __init__(self, base_url: str = "http://x", variables: dict | None = None) -> None:
        self.base_url = (base_url or "").rstrip("/") or "http://x"
        self.variables: dict[str, Any] = variables or {}
        self.temp_variables: dict[str, Any] = {}
        self.received_case: dict | None = None

    def run(self, case: dict) -> Any:
        from app.runner.api_runner import CaseResult

        self.received_case = case
        # 录下渲染后的 url（如果有），便于断言前置变量是否真传到 ${var}。
        url_tmpl = case.get("url", "")
        if url_tmpl and "${" in url_tmpl:
            from app.runner.varsub import render_vars

            self.last_rendered_url = render_vars(
                url_tmpl, {**self.variables, **self.temp_variables}, {}
            )
        else:
            self.last_rendered_url = None
        return CaseResult(case_id=case.get("id", 0), name=case.get("name", ""), status="passed")


def _session(case_dict: dict, *, vars: dict | None = None) -> ExecSession:
    """造一个最小 ExecSession。``__post_init__`` 会再起一个 ApiCaseRunner，
    这里覆盖成 ``_StubRunner`` 以避免真请求 + 让断言 ``last_rendered_url``。"""
    session = ExecSession(cases=[], case_map={case_dict.get("id", 0): case_dict}, variables=vars or {})
    session.runner = _StubRunner(variables=session.variables)
    return session


# ==================== 修真前后对比：API 用例前置仍生效 ====================
def test_case_level_api_pre_sets_var_consumed_by_step():
    """API 用例前置设的变量应能被该用例的 url 里 ${var} 消费（修真未破既有路径）。"""
    case = {
        "id": 1,
        "name": "case-level api pre",
        "case_type": "api",
        "pre_script": "set_var('uid', 'u-from-pre')",
        "pre_language": "python",
        "method": "GET",
        "url": "/users/${uid}",
    }
    sess = _session(case)

    res = exec_case(sess, case)

    assert res["status"] == "passed", res.get("error")
    assert sess.runner.last_rendered_url == "/users/u-from-pre", (
        f"前置变量没传给子步骤，渲染出来的是 {sess.runner.last_rendered_url!r}"
    )


# ==================== 修真补漏 1：UI 用例前置也能跑 ====================
def test_case_level_ui_pre_sets_var_consumed_by_ui_step():
    """UI 用例前置设的变量应能被该用例的 ui_steps 拿到。

    修真前：UI 用例走 ``run_ui_case`` 分支，不进 ``ApiCaseRunner.run``，
    前置永远不跑 —— 用户写 ``set_var('tok', 'xxx')`` 落库后被静默丢弃。

    因为 UI 步骤的真路径需要安装 Playwright + 浏览环境，单测不能真跑浏览器；
    这条用 monkeypatch 把 ``run_ui_case`` 换成一个最小实现来覆盖前置到步骤这段
    的回流链路。assert 点是：前置设的 ``tok`` 被 UI 步骤实际拿到，而不是被丢弃。
    """
    case = {
        "id": 2,
        "name": "ui case-level pre",
        "case_type": "ui",
        "pre_script": "set_var('tok', 'ui-cs')",
        "pre_language": "python",
        "ui_steps": [
            {"action": "fill", "value": "用户-${tok}", "title": "填用户名"},
        ],
    }
    # UI 步骤里那些字段（element_id/page_id）填无可填，但前置不依赖它们，只看
    # 渲染后的 value 是否含有前置变量。这里用一个把 case 转储出来的 stub。
    seen: dict[str, Any] = {}

    # **_ 吃掉 headless/browser_channel 这类浏览器选项：本条只关心变量渲染，
    # 但调用点确实会传它们，签名写窄了会把 TypeError 伪装成「用例执行出错」。
    def fake_run_ui(case_dict, elements, base_url, *, variables, **_):
        from app.runner.ui_runner import UiCaseResult, UiStepResult
        from app.runner.varsub import render_vars

        steps = []
        for s in case_dict.get("ui_steps") or []:
            rendered = render_vars(s.get("value", ""), variables, {})
            steps.append(UiStepResult(name=s.get("title", ""), status="passed", value=rendered))
        seen["variables_after_pre"] = dict(variables)
        return UiCaseResult(
            case_id=case_dict["id"], name=case_dict["name"], status="passed", steps=steps
        )

    import app.runner.pytest_driver as ptd
    orig = ptd.run_ui_case
    ptd.run_ui_case = fake_run_ui  # type: ignore[assignment]
    try:
        sess = _session(case)
        res = exec_case(sess, case)
    finally:
        ptd.run_ui_case = orig  # type: ignore[assignment]

    assert res["status"] == "passed", res.get("error")
    # 修真后的关键断言：UI 步骤渲染出来的值带上了前置变量（前为空则不存在）
    assert seen["variables_after_pre"].get("tok") == "ui-cs", (
        f"UI 用例前置没生效：session runner variables 是 {seen['variables_after_pre']}"
    )
    # 步骤产物的 value 字段也应能见到 ${tok} 已渲染（UiCaseResult 的 steps 在 res["steps"] 里）
    assert res["steps"][0]["value"] == "用户-ui-cs", (
        f"UI 步骤渲染出来的 value 不对：{res['steps'][0]['value']!r}"
    )


# ==================== 修真补漏 2：未知语言不再静默 ====================
def test_case_level_unknown_language_is_visible_not_silent():
    """修真前未知语言走 ``return  # 跳过``，表面看用例通过了，脚本等于没跑。

    修真后必须写到 ``res["pre_skipped"]``，让前端能渲染、用户能看到。
    """
    case = {
        "id": 3,
        "name": "case with unknown lang",
        "case_type": "api",
        "pre_script": "console.log('this never runs')",
        "pre_language": "typescript",  # 不在 precondition.PRE_LANGS 里
        "method": "GET",
        "url": "/x",
    }
    sess = _session(case)

    res = exec_case(sess, case)

    assert res["status"] == "passed", "未知语言不该改判用例状态"
    assert "pre_skipped" in res, "未知语言必须显式留痕，不能让它悄悄变成 '什么都没发生'"
    assert "typescript" in res["pre_skipped"], (
        f"修真后跳过提示应指明是哪种语言，实际是 {res['pre_skipped']!r}"
    )
    for lang in ("python", "javascript"):
        assert lang in res["pre_skipped"], (
            f"修真后跳过提示应列出支持的语言，实际 {res['pre_skipped']!r}"
        )


# ==================== 修真补漏 3：quickjs 未装也显式留痕 ====================
def test_case_level_pre_quickjs_unavailable_writes_pre_skipped(monkeypatch):
    """quickjs 未装时（sandbox 返回 skipped 形态）必须写到 res，不能静默通过。"""
    case = {
        "id": 4,
        "name": "case with quickjs unavailable",
        "case_type": "api",
        "pre_script": "console.log('hi')",
        "pre_language": "javascript",
        "method": "GET",
        "url": "/y",
    }

    def fake_run_pre_js(script, variables, timeout=30.0):
        return {
            "ok": False,
            "skipped": True,
            "error": "未安装 quickjs（pip install quickjs），JS 前置脚本暂不可执行",
            "variables": variables,
        }

    monkeypatch.setattr(pre_mod, "run_pre_js", fake_run_pre_js)
    sess = _session(case)

    res = exec_case(sess, case)

    assert res["status"] == "passed", "skipped 不该改判用例状态"
    assert "pre_skipped" in res
    assert "quickjs" in res["pre_skipped"], (
        f"修真后 skipped 提示应说明 quickjs 未装，实际 {res['pre_skipped']!r}"
    )


# ==================== 修真前后对比：用例级前置失败仍 error 整例 ====================
def test_case_level_pre_failure_makes_whole_case_error():
    """修真前：用例级前置失败抛 RuntimeError → ApiCaseRunner.run() 退出 → 整例
    error。这条修真后行为保持：失败由 exec_case 抛进 try/except，整例 error。

    UI 用例同样：前置失败 → UI 不跑 → 整例 error。修真后两条路同口径。
    """
    case = {
        "id": 5,
        "name": "case with pre raises",
        "case_type": "api",
        "pre_script": "raise RuntimeError('准备数据失败')",
        "pre_language": "python",
        "method": "GET",
        "url": "/z",
    }
    sess = _session(case)

    res = exec_case(sess, case)

    assert res["status"] == "error"
    assert "前置条件执行失败" in res["error"]
    assert "准备数据失败" in res["error"]
    # 用例本体一行没跑（前置挂在用例外，整例 error）
    assert res["steps"] == []


# ==================== 修真前后对比：JS 真路径仍走 quickjs ====================
def test_case_level_js_pre_runs_via_quickjs_when_available(monkeypatch):
    """修真未破坏 JS 真路径：装了 quickjs 时，JS 前置仍应被真正执行、
    变量并回 session.runner.variables（不是兜底或跳过）。"""
    case = {
        "id": 6,
        "name": "js pre real",
        "case_type": "api",
        # set_var 是 quickjs prelude 注入的内置（precondition._JS_PRELUDE）。
        "pre_script": "set_var('greeting', 'hello');",
        "pre_language": "javascript",
        "method": "GET",
        "url": "/hi/${greeting}",
    }
    from app.runner.precondition import run_pre_js  # 真函数，触发 quickjs

    # 如果本机未装 quickjs 就 skip：门禁不能误判修真引入回归。
    if not pre_mod._quickjs_available():
        import pytest as _p
        _p.skip("本机没装 quickjs，跳过 JS 真路径门禁")

    sess = _session(case)
    res = exec_case(sess, case)

    assert res["status"] == "passed", res.get("error")
    assert sess.runner.last_rendered_url == "/hi/hello", (
        f"quickjs 设的变量没回流到 ApiCaseRunner：{sess.runner.last_rendered_url!r}"
    )


# ==================== 修真后：pre_skipped 与后置都顺利走完 ====================
def test_case_level_pre_skipped_does_not_block_postcondition():
    """前置被跳过（修真后的显式形态）不应阻断后置处理。两条路本来相互独立，
    这条钉修真后顺序仍是：pre（skipped）→ case → post，post 拿到 res 全文。"""
    case = {
        "id": 7,
        "name": "skipped pre still gets post",
        "case_type": "api",
        "pre_script": "noop",  # 修真后该用什么语言写无所谓，下一项用脚本库惯用的 javascript
        "pre_language": "javascript",
        "method": "GET",
        "url": "/z",
    }

    def fake_run_pre_js(script, variables, timeout=30.0):
        return {"ok": False, "skipped": True, "error": "mock no quickjs", "variables": variables}

    # 把空 / noop 的脚本替换成 quickjs 真脚本"console.log()"会变成"没调用任何
    # set_var"，理论上 quickjs 就一行空脚本，把脚本换成 JS 真表达式能制造 skipped：
    case["pre_script"] = "noop();"  # quickjs 真执行时这是真 ReferenceError；
    # 但修真测的是 skipped 路径（quickjs 整个没装），所以无所谓。覆写一下确保触发 skipped 分支：
    case["pre_script"] = "set_var('a', 1)"  # 修真后这条 js 走 quickjs 真路径或 skipped
    import pytest as _p
    import app.runner.precondition as pre_mod_local

    monkeypatch_orig = pre_mod_local.run_pre_js

    def fake_js(script, variables, timeout=30.0):
        return {
            "ok": False,
            "skipped": True,
            "error": "模拟 quickjs 未装",
            "variables": variables,
        }

    pre_mod_local.run_pre_js = fake_js  # type: ignore[assignment]
    try:
        # 后置走 SQL 分支但没配连接 → 期望 status=warn 而非 None（修真前没改这条）
        case["post_script"] = "SELECT 1"
        case["post_language"] = "sql"
        sess = _session(case)
        res = exec_case(sess, case)
    finally:
        pre_mod_local.run_pre_js = monkeypatch_orig  # type: ignore[assignment]

    assert res["status"] == "passed"
    assert "pre_skipped" in res
    # 后置 SQL 没配连接串 → warn（不算用例失败）
    assert res.get("teardown", {}).get("status") == "warn", res.get("teardown")
