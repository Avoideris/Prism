"""脚本模板调试端点（`POST /design/scripts/debug`）的语义。

调试的价值全押在一句话上：**跑的是执行期同一个沙箱**。所以这里钉的不只是"能返回结果"，
还有几条更容易在后续改动里悄悄失效的：

1. 调试与执行共用 ``runner/precondition`` 那两个函数（不是另起一套解释器）。
2. 受限内置在调试路径上同样生效——调试端点不能成为沙箱逃逸口。
3. 报错分支也要带上"炸之前已经赋了哪些变量"。
4. 只回变量**名**不回值：项目变量里有令牌密码，回显一份就是读密钥的入口。
5. 未知语言是「跳过」，既不能说成成功也不能说成失败。执行期三条路（用例级 / 接口级 /
   压测）自 §1.5 起都改成显式留痕，调试端点与它们共用同一份话术；JS 在没装 quickjs
   的机器上同理。
6. 装了 quickjs 之后 JS 是**真的在跑**——判定从"跳过"变成成功/失败，
   而 console / set_keys / 超时这三件事各有一条断言守着（见 4b 组）。

端点直接当函数调：``project_id=None`` 那条路压根不碰 db，与 test_missing_base_url 里
调 ``debug_api`` 同一手法，不用为几句语义起一整套 ASGI 夹具。
"""
from __future__ import annotations

import inspect
import json
import time

import pytest

import app.runner.precondition as pre_mod
from app.api.v1.testdesign import ScriptDebugReq, debug_script


async def _debug(**kw):
    """跑一次调试端点。默认不带 project_id（不查库）。"""
    payload = ScriptDebugReq(**kw)
    return await debug_script(payload, _=None, db=None)  # type: ignore[arg-type]


def _fake_vars(mapping: dict[str, str]):
    """替掉 load_project_variables：让 base 变量表可控，同时仍然不碰真库。"""

    async def fake(_db, _pid):
        return dict(mapping), {}, []

    return fake


# ==================== 1. 真的跑了，而且 print / set_var 都收得上来 ====================
async def test_debug_runs_the_script_and_returns_print_and_set_vars():
    res = await _debug(content="print('准备订单')\nset_var('订单号', 'A1')")

    assert res["ok"] is True, res
    assert res["skipped"] is False
    assert res["output"] == "准备订单\n", f"print 没收上来：{res['output']!r}"
    assert res["set_vars"] == [{"name": "订单号", "value": "A1", "kind": "new"}], res["set_vars"]
    # 耗时是真测的，不是写死的 0（起子进程怎么也不止 0ms 以下）
    assert res["elapsed_ms"] >= 0


async def test_debug_reports_chinese_error_and_the_vars_set_before_it_blew_up():
    """脚本先赋两个值、第三句才炸：诊断面板得能显示"炸之前已经赋了这些"。"""
    res = await _debug(
        content="set_var('a', '1')\nset_var('b', '2')\nraise RuntimeError('库里没这条数据')"
    )

    assert res["ok"] is False, res
    assert res["error"] == "RuntimeError: 库里没这条数据", res["error"]
    names = [row["name"] for row in res["set_vars"]]
    assert names == ["a", "b"], f"报错分支把已赋的变量丢了：{res['set_vars']}"


# ==================== 2. 调试不是沙箱逃逸口 ====================
async def test_debug_path_keeps_the_restricted_builtins():
    """``open`` / ``__import__`` 在执行期被屏蔽，调试端点上必须同样被屏蔽。

    调试是"随便写点 Python 交给服务器跑"，这条一旦松掉，脚本库编辑权就等于任意文件读写。
    """
    for evil in ("open('x','w')", "__import__('os').system('echo hi')", "eval('1+1')"):
        res = await _debug(content=evil)
        assert res["ok"] is False, f"{evil} 竟然跑通了：{res}"
        assert "NameError" in (res["error"] or ""), f"{evil} 的拦截方式变了：{res['error']}"


def test_debug_endpoint_uses_the_same_sandbox_as_the_executor():
    """两边都得是 ``runner/precondition`` 那两个函数。

    调试自己 exec 一份的后果本仓在替换口径、拒发闸门上都栽过：调试说通了、执行是另一套。
    """
    from app.runner.api_runner import ApiCaseRunner

    debug_src = inspect.getsource(debug_script)
    exec_src = inspect.getsource(ApiCaseRunner._exec_pre_script)
    for fn in ("run_pre_python", "run_pre_js"):
        assert fn in debug_src, f"调试端点没走 {fn}"
        assert fn in exec_src, f"执行期没走 {fn}（这条断言的另一头变了）"
    assert "exec(" not in debug_src, "调试端点里出现了自己 exec 的迹象"


