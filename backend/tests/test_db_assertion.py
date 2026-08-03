"""数据库断言（db 类型）单元测试。

需求第 21 行要求用例支持数据库断言。本文件锁住 ApiCaseRunner._assert 的 db 分支：
取 SQL 首行首列标量值，按 op（eq/gt/lt）与 expected 比对；任何失败（未绑库 /
驱动未装 / SQL 抛错 / 类型不可比）一律判 failed 不向上抛，与既有断言口径一致。

用 monkeypatch 拦掉 sqlalchemy.create_engine，无需真实被测库或驱动安装即可覆盖逻辑。
"""
from __future__ import annotations

import pytest

from app.runner.api_runner import ApiCaseRunner


def _runner(db_urls: dict[int, str] | None = None) -> ApiCaseRunner:
    return ApiCaseRunner(base_url="http://x", db_urls=db_urls)


def _fake_engine(monkeypatch, scalar, *, raises=None):
    """注入一个假 engine：connect() 返回上下文，execute(sql).fetchone() 返回 scalar。"""
    class _Row:
        def __init__(self):
            self._scalar = scalar

        def __getitem__(self, _i):
            return self._scalar

    class _Result:
        def fetchone(self):
            if raises is not None:
                raise raises
            return _Row()

    class _Conn:
        def execute(self, _sql):
            return _Result()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class _Engine:
        def connect(self):
            return _Conn()

        def dispose(self):
            pass

    monkeypatch.setattr("sqlalchemy.create_engine", lambda *a, **k: _Engine())


def test_db_assert_eq_pass(monkeypatch):
    _fake_engine(monkeypatch, scalar=5)
    runner = _runner(db_urls={7: "sqlite://"})
    case = {"db_conn_id": 7, "assertions": [
        {"type": "db", "sql": "SELECT count(*) FROM t", "expected": 5, "op": "eq"}
    ]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "passed"
    assert res[0]["actual"] == 5


def test_db_assert_eq_fail(monkeypatch):
    _fake_engine(monkeypatch, scalar=3)
    runner = _runner(db_urls={7: "sqlite://"})
    case = {"db_conn_id": 7, "assertions": [
        {"type": "db", "sql": "SELECT 1", "expected": 5, "op": "eq"}
    ]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"


def test_db_assert_gt_and_lt(monkeypatch):
    _fake_engine(monkeypatch, scalar=10)
    runner = _runner(db_urls={1: "sqlite://"})

    for op, expected, want in [("gt", 5, "passed"), ("gt", 50, "failed"),
                                ("lt", 50, "passed"), ("lt", 5, "failed")]:
        case = {"db_conn_id": 1, "assertions": [
            {"type": "db", "sql": "SELECT x", "expected": expected, "op": op}
        ]}
        assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == want, op


def test_db_assert_op_defaults_to_eq(monkeypatch):
    _fake_engine(monkeypatch, scalar="admin")
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"db_conn_id": 1, "assertions": [
        {"type": "db", "sql": "SELECT name", "expected": "admin"}  # 无 op
    ]}
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "passed"


def test_db_assert_no_db_conn_id_is_failed():
    """用例未绑定库：判 failed 并回传 error，不抛。"""
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"assertions": [{"type": "db", "sql": "SELECT 1", "expected": 1, "op": "eq"}]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"
    assert "未绑定" in res[0]["error"]


def test_db_assert_db_conn_id_not_in_db_urls_is_failed():
    """绑了 id 但 build_plan 没把该连接拼进来：判 failed。"""
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"db_conn_id": 999, "assertions": [
        {"type": "db", "sql": "SELECT 1", "expected": 1, "op": "eq"}
    ]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"
    assert "未绑定" in res[0]["error"]


def test_db_assert_missing_sql_is_failed(monkeypatch):
    _fake_engine(monkeypatch, scalar=1)
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"db_conn_id": 1, "assertions": [{"type": "db", "expected": 1, "op": "eq"}]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"
    assert "SQL" in res[0]["error"]


def test_db_assert_sql_raises_is_failed_not_error(monkeypatch):
    """SQL 执行抛错（连接失败/语法错/驱动未装）判 failed，不炸掉整个用例。"""
    _fake_engine(monkeypatch, scalar=None, raises=RuntimeError("boom"))
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"db_conn_id": 1, "assertions": [
        {"type": "db", "sql": "SELECT broken", "expected": 1, "op": "eq"}
    ]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"
    assert "SQL 执行失败" in res[0]["error"]


def test_db_assert_unknown_op_is_failed(monkeypatch):
    _fake_engine(monkeypatch, scalar=1)
    runner = _runner(db_urls={1: "sqlite://"})
    case = {"db_conn_id": 1, "assertions": [
        {"type": "db", "sql": "SELECT 1", "expected": 1, "op": "weird"}
    ]}
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert res[0]["status"] == "failed"
    assert "未知比较运算" in res[0]["error"]


def test_db_assert_coexists_with_other_assertions(monkeypatch):
    """db 断言与其他类型同存：互不影响。"""
    _fake_engine(monkeypatch, scalar=200)
    runner = _runner(db_urls={1: "sqlite://"})
    case = {
        "db_conn_id": 1,
        "assertions": [
            {"type": "status_code", "expected": 200},
            {"type": "db", "sql": "SELECT status FROM t", "expected": 200, "op": "eq"},
        ],
    }
    res = runner._assert(case, {"status_code": 200, "body": {}})
    assert [r["status"] for r in res] == ["passed", "passed"]


def test_db_assert_grid_default_db_urls_empty_is_failed():
    """runner 未传 db_urls（默认 {}）：db 断言一律 failed。"""
    runner = _runner()
    case = {"db_conn_id": 1, "assertions": [
        {"type": "db", "sql": "SELECT 1", "expected": 1, "op": "eq"}
    ]}
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "failed"
