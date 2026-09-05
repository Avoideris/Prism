"""变量提取（§5.35）单元测试。

锁的是三件事：
1. 七种来源各自的取值语义与**错误分类**（"没匹配上"和"表达式写错了"是两回事）；
2. 提取器**单源**——只认接口资产 `apis.extractors`，步骤级/用例级一律不读；
3. 提取明细一路透到报告（含未命中那些）。

第 2 条是 2026-08-21 用户定夺的：「二个地方都有提取标量，系统很难判断去哪个」。
没有断言钉住的话，后来人顺手补一句 `step_spec.get("extractors")` 当兜底就又是两个源了。
"""
from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from app.runner.api_runner import ApiCaseRunner, StepResult


def _resp(**kw):
    base = {
        "status_code": 200,
        "headers": {"Content-Type": "application/json", "X-Token": "hv"},
        "cookies": {"sid": "S1"},
        "body": {"data": {"token": "abc123", "list": [{"id": 7}, {"id": 9}], "a.b": "dot"}},
    }
    base.update(kw)
    return base


def _one(source, expr, **kw):
    """跑一条提取器，返回那一行明细。"""
    rows = ApiCaseRunner._extract(
        {"extractors": [{"name": "v", "source": source, "expr": expr}]},
        _resp(**kw),
        kw.pop("duration_ms", 0) if "duration_ms" in kw else 123,
    )
    assert len(rows) == 1
    return rows[0]


# ---- 七种来源 ------------------------------------------------------------
def test_source_body_jsonpath():
    assert _one("body", "$.data.token") == {
        "name": "v", "source": "body", "expr": "$.data.token", "ok": True, "value": "abc123"
    }


def test_source_body_defaults_when_source_missing():
    """老数据（只有 name/expr）默认按响应体 JSONPath 取，语义不变。"""
    rows = ApiCaseRunner._extract({"extractors": [{"name": "t", "expr": "$.data.token"}]}, _resp())
    assert rows[0]["ok"] and rows[0]["source"] == "body" and rows[0]["value"] == "abc123"


def test_source_body_array_index():
    """`$.a[0].b` / 负下标：2026-08-21 之前恒返回 None，等于"写了没用"。"""
    assert _one("body", "$.data.list[0].id")["value"] == 7
    assert _one("body", "$.data.list[-1].id")["value"] == 9
    # 越界不是格式错，是取不到
    miss = _one("body", "$.data.list[5].id")
    assert not miss["ok"] and "取不到" in miss["error"]


def test_source_body_quoted_key_with_dot():
    """键名自带 `.` 时走引号形式；点号形式会被切成两段，取不到。"""
    assert _one("body", "$.data['a.b']")["value"] == "dot"


def test_source_body_malformed_expr_is_reported_as_format_error():
    """"格式不对"与"取不到"必须分开报——查的方向完全不同。"""
    bad = _one("body", "data.token")  # 少了 $
    assert not bad["ok"] and "格式不对" in bad["error"]
    miss = _one("body", "$.data.nope")
    assert not miss["ok"] and "取不到" in miss["error"] and "格式" not in miss["error"]


def test_source_raw_returns_whole_text():
    row = _one("raw", "")
    assert row["ok"] and json.loads(row["value"])["data"]["token"] == "abc123"
    # 非 JSON 响应体原样给
    assert _one("raw", "", body="plain text")["value"] == "plain text"


def test_source_regex_prefers_first_group():
    assert _one("regex", r'"token": "(\w+)"')["value"] == "abc123"
    # 无捕获组时取整段命中
    assert _one("regex", r'abc\d+')["value"] == "abc123"
    miss = _one("regex", r"zzz(\d)")
    assert not miss["ok"] and "未匹配" in miss["error"]
    bad = _one("regex", "([unclosed")
    assert not bad["ok"] and "不合法" in bad["error"]


def test_source_header_is_case_insensitive():
    """HTTP 头名大小写不敏感（RFC 9110）：用户按自己习惯写都得取到。"""
    assert _one("header", "x-token")["value"] == "hv"
    assert _one("header", "X-TOKEN")["value"] == "hv"
    miss = _one("header", "X-Nope")
    assert not miss["ok"] and "响应头里没有" in miss["error"]


def test_source_cookie_is_case_sensitive_and_not_collapsed():
    """Cookie 名大小写敏感，且必须从 response["cookies"] 取。

    `dict(resp.headers)` 会把多条 Set-Cookie 压成一条，而"提 cookie 里的 token"
    正是最常见的一种提取——所以 _do_request 单独存了 cookies。
    """
    assert _one("cookie", "sid")["value"] == "S1"
    assert not _one("cookie", "SID")["ok"]
    miss = _one("cookie", "other")
    assert "Cookie 里没有" in miss["error"]


