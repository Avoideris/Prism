"""§3.6 环境级 headers 运行期注入的执行语义锁定。

历史偏移：`Environment.headers` 能填能存（调试端点也会叠加），但**执行链路只读
`base_url`**——运行期零消费，用户在环境里配的 Authorization 一次都没发出去。

按 §5.13 的教训，这里不打桩 `_do_request`（那只能证明字典填对了），而是打桩
`httpx.Client`，断言请求头真的上了线。同时锁住三条语义：
1. 环境头出现在每个请求上（多步 & 单请求两条路径）；
2. 优先级最低——接口资产/步骤/用例的同名头覆盖它；
3. 头值支持 `${var}` 渲染（环境头最典型写法 `Authorization: Bearer ${token}`）。
"""
from __future__ import annotations

import pytest

from app.core.kv import parse_kv_map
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
