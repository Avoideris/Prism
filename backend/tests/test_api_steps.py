"""多步接口编排（api_steps）执行器单元测试。

锁定 §3.11「步骤支持选择接口数据，支持多选」+「断言挂在每个步骤上」+ 变量在步骤间透传
的执行语义。用 monkeypatch 拦掉 _do_request 的真实网络调用，构造可断言的 step 响应。
"""
from __future__ import annotations

from app.runner.api_runner import ApiCaseRunner, StepResult


def _mk_response(status_code: int, body):
    """构造 _do_request 内部使用的 response dict 结构。"""
    return {"status_code": status_code, "headers": {}, "body": body}


def _patch_do_request(runner, responses_by_step):
    """按调用顺序返回预设 StepResult，并把该 step_case 的断言跑掉以验证每步独立断言。

    responses_by_step: list of {status, sc, body} —— 每步的 mock 响应。
    """
    calls = {"i": 0, "step_cases": []}

    def fake_do_request(step_case):
        i = calls["i"]
        calls["i"] += 1
        calls["step_cases"].append(step_case)
        spec = responses_by_step[min(i, len(responses_by_step) - 1)]
        step = StepResult(name=step_case.get("name", ""), status=spec["status"])
        step.request = {
            "method": step_case.get("method", "GET"),
            "url": runner.base_url + (step_case.get("url") or ""),
            "headers": (step_case.get("request", {}) or {}).get("headers", {}),
            "body": (step_case.get("request", {}) or {}).get("body"),
        }
        step.response = _mk_response(spec["sc"], spec["body"])
        step.assertions = runner._assert(step_case, step.response, 0)
        if any(a["status"] == "failed" for a in step.assertions):
            step.status = "failed"
        return step

    runner._do_request = fake_do_request  # type: ignore[assignment]
    return calls


def test_multistep_runs_each_step_with_own_assertions():
    """两个 api_steps 被展开成两个 step，每步各自断言、状态独立聚合。"""
    runner = ApiCaseRunner(base_url="http://x", apis={})
    _patch_do_request(runner, [
        {"status": "passed", "sc": 200, "body": {"ok": True}},
        {"status": "failed", "sc": 500, "body": {"err": "boom"}},
    ])
    case = {
        "id": 1, "name": "ms", "case_type": "api",
        "api_steps": [
            {"title": "s1", "api_ids": [], "request": {"method": "GET", "url": "/a"},
             "assertions": [{"type": "status_code", "expected": 200}]},
            {"title": "s2", "api_ids": [], "request": {"method": "GET", "url": "/b"},
             "assertions": [{"type": "status_code", "expected": 200}]},
        ],
    }
    res = runner.run(case)
    assert len(res.steps) == 2
    assert res.steps[0].name == "s1" and res.steps[0].status == "passed"
    # 第2步实际 500，断言期望 200 → failed
    assert res.steps[1].status == "failed"
    assert res.steps[1].assertions[0]["actual"] == 500
    # 任一步失败 → 用例 failed
    assert res.status == "failed"


def test_multistep_variable_passes_between_steps():
    """第1步按**接口资产**上的提取器提到变量并注入 self.variables，第2步 url 的 ${uid} 被替换。

    提取器挂在接口上而不是步骤上（§5.35 单源，2026-08-21 用户定夺）：步骤里写
    extractors 不再有任何作用，见 test_extractors.py::test_step_level_extractors_are_ignored。
    """
    runner = ApiCaseRunner(base_url="http://x", apis={
        41: {"id": 41, "name": "login", "method": "GET", "path": "/login",
             "headers": {}, "params": {}, "body": None,
             "extractors": [{"name": "uid", "expr": "$.data.uid"}]},
    })
    _patch_do_request(runner, [
        {"status": "passed", "sc": 200, "body": {"data": {"uid": "u7"}}},
        {"status": "passed", "sc": 200, "body": {"ok": True}},
    ])
    case = {
        "id": 2, "name": "ms-var", "case_type": "api",
        "api_steps": [
            {"title": "login", "api_id": 41,
             "assertions": [{"type": "status_code", "expected": 200}]},
            # 第2步用 ${uid} 引用上一步提取的变量
            {"title": "getUser", "api_ids": [], "request": {"method": "GET", "url": "/users/${uid}"},
             "assertions": [{"type": "status_code", "expected": 200}]},
        ],
    }
    res = runner.run(case)
    # 第1步提取已并入 variables
    assert runner.variables.get("uid") == "u7"
    # 明细也在步骤上（报告要按行显示"提取到没有"）
    assert res.steps[0].extractions == [
        {"name": "uid", "source": "body", "expr": "$.data.uid", "ok": True, "value": "u7"}
    ]


