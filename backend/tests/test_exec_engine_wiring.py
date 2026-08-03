"""执行链路接线测试：确认 pytest 真的是执行引擎，且 CI/手动共用同一实现。

背景：`exec_engine` / `pytest_driver` 曾经写好但无人 import（死代码），真正跑的
是 router 内联的旧逻辑。本文件锁住接线本身，防止再次退化：

1. router 必须经 exec_engine 执行（import 层面断言）。
2. run_session 必须真的用 pytest 引擎（engine == "pytest"）。
3. on_failure=stop 必须真生效（剩余用例记 skipped，不伪装通过）。
4. skipped 不计入 failed。

用 monkeypatch 拦掉单用例执行本体，因此不发任何网络请求。
"""
from __future__ import annotations

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecSession, run_session


def _case(cid: int, name: str = "用例") -> dict:
    return {"id": cid, "name": f"{name}{cid}", "case_type": "api"}


def _result(cid: int, status: str) -> dict:
    return {
        "case_id": cid,
        "name": f"用例{cid}",
        "status": status,
        "duration_ms": 1,
        "extracted": {},
        "case_type": "api",
        "steps": [],
    }


def test_routers_execute_via_exec_engine():
    """手动执行与 CI 触发都必须走 exec_engine，不得各写一套。"""
    import app.api.v1.ci as ci
    import app.api.v1.execution as execution

    for mod in (execution, ci):
        assert hasattr(mod, "build_plan"), f"{mod.__name__} 未接 exec_engine.build_plan"
        assert hasattr(mod, "run_execution"), f"{mod.__name__} 未接 exec_engine.run_execution"

    # 旧的内联执行逻辑必须已移除，否则又会出现两套实现
    assert not hasattr(execution, "_case_to_dict"), "execution.py 仍有内联用例转换逻辑"
    assert not hasattr(ci, "_case_to_dict"), "ci.py 仍有内联用例转换逻辑"
    assert not hasattr(ci, "ApiCaseRunner"), "ci.py 仍直接持有 runner，未走 engine"


def test_engine_is_really_pytest(monkeypatch):
    """run_session 必须真的由 pytest 驱动，而非降级直跑。"""
    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "passed")
    )

    session = ExecSession(cases=[_case(1), _case(2)], case_map={})
    info = run_session(session)

    assert info["engine"] == "pytest", f"引擎不是 pytest: {info}"
    assert session.passed == 2
    assert session.failed == 0
    assert len(session.results) == 2


def test_on_failure_stop_skips_remaining(monkeypatch):
    """套件 on_failure=stop：首个失败后剩余用例记 skipped，不伪装通过。"""
    monkeypatch.setattr(
        pytest_driver,
        "exec_case",
        lambda s, cd: _result(cd["id"], "failed" if cd["id"] == 1 else "passed"),
    )

    session = ExecSession(
        cases=[_case(1), _case(2), _case(3)], case_map={}, on_failure="stop"
    )
    run_session(session)

    assert session.aborted is True, "on_failure=stop 未触发中止"
    assert session.failed == 1
    assert session.skipped == 2, f"剩余用例未记 skipped: {session.results}"
    assert session.passed == 0, "中止后仍有用例被判通过"


def test_on_failure_continue_runs_all(monkeypatch):
    """默认 continue：失败不中止，后续用例照跑。"""
    monkeypatch.setattr(
        pytest_driver,
        "exec_case",
        lambda s, cd: _result(cd["id"], "failed" if cd["id"] == 1 else "passed"),
    )

    session = ExecSession(cases=[_case(1), _case(2), _case(3)], case_map={})
    run_session(session)

    assert session.aborted is False
    assert session.failed == 1
    assert session.passed == 2
    assert session.skipped == 0


def test_skipped_not_counted_as_failed(monkeypatch):
    """skipped（未装 Playwright 等诚实降级）不得计入 failed。"""
    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"], "skipped")
    )

    session = ExecSession(cases=[_case(1), _case(2)], case_map={})
    run_session(session)

    assert session.skipped == 2
    assert session.failed == 0
    assert session.passed == 0
