"""接口级前置脚本（§3.9 接口资产自带 setup）执行语义单元测试。

锁定的语义：
1. 接口模板带 pre_script 时，在引用它的**每一步**请求前执行（不是整例一次）。
2. 时序：用例级前置 → 接口级前置 → 本步请求；接口前置产出的变量可被本步 ${var} 消费。
3. 接口前置失败只让**该步** error，不波及同用例其它步骤（与用例级前置失败整例 error 有别）。
4. 接口前置失败时不发该步请求。
5. 不污染 self.apis 里跨步骤共享的模板 dict。
"""
from __future__ import annotations

from app.runner.api_runner import ApiCaseRunner, StepResult


def _patch_do_request(runner, recorder):
    """拦掉真实网络调用，记录每步实际拿到的 step_case（含渲染后的 url）。"""

    def fake_do_request(step_case):
        recorder.append(
            {
                "name": step_case.get("name"),
                # 复现 _do_request 内的 ${var} 渲染，验证前置变量确实生效
                "url": runner._render(step_case.get("url", "")),
                "params": (step_case.get("request", {}) or {}).get("params"),
            }
        )
        step = StepResult(name=step_case.get("name", ""), status="passed")
        step.response = {"status_code": 200, "headers": {}, "body": {}}
        return step

    runner._do_request = fake_do_request  # type: ignore[assignment]


def _stub_pre(runner, fn):
    """替换前置脚本沙箱执行，避免单测起子进程。fn(script) -> dict 并入 variables。"""

    def fake_exec(pre, language, sink):
        result = fn(pre)
        if isinstance(result, Exception):
            raise result
        runner.variables.update(result or {})

    runner._exec_pre_script = fake_exec  # type: ignore[assignment]


def test_api_precondition_runs_before_each_referencing_step():
    """两步都引用带前置的接口 → 前置跑两次（每步一次），而非整例一次。"""
    runs = []
    apis = {
        7: {"id": 7, "method": "GET", "path": "/a", "pre_script": "s", "pre_language": "python"},
    }
    runner = ApiCaseRunner(base_url="http://x", apis=apis)
    _stub_pre(runner, lambda pre: runs.append(pre) or {})
    calls: list = []
    _patch_do_request(runner, calls)

    runner.run({
        "id": 1,
        "name": "c",
        "api_steps": [{"api_ids": [7]}, {"api_ids": [7]}],
    })

    assert len(runs) == 2, "接口级前置应在每次被引用时都执行"
    assert len(calls) == 2


def test_api_precondition_variables_feed_the_step_request():
    """接口前置 set 的变量能被本步 url 的 ${var} 消费（时序：前置先于请求）。"""
    apis = {
        7: {"id": 7, "method": "GET", "path": "/u/${uid}", "pre_script": "s", "pre_language": "python"},
    }
    runner = ApiCaseRunner(base_url="http://x", apis=apis)
    _stub_pre(runner, lambda pre: {"uid": "u9"})
    calls: list = []
    _patch_do_request(runner, calls)

    runner.run({"id": 1, "name": "c", "api_steps": [{"api_ids": [7]}]})

    assert calls[0]["url"] == "/u/u9", "接口前置产出的变量应对本步请求生效"


def test_api_precondition_failure_only_fails_that_step():
    """第一步接口前置失败 → 该步 error 且不发请求；第二步照常执行。"""
    apis = {
        7: {"id": 7, "method": "GET", "path": "/bad", "pre_script": "boom", "pre_language": "python"},
        8: {"id": 8, "method": "GET", "path": "/ok"},
    }
    runner = ApiCaseRunner(base_url="http://x", apis=apis)
    _stub_pre(runner, lambda pre: RuntimeError("前置炸了") if pre == "boom" else {})
    calls: list = []
    _patch_do_request(runner, calls)

    result = runner.run({
        "id": 1,
        "name": "c",
        "api_steps": [{"api_ids": [7]}, {"api_ids": [8]}],
    })

    assert len(result.steps) == 2
    assert result.steps[0].status == "error"
    assert "前置炸了" in (result.steps[0].error or "")
    assert result.steps[1].status == "passed", "同用例其它步骤不受影响"
    # 失败那步不应发出请求
    assert [c["name"] for c in calls] == ["步骤 2"]
    assert result.status == "error"


def test_api_precondition_does_not_mutate_shared_template():
    """接口模板是跨步骤共享的 dict，前置执行不得就地写标记污染它。"""
    tmpl = {"id": 7, "method": "GET", "path": "/a", "pre_script": "s", "pre_language": "python"}
    runner = ApiCaseRunner(base_url="http://x", apis={7: tmpl})
    before = dict(tmpl)
    _stub_pre(runner, lambda pre: {})
    _patch_do_request(runner, [])

    runner.run({"id": 1, "name": "c", "api_steps": [{"api_ids": [7]}]})

    assert tmpl == before, "共享模板不应被前置执行改写"


def test_step_sends_api_asset_query_params(monkeypatch):
    """§3.9 接口资产维护的 Params 必须真正下发到 httpx（历史上此处被静默丢弃）。

    不打桩 _do_request，而是打桩 httpx.Client，断言 params 真的进了请求调用。
    """
    import app.runner.api_runner as mod

    seen: dict = {}

    class FakeResp:
        status_code = 200
        headers: dict = {}

        def json(self):
            return {}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            seen.update({"method": method, "url": url, **kw})
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)

    apis = {7: {"id": 7, "method": "GET", "path": "/s", "params": {"page": "1"}}}
    runner = ApiCaseRunner(base_url="http://x", apis=apis)
    runner.run({"id": 1, "name": "c", "api_steps": [{"api_ids": [7]}]})

    assert seen.get("params") == {"page": "1"}, "接口资产的 query 参数必须真正下发"
    assert seen["url"] == "http://x/s"