# ==================== 3. 变量：回名字，不回值 ====================
async def test_available_lists_names_only_and_never_echoes_values(monkeypatch):
    """项目变量里有令牌。调试面板要能告诉作者"这个名字取得到"，但不许把值回显出来。"""
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"token": "sk-绝密-123"}))

    res = await _debug(content="print('不看变量')", project_id=1)

    assert res["ok"] is True, res
    assert res["available"] == ["token"], res["available"]
    blob = json.dumps(res, ensure_ascii=False)
    assert "sk-绝密-123" not in blob, f"令牌值被回显了：{blob}"


async def test_script_can_read_project_variables_like_the_executor_does(monkeypatch):
    """``variables['token']`` 在调试里取不到，就等于这个脚本没法调试。"""
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"token": "T-9"}))

    res = await _debug(content="set_var('auth', 'Bearer ' + variables['token'])", project_id=1)

    assert res["ok"] is True, res
    assert res["set_vars"] == [{"name": "auth", "value": "Bearer T-9", "kind": "new"}], res["set_vars"]


async def test_assigning_the_same_value_is_reported_as_same_not_as_nothing(monkeypatch):
    """赋了个与项目变量同值的值：纯做差看不出来，面板会显示成"什么都没发生"。

    作者看着自己写的 set_var 只会怀疑沙箱坏了，所以这种情况单独标 kind=same。
    """
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"env": "dev"}))

    same = await _debug(content="set_var('env', 'dev')", project_id=1)
    changed = await _debug(content="set_var('env', 'prod')", project_id=1)

    assert same["set_vars"] == [{"name": "env", "value": "dev", "kind": "same"}], same["set_vars"]
    assert changed["set_vars"] == [{"name": "env", "value": "prod", "kind": "changed"}], changed["set_vars"]


async def test_untouched_project_variables_do_not_show_up_as_set_vars(monkeypatch):
    """喂进去的变量原样回来，不能被当成"脚本赋的"——否则面板上全是噪声。"""
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"a": "1", "b": "2"}))

    res = await _debug(content="print('什么都不改')", project_id=1)

    assert res["set_vars"] == [], res["set_vars"]


# ==================== 4. 跳过 ≠ 成功，也 ≠ 失败 ====================
async def test_unknown_language_is_reported_as_skipped_with_a_reason():
    """未知语言在调试端点必须是「跳过 + 说清原因」。

    执行期曾经是 `return  # 未知语言，跳过`（**静默**），调试端点不能跟着沉默——
    界面上会显示"成功"，而脚本一行都没跑。§1.5 之后执行期也留痕了，两边共用
    `precondition.unknown_language_note` 这一份话术。
    """
    res = await _debug(language="ruby", content="puts 1")

    assert res["skipped"] is True, res
    assert res["ok"] is False, res
    assert "ruby" in (res["error"] or ""), res["error"]
    assert "跳过" in (res["error"] or ""), res["error"]


async def test_js_without_quickjs_is_skipped_and_says_why(monkeypatch):
    """JS 脚本在没装 quickjs 的机器上是跳过（沙箱原话），不是脚本写错了。

    quickjs 是二进制 wheel，换平台可能装不上——所以这条降级路径必须一直有人守着。
    """
    import app.runner.precondition as pre

    monkeypatch.setattr(pre, "_quickjs_available", lambda: False)

    res = await _debug(language="javascript", content="set_var('a', 1)")

    assert res["skipped"] is True, res
    assert res["ok"] is False, res
    assert "quickjs" in (res["error"] or ""), res["error"]


# ==================== 4b. JS 真的在跑（装了 quickjs 之后） ====================
# 这一组与上面的 Python 组一一对应。装 quickjs 之前 JS 永远走"跳过"，
# 于是 JS 那半条路上一句断言都没有——判定从"跳过"变成"成功/失败"是这一轮的正事。
requires_quickjs = pytest.mark.skipif(
    not pre_mod._quickjs_available(), reason="本机没装 quickjs（JS 前置按设计降级为跳过）"
)


