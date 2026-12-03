"""§3.7 参数化数据集（`scope="param"`）驱动执行的语义锁定。

历史偏移：param 变量在数据管理页能建能改，但执行链路 `build_plan` 只 `where scope=="global"`
——参数化数据集是 **write-only** 的，一次都没驱动过执行。

本文件锁三层：
1. 解析：数据集的四种值形态 → 数据行 / 常量兜底 / 超限截断；
2. 展开：引用了数据集的用例按行展开成多次执行，未引用的零影响，多数据集按行号对齐；
3. 消费：数据行以用例级变量注入，url / body / params / 断言期望值都能 ${var} 渲染，
   且**不污染**后续用例（参数行不进跨用例的 self.variables）。
"""
from __future__ import annotations

import pytest

from app.runner.api_runner import ApiCaseRunner
from app.services.exec_engine import (
    PARAM_MAX_ROWS,
    build_param_datasets,
    expand_param_cases,
)


class _Var:
    """Variable ORM 的最小替身（build_param_datasets 只读 name/value/scope）。"""

    def __init__(self, name: str, value: str | None, scope: str = "param"):
        self.name = name
        self.value = value
        self.scope = scope


# ==================== 1. 解析 ====================
def test_object_array_becomes_multi_variable_rows():
    """对象数组：每个对象一行，对象的键就是变量名（CSV 数据集心智模型）。"""
    sets, consts, notes = build_param_datasets(
        [_Var("login", '[{"username":"a","pwd":"1"},{"username":"b","pwd":"2"}]')]
    )
    assert sets["login"] == [
        {"username": "a", "pwd": "1"},
        {"username": "b", "pwd": "2"},
    ]
    assert consts == {} and notes == []


def test_scalar_array_rows_are_named_after_the_dataset():
    """标量数组：每个元素一行，变量名取该 param 的名字；数字统一转文本。"""
    sets, _, _ = build_param_datasets([_Var("uid", "[7, 8]")])
    assert sets["uid"] == [{"uid": "7"}, {"uid": "8"}]


def test_non_json_value_degrades_to_constant_variable():
    """普通字符串驱动不了迭代 → 退化为常量变量，至少让 ${名字} 能渲染。"""
    sets, consts, _ = build_param_datasets([_Var("token", "abc123")])
    assert sets == {}
    assert consts == {"token": "abc123"}


def test_oversized_dataset_is_truncated_with_a_note():
    """超过单集上限要截断，并且**留提示**（不静默砍数据）。"""
    rows = "[" + ",".join(str(i) for i in range(PARAM_MAX_ROWS + 5)) + "]"
    sets, _, notes = build_param_datasets([_Var("big", rows)])
    assert len(sets["big"]) == PARAM_MAX_ROWS
    assert notes and "上限" in notes[0]


# ==================== 2. 展开 ====================
def _case(cid: int, name: str, url: str = "/p", **extra) -> dict:
    return {"id": cid, "name": name, "case_type": "api", "method": "GET", "url": url, **extra}


def test_case_referencing_dataset_expands_per_row():
    """引用 ${username} 的用例按数据行展开，每份带自己的 param_values。"""
    sets = {"login": [{"username": "a"}, {"username": "b"}, {"username": "c"}]}
    out, notes = expand_param_cases([_case(1, "登录", "/login?u=${username}")], sets)
    assert len(out) == 3
    assert [c["param_values"]["username"] for c in out] == ["a", "b", "c"]
    assert out[0]["name"] == "登录 [参数 1/3]"
    assert out[0]["id"] == 1, "展开副本仍指向同一个用例 id"
    assert notes and "展开为 3 次执行" in notes[0]


def test_case_not_referencing_dataset_is_untouched():
    """没引用数据集的用例零影响——这是本改动敢上线的前提。"""
    sets = {"login": [{"username": "a"}, {"username": "b"}]}
    original = _case(2, "无关用例")
    out, notes = expand_param_cases([original], sets)
    assert out == [original]
    assert notes == []