def test_source_status_and_elapsed():
    assert _one("status", "")["value"] == 200
    assert _one("elapsed", "")["value"] == 123


def test_unknown_source_is_named_in_the_error():
    row = _one("respons_body", "")  # 拼错
    assert not row["ok"] and "respons_body" in row["error"]


def test_missing_name_is_rejected_before_evaluating():
    rows = ApiCaseRunner._extract({"extractors": [{"name": "  ", "expr": "$.data.token"}]}, _resp())
    assert not rows[0]["ok"] and "变量名" in rows[0]["error"]


def test_no_response_is_recorded_not_skipped():
    """请求没发出去时也要留一行，否则报告上看不出"提取压根没机会跑"。"""
    rows = ApiCaseRunner._extract({"extractors": [{"name": "t", "expr": "$.a"}]}, {})
    assert len(rows) == 1 and not rows[0]["ok"] and "没有响应" in rows[0]["error"]


def test_source_labels_cover_every_source():
    """报告里的来源中文名必须覆盖 EXTRACT_SOURCES 全部条目。

    两处刻意不 import 对方（报告渲染不该把执行器连 httpx 一起拖进来），靠这条钉住不漂：
    加了来源却忘了配文案的话，报告上会显示一个英文 key。
    """
    from app.services.report_detail import _SOURCE_LABELS

    assert set(_SOURCE_LABELS) == set(ApiCaseRunner.EXTRACT_SOURCES)


def test_frontend_source_dropdown_covers_every_source():
    """界面上的来源下拉必须与 EXTRACT_SOURCES 同集合。

    后端加了来源而前端漏配，症状是"文档写了、界面上选不到"——没有断言的话
    只能靠人逐个下拉去数。反过来前端多写一个，配了会被后端判「未知来源」。
    """
    ts = Path(__file__).resolve().parents[2] / "frontend/src/components/case-editor/types.ts"
    if not ts.exists():  # 纯后端部署里没有前端源码
        pytest.skip("frontend 源码不在这台机器上")
    block = ts.read_text(encoding="utf-8").split("export const EXTRACT_SOURCES")[1]
    block = block.split("\n];")[0]
    assert set(re.findall(r'value:\s*"(\w+)"', block)) == set(ApiCaseRunner.EXTRACT_SOURCES)


# ---- 方言：界面生成的 JSONPath 必须与本文件同口径（§5.37）------------------
def _frontend_jsonpath_cases() -> dict:
    p = (
        Path(__file__).resolve().parents[2]
        / "frontend/src/components/api-editor/jsonpath.cases.json"
    )
    if not p.exists():  # 纯后端部署里没有前端源码
        pytest.skip("frontend 源码不在这台机器上")
    return json.loads(p.read_text(encoding="utf-8"))


def test_frontend_generated_jsonpath_is_understood_by_the_runner():
    """调试页右键生成的每条 JSONPath，执行器都得解析得出并取到同一个值。

    右键「提取为变量」不让人手打表达式，改由前端按本方言生成
    （``frontend/src/components/api-editor/jsonpath.ts``）。生成器与消费者跨语言，
    各写各的用例时前端把规则改错了自己仍然全绿——所以两边读**同一份**
    ``jsonpath.cases.json``：那边断"segments 生成出这条 expr"，这里断"这条 expr 后端
    认识、且从同一份 doc 上取到 value"。

    最容易漂的两条：看起来像下标的对象键（``$.data.0`` 不能写成 ``$.data[0]``，
    后者会被当数组下标恒取不到），以及裸键取到后**做了 strip**（首尾带空白的键必须加引号）。
    """
    fixture = _frontend_jsonpath_cases()
    doc = fixture["doc"]
    for case in fixture["cases"]:
        expr, why = case["expr"], case.get("why", "")
        assert ApiCaseRunner._parse_path(expr) is not None, f"后端不认这条写法: {expr}（{why}）"
        assert ApiCaseRunner._jsonpath(doc, expr) == case["value"], f"取值不对: {expr}（{why}）"