def test_multistep_without_api_steps_falls_back_to_single_request():
    """无 api_steps 时回退为既有单请求路径（method/url/request/assertions 在用例级）。

    这条路**没有提取**：它不引用任何接口资产，而提取器只在接口上维护（§5.35）。
    """
    runner = ApiCaseRunner(base_url="http://x")
    _patch_do_request(runner, [{"status": "passed", "sc": 200, "body": {}}])
    case = {
        "id": 3, "name": "single", "case_type": "api", "method": "GET", "url": "/p",
        "assertions": [{"type": "status_code", "expected": 200}],
        "request": {}, "api_steps": [],
    }
    res = runner.run(case)
    assert len(res.steps) == 1
    assert res.status == "passed"
    assert res.extracted == {}


def test_multistep_uses_api_template_when_no_step_request_override():
    """api_ids 引用的接口定义作为请求模板（method/path），step.request 未覆盖时取模板值。"""
    runner = ApiCaseRunner(base_url="http://x", apis={
        11: {"id": 11, "name": "登录", "method": "POST", "path": "/auth/login",
             "headers": {"X-A": "1"}, "params": {}, "body": None},
    })
    calls = _patch_do_request(runner, [{"status": "passed", "sc": 200, "body": {}}])
    case = {
        "id": 4, "name": "tmpl", "case_type": "api",
        "api_steps": [
            {"title": "callLogin", "api_ids": [11],
             "assertions": [{"type": "status_code", "expected": 200}]},
        ],
    }
    runner.run(case)
    sc = calls["step_cases"][0]
    # 模板的 method/path 与 headers 被采用
    assert sc["method"] == "POST"
    assert sc["url"] == "/auth/login"
    assert sc["request"]["headers"].get("X-A") == "1"


def test_new_single_api_id_step_uses_api_template_and_name():
    """新编排结构每个步骤只引用 api_id，接口名称作为默认步骤名称。"""
    runner = ApiCaseRunner(base_url="http://x", apis={
        21: {"id": 21, "name": "查询用户", "method": "GET", "path": "/users/me",
            "headers": {}, "params": {}, "body": None},
    })
    calls = _patch_do_request(runner, [{"status": "passed", "sc": 200, "body": {}}])
    runner.run({
        "id": 5,
        "name": "新结构",
        "case_type": "api",
        "api_steps": [{"api_id": 21, "assertions": []}],
    })
    assert calls["step_cases"][0]["name"] == "查询用户"
    assert calls["step_cases"][0]["method"] == "GET"
    assert calls["step_cases"][0]["url"] == "/users/me"


def test_api_asset_default_assertions_are_inherited_and_step_assertions_are_appended():
    """接口管理默认断言先执行，API 用例步骤断言随后追加。"""
    runner = ApiCaseRunner(base_url="http://x", apis={
        31: {
            "id": 31,
            "name": "健康检查",
            "method": "GET",
            "path": "/health",
            "headers": {},
            "params": {},
            "body": None,
            "assertions": [{"type": "status_code", "expected": 200}],
        },
    })
    calls = _patch_do_request(runner, [{"status": "passed", "sc": 200, "body": {"ok": True}}])
    result = runner.run({
        "id": 6,
        "name": "继承默认断言",
        "case_type": "api",
        "api_steps": [{
            "api_id": 31,
            "assertions": [{"type": "contains", "expected": "ok"}],
        }],
    })
    assert result.status == "passed"
    assert [a["type"] for a in calls["step_cases"][0]["assertions"]] == [
        "status_code",
        "contains",
    ]