def test_reference_detected_inside_api_steps_body():
    """引用判定扫的是整条用例（含 api_steps 里的 body），不只是 url。"""
    sets = {"login": [{"pwd": "1"}, {"pwd": "2"}]}
    case = _case(3, "步骤引用", api_steps=[{"api_id": 9, "request": {"body": {"p": "${pwd}"}}}])
    out, _ = expand_param_cases([case], sets)
    assert len(out) == 2


def test_multiple_datasets_align_by_row_not_cartesian():
    """多数据集按行号对齐（次数取最大行数、短的循环取用），不做笛卡尔积。"""
    sets = {
        "a": [{"x": "1"}, {"x": "2"}, {"x": "3"}],
        "b": [{"y": "9"}],
    }
    out, _ = expand_param_cases([_case(4, "多集", "/p?x=${x}&y=${y}")], sets)
    assert len(out) == 3, "迭代次数 = max(3,1)"
    assert [c["param_values"]["x"] for c in out] == ["1", "2", "3"]
    assert [c["param_values"]["y"] for c in out] == ["9", "9", "9"]


def test_two_multi_row_datasets_do_not_explode():
    """2 行 × 3 行：笛卡尔会得 6，按行对齐得 3。"""
    sets = {"a": [{"x": "1"}, {"x": "2"}], "b": [{"y": "7"}, {"y": "8"}, {"y": "9"}]}
    out, _ = expand_param_cases([_case(5, "对齐", "/p?x=${x}&y=${y}")], sets)
    assert len(out) == 3
    assert [c["param_values"]["x"] for c in out] == ["1", "2", "1"]


def test_no_datasets_returns_input_unchanged():
    cases = [_case(6, "c")]
    out, notes = expand_param_cases(cases, {})
    assert out is cases and notes == []


# ==================== 3. 消费 ====================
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
            return {"name": "alice"}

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


def test_param_row_renders_into_url_body_and_params(wire):
    """数据行注入后，url / body / query 三处的 ${var} 都被替换后发出。"""
    runner = ApiCaseRunner(base_url="http://x")
    runner.run(
        {
            "id": 1,
            "name": "登录 [参数 1/2]",
            "method": "POST",
            "url": "/login/${username}",
            "request": {
                "params": {"tenant": "${tenant}"},
                "body": {"username": "${username}", "pwd": "${pwd}"},
            },
            "param_values": {"username": "alice", "pwd": "s3cr3t", "tenant": "t1"},
        }
    )
    sent = wire[0]
    assert sent["url"] == "http://x/login/alice"
    assert sent["params"] == {"tenant": "t1"}
    assert sent["json"] == {"username": "alice", "pwd": "s3cr3t"}


def test_param_row_renders_assertion_expected(wire):
    """每行期望值不同：断言 expected 里的 ${var} 也要渲染。"""
    runner = ApiCaseRunner(base_url="http://x")
    res = runner.run(
        {
            "id": 1,
            "name": "c",
            "method": "GET",
            "url": "/me",
            "request": {},
            "assertions": [{"type": "jsonpath", "expr": "$.name", "expected": "${expect_name}"}],
            "param_values": {"expect_name": "alice"},
        }
    )
    assert res.status == "passed"
    assert res.steps[0].assertions[0]["expected"] == "alice"


def test_param_row_does_not_leak_into_later_cases(wire):
    """参数行是用例级的：跑完不留在跨用例的 self.variables 里污染后续用例。

    第二条用例因此拿不到 ``${username}`` —— 而未命中的占位符一律拒发（§5.33），
    所以"没泄漏"的证据是**第二个请求根本没发出去**，且报文点名 ``${username}``。
    （拒发前这里断的是"发出去的 url 里还是字面量"，同一件事的另一种证据。）
    """
    runner = ApiCaseRunner(base_url="http://x")
    runner.run(
        {
            "id": 1, "name": "带参", "method": "GET", "url": "/a/${username}",
            "request": {}, "param_values": {"username": "alice"},
        }
    )
    res2 = runner.run({"id": 2, "name": "无参", "method": "GET", "url": "/b/${username}", "request": {}})

    assert "username" not in runner.variables
    assert len(wire) == 1, "无参用例继承了上个用例的数据行（第二个请求居然发出去了）"
    assert res2.status == "error"
    assert "${username}" in (res2.steps[0].error or "")