def test_frontend_generated_jsonpath_hits_through_the_extractor():
    """再走一遍 `_extract`：这些写法在提取器那条路上必须是"命中"。

    `_parse_path` 认得只保证不报「格式不对」；提取器还有一层"取到的是 None 就算未命中"，
    所以整条路径单独钉一遍。
    """
    fixture = _frontend_jsonpath_cases()
    resp = {"status_code": 200, "headers": {}, "cookies": {}, "body": fixture["doc"]}
    rows = ApiCaseRunner._extract(
        {
            "extractors": [
                {"name": f"v{i}", "source": "body", "expr": c["expr"]}
                for i, c in enumerate(fixture["cases"])
            ]
        },
        resp,
    )
    assert [(r["expr"], r.get("error")) for r in rows if not r["ok"]] == []


# ---- 单源：只认接口资产 --------------------------------------------------
def _patch(runner, bodies):
    """拦掉真实网络，按顺序回预设响应体。"""
    calls = {"i": 0, "step_cases": []}

    def fake(step_case):
        i = calls["i"]
        calls["i"] += 1
        calls["step_cases"].append(step_case)
        step = StepResult(name=step_case.get("name", ""), status="passed")
        step.response = {
            "status_code": 200, "headers": {}, "cookies": {},
            "body": bodies[min(i, len(bodies) - 1)],
        }
        return step

    runner._do_request = fake  # type: ignore[assignment]
    return calls


def test_api_asset_extractors_are_used():
    runner = ApiCaseRunner(base_url="http://x", apis={
        1: {"id": 1, "name": "login", "method": "POST", "path": "/login",
            "headers": {}, "params": {}, "body": None,
            "extractors": [{"name": "token", "expr": "$.data.token", "scope": "global"}]},
    })
    _patch(runner, [{"data": {"token": "T1"}}])
    res = runner.run({"id": 1, "name": "c", "case_type": "api", "api_steps": [{"api_id": 1}]})
    assert runner.variables["token"] == "T1"
    assert res.extracted == {"token": "T1"}


def test_step_level_extractors_are_ignored():
    """步骤上写 extractors **不生效**——单源，不留第二个源（哪怕当兜底）。

    用户原话：「二个地方都有提取标量，系统很难判断去哪个」。兜底式的"接口没配就读步骤的"
    仍然是两个源，只是把"判断去哪个"藏进了代码，界面上依旧看不见。
    """
    runner = ApiCaseRunner(base_url="http://x", apis={
        1: {"id": 1, "name": "login", "method": "GET", "path": "/login",
            "headers": {}, "params": {}, "body": None},  # 接口上没有提取器
    })
    _patch(runner, [{"data": {"token": "T1"}}])
    res = runner.run({
        "id": 1, "name": "c", "case_type": "api",
        "api_steps": [{"api_id": 1, "extractors": [{"name": "token", "expr": "$.data.token"}]}],
    })
    assert res.extracted == {}
    assert "token" not in runner.variables
    assert res.steps[0].extractions == []


def test_case_level_extractors_are_ignored():
    """用例级 extractors 同样不生效（单请求兜底那条路本来就不引用接口资产）。"""
    runner = ApiCaseRunner(base_url="http://x")
    _patch(runner, [{"data": {"token": "T1"}}])
    res = runner.run({
        "id": 1, "name": "c", "case_type": "api", "method": "GET", "url": "/p",
        "extractors": [{"name": "token", "expr": "$.data.token"}],
    })
    assert res.extracted == {} and "token" not in runner.variables


def test_run_steps_reads_extractors_only_from_template():
    """接线断言：`_run_steps` 里的 extractors 只能来自 tmpl。

    这一条是给未来的自己看的——`step_spec.get("extractors")` 一旦出现在这个函数里，
    单源就破了，而症状（配了却不生效 / 被另一处盖掉）在界面上完全看不出。
    """
    src = inspect.getsource(ApiCaseRunner._run_steps)
    assert 'tmpl.get("extractors")' in src
    # 谁 `.get("extractors")`：只许接口模板和已经组好的 step_case，出现别的接收者就是又开了个源
    receivers = set(re.findall(r"(\w+)\.get\(\"extractors\"\)", src))
    assert receivers <= {"tmpl", "step_case"}, f"_run_steps 里多了提取器来源: {receivers}"


def test_exec_engine_plan_carries_api_extractors_and_not_case_ones():
    """执行计划里：接口模板带 extractors，用例字典不带。"""
    from app.services import exec_engine

    src = inspect.getsource(exec_engine.build_plan)
    assert '"extractors": _jload(a.extractors, [])' in src, "接口模板没带提取器"
    assert "case.extractors" not in inspect.getsource(exec_engine.case_to_dict), (
        "用例字典又把提取器带出来了，单源被破"
    )