@requires_quickjs
async def test_js_really_runs_and_reports_console_output_and_set_vars(monkeypatch):
    """JS 判定不再是"跳过"，而且 console.log 与 set_var 都收得上来。

    console 这件事必须单独钉：裸的 QuickJS 上下文里**没有** console（也没有 print、
    require），不给就位的话装上 quickjs 只会把"整段跳过"换成
    ``ReferenceError: 'console' is not defined``——写脚本的人只会以为自己写错了。
    """
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"token": "T-9"}))

    res = await _debug(
        language="javascript",
        content="console.log('准备订单', 3);\nset_var('auth', 'Bearer ' + VARIABLES['token']);",
        project_id=1,
    )

    assert res["skipped"] is False, res
    assert res["ok"] is True, res
    assert res["output"] == "准备订单 3", f"console.log 没收上来：{res['output']!r}"
    assert res["set_vars"] == [{"name": "auth", "value": "Bearer T-9", "kind": "new"}], res["set_vars"]


@requires_quickjs
async def test_js_error_keeps_the_vars_set_before_it_blew_up():
    """与 Python 侧同款：先赋值、后炸，已赋的那些要还在。"""
    res = await _debug(
        language="javascript",
        content="console.log('before');\nset_var('a', 1);\nundefinedFn();",
    )

    assert res["ok"] is False and res["skipped"] is False, res
    assert "undefinedFn" in (res["error"] or ""), res["error"]
    assert [row["name"] for row in res["set_vars"]] == ["a"], res["set_vars"]
    assert res["output"] == "before", res["output"]


@requires_quickjs
async def test_js_assigning_the_same_value_is_reported_as_same(monkeypatch):
    """set_keys 这条线在 JS 侧也得通：JS 的 set_var 原来根本不记键，
    赋了个同值就会显示成"什么都没发生"（Python 侧为此专门加过 _set_keys）。"""
    import app.api.v1.testdesign.cases as mod

    monkeypatch.setattr(mod, "load_project_variables", _fake_vars({"env": "dev"}))

    res = await _debug(language="javascript", content="set_var('env', 'dev');", project_id=1)

    assert res["set_vars"] == [{"name": "env", "value": "dev", "kind": "same"}], res["set_vars"]


@requires_quickjs
def test_js_time_limit_is_seconds_not_milliseconds():
    """``while(true){}`` 必须在秒级被掐断。

    QuickJS 绑定的 ``set_time_limit`` 单位是**秒**（"Sets the CPU time limit in seconds"），
    原代码传的是 ``int(timeout * 1000)`` —— 30 秒的承诺实际批出了 30000 秒 ≈ 8.3 小时，
    一个死循环就能把这个 worker 钉到天亮。这条直接调沙箱：端点用的是 30 秒默认值，
    走端点就得真等 30 秒。
    """
    started = time.monotonic()
    res = pre_mod.run_pre_js("set_var('a', 1); console.log('in'); while (true) {}", {}, timeout=2)
    elapsed = time.monotonic() - started

    assert res["ok"] is False, res
    assert "超时" in (res["error"] or ""), res["error"]
    assert "interrupted" not in (res["error"] or ""), f"没翻成人话：{res['error']}"
    # 上限给到 15 秒：2 秒的限额只要没被乘成毫秒，怎么抖都到不了这里。
    assert elapsed < 15, f"死循环跑了 {elapsed:.1f}s，限额没生效"
    # 掐断之后还得能把"炸之前"读回来（读之前要先撤限额，否则这几句 eval 会立刻再被中断）
    assert res["set_keys"] == ["a"], res["set_keys"]
    assert res["output"] == "in", res["output"]


async def test_empty_content_comes_back_as_a_result_not_an_exception():
    """空内容按结果回（面板照样渲染一次），不抛 500——按钮 disabled 之外的兜底。"""
    res = await _debug(content="   ")

    assert res["ok"] is False and res["skipped"] is False, res
    assert "空" in (res["error"] or ""), res["error"]
    assert res["output"] == "" and res["set_vars"] == []


# ==================== 5. 不落库 ====================
def test_debug_endpoint_never_writes_anything():
    """调试端点里不许出现写库动作：调一次就往库里留一行的话，脚本库会被调试残渣填满。"""
    src = inspect.getsource(debug_script)
    for forbidden in ("db.add", "db.delete", "db.flush", "db.commit", "TestScript("):
        assert forbidden not in src, f"调试端点里出现了 {forbidden}"
