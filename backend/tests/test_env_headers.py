"""§3.6 环境级 headers 运行期注入的执行语义锁定。

历史偏移：`Environment.headers` 能填能存（调试端点也会叠加），但**执行链路只读
`base_url`**——运行期零消费，用户在环境里配的 Authorization 一次都没发出去。

按 §5.13 的教训，这里不打桩 `_do_request`（那只能证明字典填对了），而是打桩
`httpx.Client`，断言请求头真的上了线。同时锁住四条语义：
1. 环境头出现在每个请求上（多步 & 单请求两条路径）；
2. 优先级最低——接口资产/步骤/用例的同名头覆盖它；
3. 头值支持 `${var}` 渲染（环境头最典型写法 `Authorization: Bearer ${token}`）；
4. 接口资产上的头/查询参数（存的是 **KV 行数组**）真的按名字上线——见文件末尾那一组。
"""
from __future__ import annotations

import inspect

import pytest

from app.core.kv import as_kv_map, parse_kv_map
from app.runner.api_runner import ApiCaseRunner
from app.runner.pytest_driver import ExecSession


@pytest.fixture()
def wire(monkeypatch):
    """打桩 httpx.Client，回传真正发出的请求实参。"""
    import app.runner.api_runner as mod

    calls: list[dict] = []

    class FakeResp:
        status_code = 200
        headers: dict = {}
        # 空 cookie jar：runner 会读 resp.cookies（cookie 来源的提取器靠它），真 httpx 响应必有
        cookies: dict = {}

        def json(self):
            return {"ok": True}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            calls.append({"method": method, "url": url, **kw})
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    return calls


def test_env_headers_reach_every_step_request(wire):
    """多步编排：环境头出现在每一步的真实请求里。"""
    runner = ApiCaseRunner(
        base_url="http://x",
        apis={
            1: {"id": 1, "method": "GET", "path": "/a"},
            2: {"id": 2, "method": "GET", "path": "/b"},
        },
        env_headers={"X-Env": "uat", "Authorization": "Bearer envtoken"},
    )
    runner.run({"id": 1, "name": "c", "api_steps": [{"api_id": 1}, {"api_id": 2}]})

    assert len(wire) == 2
    for call in wire:
        assert call["headers"]["X-Env"] == "uat"
        assert call["headers"]["Authorization"] == "Bearer envtoken"


def test_env_headers_reach_single_request_fallback(wire):
    """无 api_steps 的单请求兜底路径同样注入。"""
    runner = ApiCaseRunner(base_url="http://x", env_headers={"X-Env": "uat"})
    runner.run({"id": 1, "name": "c", "method": "GET", "url": "/p", "request": {}})

    assert wire[0]["headers"]["X-Env"] == "uat"


def test_api_asset_header_overrides_env_header(wire):
    """优先级：环境头最低——接口资产/步骤同名头覆盖它，其余环境头仍保留。"""
    runner = ApiCaseRunner(
        base_url="http://x",
        apis={7: {"id": 7, "method": "GET", "path": "/s", "headers": {"X-Env": "asset"}}},
        env_headers={"X-Env": "uat", "X-Keep": "1"},
    )
    runner.run(
        {
            "id": 1,
            "name": "c",
            "api_steps": [{"api_id": 7, "request": {"headers": {"X-Step": "s"}}}],
        }
    )

    assert wire[0]["headers"]["X-Env"] == "asset", "接口资产同名头必须覆盖环境头"
    assert wire[0]["headers"]["X-Keep"] == "1", "未被覆盖的环境头仍要下发"
    assert wire[0]["headers"]["X-Step"] == "s"


def test_env_header_value_renders_variables(wire):
    """环境头里的 ${var} 用执行期变量渲染，否则 Bearer ${token} 这类配置等于白配。"""
    runner = ApiCaseRunner(
        base_url="http://x",
        variables={"token": "abc123"},
        env_headers={"Authorization": "Bearer ${token}"},
    )
    runner.run({"id": 1, "name": "c", "method": "GET", "url": "/p", "request": {}})

    assert wire[0]["headers"]["Authorization"] == "Bearer abc123"


def test_exec_session_passes_env_headers_to_runner():
    """接线锁：ExecSession 必须把 env_headers 透给自建的 runner（漏一层就全程静默失效）。"""
    session = ExecSession(cases=[], case_map={}, env_headers={"X-Env": "uat"})
    assert session.runner is not None
    assert session.runner.env_headers == {"X-Env": "uat"}