def test_model_has_no_case_level_extractor_column():
    """用例表上不该再有 extractors 列——留着就是个读不到的死字段。"""
    from app.models.testdesign import Api, TestCase

    assert "extractors" in Api.__table__.columns
    assert "extractors" not in TestCase.__table__.columns


# ---- scope 与明细透传 ----------------------------------------------------
def test_scope_temp_does_not_leak_to_other_cases():
    """temp 只进 temp_variables（每条用例开头清空），global 进 variables 跨用例。"""
    runner = ApiCaseRunner(base_url="http://x", apis={
        1: {"id": 1, "name": "a", "method": "GET", "path": "/a",
            "headers": {}, "params": {}, "body": None,
            "extractors": [
                {"name": "g", "expr": "$.g", "scope": "global"},
                {"name": "t", "expr": "$.t", "scope": "temp"},
            ]},
    })
    _patch(runner, [{"g": "G", "t": "T"}])
    runner.run({"id": 1, "name": "c1", "case_type": "api", "api_steps": [{"api_id": 1}]})
    assert runner.variables.get("g") == "G"
    assert runner.temp_variables.get("t") == "T"
    assert "t" not in runner.variables

    # 下一条用例：temp 被清掉，global 还在
    _patch(runner, [{"g": "G2", "t": "T2"}])
    runner.run({"id": 2, "name": "c2", "case_type": "api", "api_steps": []})
    assert runner.variables.get("g") == "G"
    assert runner.temp_variables == {}


def test_miss_is_recorded_but_not_written_to_variables():
    runner = ApiCaseRunner(base_url="http://x", apis={
        1: {"id": 1, "name": "a", "method": "GET", "path": "/a",
            "headers": {}, "params": {}, "body": None,
            "extractors": [
                {"name": "ok1", "expr": "$.a"},
                {"name": "miss1", "expr": "$.nope"},
            ]},
    })
    _patch(runner, [{"a": "A"}])
    res = runner.run({"id": 1, "name": "c", "case_type": "api", "api_steps": [{"api_id": 1}]})
    assert res.extracted == {"ok1": "A"}
    assert "miss1" not in runner.variables and "miss1" not in runner.temp_variables
    detail = {d["name"]: d for d in res.steps[0].extractions}
    assert detail["miss1"]["ok"] is False and "取不到" in detail["miss1"]["error"]


def test_extractions_reach_the_report_rows():
    """明细一路透到报告：驱动层带上 extractions，报告渲染出来（未命中标红且默认展开）。"""
    from app.runner import pytest_driver
    from app.services.report_detail import render_case_detail

    assert '"extractions": s.extractions' in inspect.getsource(pytest_driver._exec_case_inner)

    html = render_case_detail({
        "case_type": "api",
        "steps": [{
            "name": "登录", "status": "passed", "duration_ms": 5,
            "request": {"method": "POST", "url": "/login"},
            "response": {"status_code": 200},
            "extractions": [
                {"name": "order_no", "source": "body", "expr": "$.data.no", "ok": True, "value": "SN-1"},
                {"name": "uid", "source": "header", "expr": "X-Uid", "ok": False,
                 "error": "响应头里没有 X-Uid"},
            ],
        }],
    })
    assert "变量提取（1/2 命中）" in html
    assert "SN-1" in html and "响应头里没有 X-Uid" in html
    assert "响应头" in html  # 来源渲染成中文而不是 header


def test_extracted_token_is_masked_in_report():
    """提取到的令牌按变量名打码——请求头那边打了码、这里原样列出来等于没打。"""
    from app.services.report_detail import render_case_detail

    html = render_case_detail({
        "case_type": "api",
        "steps": [{
            "name": "登录", "status": "passed", "duration_ms": 1,
            "request": {}, "response": {},
            "extractions": [
                {"name": "token", "source": "body", "expr": "$.t", "ok": True, "value": "T" * 40},
            ],
        }],
    })
    assert "T" * 40 not in html
    assert "已打码" in html


def test_debug_endpoint_reuses_runner_extract():
    """接口调试页验提取器必须复用执行器那份实现。

    自己在端点里重写一遍的话，"调试说取到了"就再一次证明不了"执行也取得到"——
    §5.32 当初正是为这个把变量取数收成了单点。
    """
    from app.api.v1.testdesign import debug_api

    src = inspect.getsource(debug_api)
    assert "ApiCaseRunner._extract(" in src
    assert '"cookies": dict(resp.cookies)' in src, "调试侧漏了 cookies，cookie 来源会恒未命中"
