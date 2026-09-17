"""§1.5 前后置 JavaScript 的**真执行**与**不静默**。

这一组要钉的不是"有没有 run_pre_js 这个函数"（那早就有），而是三件更容易在后续
改动里悄悄失效的事：

1. **JS 真的在跑**，不是被跳过：quickjs 在 `requirements.txt` 里是硬依赖，本机装了
   就必须回 ``ok=True``；前置与后置两条路都要证明。
   **但 CI 上它被过滤掉了**（`.github/workflows/ci.yml` 头部第 1 条：Linux 上不一定有
   现成 wheel）→ 这一组用 `@requires_quickjs` **诚实跳过**，并在 reason 里写明这是
   **已知的覆盖缺口**。缺件报红等于把"没装包"说成"功能坏了"。
2. **沙箱边界是真的**（不是文档里写的）：`require` / `setTimeout` / `fetch` 在
   QuickJS 上下文里没有，`console` 是本仓在 `_JS_PRELUDE` 里补的——所以不能给
   "console 是运行环境自带的" 这种错觉留口子。
3. **跑不了的时候必须留痕**：未知语言、未装 quickjs，四条路（用例级 / 接口级 /
   压测 / 调试端点）全都要说出来。静默删的现场表现是"脚本写在那里、用例通过了、
   脚本没生效"——最难查的一类偏差。

第 3 条是本轮修真的重点：用例级那条路 2026-08-26 就修好了，而**接口级与压测两条路
当时漏改**，同一个毛病在三个调用点里只治好了一个。下面用 parametrize 把三条路
摆在一起，就是为了让"只修了一条"这种漏改下次没法再溜过去。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.runner import precondition as pre_mod
from app.runner.pytest_driver import ExecSession, run_postcondition

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"

# CI 会过滤掉 quickjs（见 `.github/workflows/ci.yml` 头部第 1 条），而本仓对它的态度是
# **探测式降级**：没装时 `run_pre_js` 回 ``skipped`` 并留痕，不诈称执行。
# 所以"JS 真的在跑"这一类用例在缺件时必须**诚实跳过**、不是报红 —— 报红会把
# "环境缺件"说成"代码坏了"，而 CI 上这个缺件是**故意的**。
# 「跑不了的时候必须留痕」那一类（未知语言 / 未装 quickjs 的降级提示）照常跑。
requires_quickjs = pytest.mark.skipif(
    not pre_mod._quickjs_available(),
    reason="本机没有 quickjs（CI 会过滤掉它，见 .github/workflows/ci.yml）："
           "JS 执行类用例跳过，属**已知的覆盖缺口**；降级留痕类仍会跑。"
           "装法：pip install quickjs",
)


# ==================== 1. JS 真的在跑 ====================


def test_quickjs_availability_is_declared_not_assumed():
    """把"本机有没有 quickjs"做成一条**看得见**的结果，而不是让它静默消失。

    有 → 通过，下面那批"JS 真的在跑"照跑。
    没有 → **跳过并写明原因**（CI 上就是这样）。quickjs 是二进制 wheel，换平台可能
           没有对应 wheel —— 真遇到那种机器，这条的 reason 就是答案。

    **为什么这里不报红**：缺件是环境事实，不是代码坏了。原来这里写的是
    `assert _quickjs_available()`，在 CI 上**必然红**（CI 故意过滤掉 quickjs），
    于是"CI 有一条常驻红"会被当成噪声，真正的新红反而没人看。
    "跑不了的时候必须留痕"这件事由下面第 3 组用例负责证明，不靠这条。
    """
    if not pre_mod._quickjs_available():
        pytest.skip(
            "本机没有 quickjs（CI 会过滤掉它，见 .github/workflows/ci.yml 头部第 1 条）"
            "→ JS 前后置脚本降级为 skipped，本文件里「JS 真的在跑」那一组全部跳过。"
            "这是**已知的覆盖缺口**，不是「跑过了」。装法：pip install quickjs"
        )


@requires_quickjs
def test_js_precondition_really_executes_and_writes_variables():
    """`set_var` / `VARIABLES` / `console.log` / 中文，四样一起过。

    中文必须进这条：本仓界面与变量名全是中文，JS 沙箱里若有一处编码没对齐，
    症状是"脚本成功、变量值变成问号"，比报错难查得多。
    """
    res = pre_mod.run_pre_js(
        "set_var('订单号', 'NO-' + (1 + 1));\n"
        "console.log('准备完成', VARIABLES['入参']);",
        {"入参": "中文入参"},
    )

    assert res.get("skipped") is not True, f"quickjs 装了却走了跳过分支：{res}"
    assert res["ok"] is True, res
    assert res["variables"]["订单号"] == "NO-2", res["variables"]
    assert res["set_keys"] == ["订单号"], res["set_keys"]
    assert res["output"] == "准备完成 中文入参", repr(res["output"])


@requires_quickjs
def test_js_postcondition_really_executes():
    """后置走的是同一个沙箱：`run_postcondition` 的 js 分支必须真跑。

    后置最容易退化成"看着 ok 其实没跑"——它的结果不参与用例状态判定（设计如此），
    所以真跑了没有只有 `teardown.status` 这一处痕迹。
    """
    session = ExecSession(cases=[], case_map={}, variables={"uid": "u-1"})
    res: dict = {}

    run_postcondition(
        session,
        {"post_language": "javascript", "post_script": "console.log('清理', VARIABLES['uid']);"},
        res,
    )

    assert res["teardown"]["status"] == "ok", res["teardown"]


@requires_quickjs
def test_js_alias_lang_js_is_accepted():
    """`js` 是历史别名：前端下拉不发这个值，但老数据里可能存着。

    删掉这个别名等于把老用例的脚本静默作废——所以它必须一直在 `PRE_LANGS` 里。
    """
    assert "js" in pre_mod.PRE_LANGS

    session = ExecSession(cases=[], case_map={}, variables={})
    res: dict = {}
    run_postcondition(
        session, {"post_language": "js", "post_script": "set_var('a', 1);"}, res
    )
    assert res["teardown"]["status"] == "ok", res["teardown"]


@requires_quickjs
def test_js_precondition_feeds_the_step_url_end_to_end():
    """端到端：接口资产上的 JS 前置 → `set_var` → 该步 URL 的 `${var}` 被替掉。

    前面几条验的是"沙箱本身跑得动"，这条验的是**接线**：沙箱的产出真能走到请求
    组装那一步。分开写是因为这两件事坏掉的症状完全不同——沙箱坏了是报错，
    接线坏了是"脚本成功、变量没人用"，后者静默得多。
    """
    from app.runner.api_runner import ApiCaseRunner, StepResult

    apis = {
        7: {
            "id": 7,
            "method": "GET",
            "path": "/u/${uid}",
            "pre_script": "set_var('uid', 'from-js-' + 7);",
            "pre_language": "javascript",
        }
    }
    runner = ApiCaseRunner(base_url="http://x", apis=apis)
    seen: list[str] = []

    def fake_do_request(step_case):
        seen.append(runner._render(step_case.get("url", "")))
        step = StepResult(name="s", status="passed")
        step.response = {"status_code": 200, "headers": {}, "body": {}}
        return step

    runner._do_request = fake_do_request  # type: ignore[assignment]
    runner.run({"id": 1, "name": "c", "api_steps": [{"api_ids": [7]}]})

    assert seen == ["/u/from-js-7"], f"JS 前置的变量没走到请求组装：{seen}"


# ==================== 2. 沙箱边界 ====================


@requires_quickjs
@pytest.mark.parametrize(
    "expr",
    ["require('fs')", "setTimeout(function(){}, 1)", "fetch('http://x')"],
)
def test_node_only_globals_are_absent(expr):
    """`require` / `setTimeout` / `fetch` 在 QuickJS 里**不存在**。

    这不是"没测到"，是本仓量过并写进 `JsSandboxNote` 给用户看的事实。若哪天有人
    给沙箱补上 `fetch`，这条会红——那时要一起改的是给用户看的说明，不是这条测试。
    """
    res = pre_mod.run_pre_js(f"{expr};", {})

    assert res["ok"] is False, f"{expr} 竟然可用，沙箱边界被改了：{res}"
    assert "ReferenceError" in (res.get("error") or ""), res.get("error")


@requires_quickjs
def test_console_is_provided_by_our_own_prelude():
    """`console` 不是运行环境自带的，是本仓 `_JS_PRELUDE` 补的。

    所以 `console.log` 一旦坏掉，症状是"整段脚本 ReferenceError"，而用户看着
    自己的代码会以为是自己写错了——这条守着"补丁还在"。
    """
    assert "console" in pre_mod._JS_PRELUDE

    res = pre_mod.run_pre_js("console.warn('x');", {})
    assert res["ok"] is True, res
    assert res["output"] == "x", repr(res["output"])


@requires_quickjs
def test_infinite_loop_is_cut_off_by_the_time_limit():
    """`while(true){}` 必须被掐断，且报错要说人话。

    `set_time_limit` 的单位是**秒**（C 的 `clock()`），历史上有过 `timeout*1000`
    的写法——那等于批了 8.3 小时，"30 秒超时"这句承诺从来没生效过。这条守着单位。
    """
    res = pre_mod.run_pre_js("while(true){}", {}, timeout=2)

    assert res["ok"] is False, res
    assert "超时" in (res.get("error") or ""), res.get("error")


# ==================== 3. 跑不了的时候必须留痕 ====================


def test_without_quickjs_the_sandbox_says_skipped_not_failed(monkeypatch):
    """quickjs 未装是**跳过**，不是"脚本写错了"。

    两者都让 `ok=False`，区别只在 `skipped` 标记；把它抹平的话，用户会去改一段
    本来没问题的脚本。降级路径必须一直有人守着（二进制 wheel 换平台就可能没有）。
    """
    monkeypatch.setattr(pre_mod, "_quickjs_available", lambda: False)

    res = pre_mod.run_pre_js("set_var('a', 1)", {})

    assert res["ok"] is False
    assert res["skipped"] is True
    assert "quickjs" in res["error"], res["error"]


def test_case_level_unknown_language_is_recorded(monkeypatch):
    """用例级：未知语言写进 `pre_skipped`，且**不改判用例状态**。

    这里直接调 `_run_case_precondition`（不跑整例）——本文件关心的是"留痕了没有"，
    整例状态那条已经由 `test_exec_case_precondition` 守着。
    """
    from app.runner.pytest_driver import _run_case_precondition

    session = ExecSession(cases=[], case_map={}, variables={})
    case = {"pre_script": "console.log('never')", "pre_language": "typescript"}

    _run_case_precondition(session, case)

    note = case.get("_pre_skipped")
    assert note, "未知语言被静默删了"
    assert "typescript" in note
    for lang in pre_mod.PRE_LANGS:
        assert lang in note, f"提示没列出支持的语言 {lang}：{note!r}"


def test_api_level_unknown_language_is_recorded():
    """接口级（§1.5 本轮修真）：原来这里是 ``return  # 未知语言，跳过``——静默删。

    接口级前置是**每步一次**，静默删的后果比用例级更隐蔽：该步照样 passed，
    而"这一步的前置从来没准备过数据"在报告里一个字都没有。
    """
    from app.runner.api_runner import ApiCaseRunner

    runner = ApiCaseRunner(base_url="http://x", apis={})
    sink: dict = {}

    runner._exec_pre_script("console.log('never')", "typescript", sink)

    assert sink.get("_pre_skipped"), "接口级未知语言被静默删了"
    assert "typescript" in sink["_pre_skipped"]


def test_perf_level_unknown_language_is_recorded():
    """压测（§1.5 本轮修真）：原来同样是 ``return None  # 未知语言，跳过``。

    压测现场最难查"脚本没跑"：一个没生效的前置脚本不会让任何吞吐/错误率指标变红。
    """
    from app.services.perf_scenario import UserContext

    ctx = UserContext()

    err = ctx._run_one_precondition(
        {"pre_script": "console.log('never')", "pre_language": "typescript"}
    )

    assert err is None, "未知语言不该被判成执行失败（它只是跳过）"
    assert ctx.variables.get("_pre_skipped"), "压测未知语言被静默删了"
    assert "typescript" in ctx.variables["_pre_skipped"]


def test_postcondition_unknown_language_is_recorded():
    """后置：未知语言落到 `teardown.status == skipped` 并带话术。

    后置的清理没跑，如果只留一个 `skipped` 而没有原因，看报告的人会以为
    "没有后置脚本"，而不是"后置脚本没被执行"。
    """
    session = ExecSession(cases=[], case_map={}, variables={})
    res: dict = {}

    run_postcondition(
        session, {"post_language": "ruby", "post_script": "puts 1"}, res
    )

    assert res["teardown"]["status"] == "skipped", res["teardown"]
    assert "ruby" in res["teardown"]["message"], res["teardown"]
    assert "跳过" in res["teardown"]["message"], res["teardown"]


def test_unknown_language_note_lists_the_supported_languages():
    """话术是**一份**，四个调用点共用；它必须始终列全支持的语言。

    这条是给"语言表扩了但话术没跟上"兜底的：话术由 `PRE_LANGS` 生成，
    所以只要 `PRE_LANGS` 加一项，四个调用点的提示同时跟着变。
    """
    note = pre_mod.unknown_language_note("ruby")
    for lang in pre_mod.PRE_LANGS:
        assert lang in note, f"{lang} 没出现在提示里：{note!r}"

    assert "后置" in pre_mod.unknown_language_note("ruby", "后置")


# ==================== 4. 依赖与单一来源守卫 ====================


def test_quickjs_is_a_hard_dependency_in_requirements():
    """`quickjs` 必须是 requirements 里的**未注释**行。

    它一旦被注释掉/删掉，所有 JS 前后置脚本会安静地降级成 skipped——功能还在、
    测试还绿，只有用户发现脚本没跑。§1.5 的前提就是"运行时真的装得上"。
    """
    text = REQUIREMENTS.read_text(encoding="utf-8")
    active = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    assert any(
        re.match(r"^quickjs\b", line) for line in active
    ), f"requirements.txt 里没有启用 quickjs（当前有效行里找不到）：{active[-8:]}"


def test_language_table_has_a_single_source_of_truth():
    """语言表只有一份（`precondition.PRE_LANGS`），别处不许再定义副本。

    历史教训：用例级有一条 `_CASE_PRE_LANGS`，接口级与压测各有一份隐含口径，
    2026-08-26 修"未知语言要留痕"时只改了用例级那条。这条用源码扫描挡住回潮。
    """
    backend = Path(__file__).resolve().parents[1]
    offenders: list[str] = []

    for path in (backend / "app").rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        # 找形如 ("python", "js", "javascript") 的字面量元组，排除唯一权威处
        if path.name == "precondition.py":
            continue
        if re.search(r"\(\s*[\"']python[\"']\s*,\s*[\"']js[\"']", src):
            offenders.append(str(path.relative_to(backend)))

    assert not offenders, (
        "发现第二份脚本语言表（应改为 import precondition.PRE_LANGS）："
        + ", ".join(offenders)
    )


@requires_quickjs
def test_js_result_shape_matches_python_so_the_panel_can_render_both():
    """JS 的返回结构必须与 Python 逐键对齐。

    调试面板与执行引擎都按同一组键读（`ok` / `output` / `set_keys` / `variables`），
    JS 少一个键就少显示一块——而这种缺失在界面上表现为"这块本来就没有"。
    """
    py = pre_mod.run_pre_python("set_var('a', 1)", {})
    js = pre_mod.run_pre_js("set_var('a', 1)", {})

    assert set(py) == set(js), f"两种语言的返回键不一致：py={sorted(py)} js={sorted(js)}"
    assert json.loads(json.dumps(js, default=str))  # 可 JSON 序列化（要过 SSE/HTTP）