def test_parse_kv_map_accepts_both_storage_shapes():
    """环境 headers 存的是裸 Record；接口编辑器存的是 KV 行数组。两种都要吃下。"""
    assert parse_kv_map('{"X-A":"1"}') == {"X-A": "1"}
    assert parse_kv_map('[{"key":"X-A","value":"1","comment":"注释"}]') == {"X-A": "1"}
    # 脏配置不炸执行
    assert parse_kv_map("not json") == {}
    assert parse_kv_map(None) == {}


# ---- 接口资产的 KV 行数组 -------------------------------------------------
# 2026-08-21 §5.35 的真机自检撞出来的：接口上配的 `X-From: ${hstatus}` 压根没上线。
# 真因不在提取，在 `build_plan` 把 KV 行数组原样塞进接口模板，runner 侧 `dict()` 一转，
# 头名变成了字面量 "key"。两个方向各锁一条：解析口径（下面第一条）与真的上了线（第二条）。
def test_as_kv_map_kills_the_dict_coercion_trap():
    """`dict(KV 行数组)` 不报错、会静默出错，所以模板消费侧也必须过这一份解析。"""
    rows = [{"key": "X-From", "value": "ok"}]
    # 这就是修之前发出去的东西——头名叫 key
    assert dict(rows) == {"key": "value"}
    assert as_kv_map(rows) == {"X-From": "ok"}
    # 带注释的三键行连静默都做不到：dict() 当场 ValueError，整条用例 error 在一句
    # "dictionary update sequence element #0 has length 3" 上，指不回接口资产
    with pytest.raises(ValueError):
        dict([{"key": "X-From", "value": "ok", "comment": "来源"}])
    assert as_kv_map([{"key": "X-From", "value": "ok", "comment": "来源"}]) == {"X-From": "ok"}
    # 裸 Record 与脏形状
    assert as_kv_map({"X-A": 1}) == {"X-A": "1"}
    assert as_kv_map(None) == {} and as_kv_map("x") == {} and as_kv_map([None, 1]) == {}


def test_api_asset_kv_rows_reach_the_wire(wire):
    """接口资产上按表格填的头与查询参数，按**名字**上线，值照样渲染 ${var}。"""
    runner = ApiCaseRunner(
        base_url="http://x",
        variables={"hstatus": "ok"},
        apis={
            7: {
                "id": 7, "method": "GET", "path": "/s",
                # exec_engine 从库里读出来的形态：接口编辑器写的 KV 行数组
                "headers": [{"key": "X-From", "value": "${hstatus}", "comment": "上一步提的"}],
                "params": [{"key": "q", "value": "${hstatus}", "comment": ""}],
            }
        },
    )
    runner.run({"id": 1, "name": "c", "api_steps": [{"api_id": 7}]})

    assert wire[0]["headers"]["X-From"] == "ok"
    assert "key" not in wire[0]["headers"], "头名被 dict() 压成了字面量 key"
    assert wire[0]["params"] == {"q": "ok"}


def test_step_override_kv_rows_also_parsed(wire):
    """步骤级覆盖走同一份解析：同名头以步骤为准，其余接口头保留。"""
    runner = ApiCaseRunner(
        base_url="http://x",
        apis={7: {"id": 7, "method": "GET", "path": "/s",
                  "headers": [{"key": "X-A", "value": "asset"},
                              {"key": "X-Keep", "value": "1"}]}},
    )
    runner.run({
        "id": 1, "name": "c",
        "api_steps": [{"api_id": 7, "request": {"headers": [{"key": "X-A", "value": "step"}]}}],
    })

    assert wire[0]["headers"]["X-A"] == "step"
    assert wire[0]["headers"]["X-Keep"] == "1"


def test_build_plan_parses_api_asset_headers_and_params():
    """接线锁：接口模板里的 headers/params 只许走 parse_kv_map。

    改回 `_jload(a.headers, {})` 这条会红。症状（头名叫 key / 带注释就炸）在界面上
    完全看不出是"没解析"，只有这一条能拦住退化。
    """
    from app.services import exec_engine

    src = inspect.getsource(exec_engine.build_plan)
    assert '"headers": parse_kv_map(a.headers)' in src
    assert '"params": parse_kv_map(a.params)' in src
    assert "_jload(a.headers" not in src and "_jload(a.params" not in src

    # 与 runner 消费侧同一份实现：解析只能有这一处
    assert "as_kv_map" in inspect.getsource(ApiCaseRunner._run_steps)

