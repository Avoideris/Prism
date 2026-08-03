"""pytest 测试模块：把平台用例参数化成真实的 pytest 测试项。

本文件不是平台自身的单元测试，而是**执行引擎的一部分**——由
`app/runner/pytest_driver.run_session()` 通过 `pytest.main([此文件])` 调起，
收集期从 `pytest_driver.current_session()` 取当前执行会话。

命名以 test_ 开头是 pytest 收集的硬性要求；平台自身的单测放在 tests/ 目录，
两者互不影响（无会话时不产出任何测试项，直接 pytest 整个 backend 不会误报）。

参数化必须走 `pytest_generate_tests` 钩子而非模块级 `@parametrize`：
本模块首次收集后会留在 `sys.modules`，第二次执行不再重新 import，模块级读到的
用例列表会是上一次的陈旧数据。钩子在每轮收集时调用，才能取到当前会话。
"""
from __future__ import annotations

import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import aborted_result, exec_case_with_refs


def _case_label(case: dict) -> str:
    """测试项 ID：用例名 + ID，便于 allure/终端里辨识。"""
    name = str(case.get("name") or "未命名").replace("\n", " ")[:60]
    return f"{name}#{case.get('id')}"


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """每轮收集时按当前会话生成测试项（避免模块缓存导致的陈旧参数）。"""
    if "case" not in metafunc.fixturenames:
        return
    session = pytest_driver.current_session()
    cases = session.cases if session else []
    metafunc.parametrize("case", cases, ids=[_case_label(c) for c in cases])


def test_atp_case(case: dict) -> None:
    """执行一条平台用例，用 pytest 原生语义表达结果。

    - passed  → 正常返回
    - skipped → pytest.skip()（未装 Playwright/QuickJS、或套件已中止）
    - 其他    → pytest.fail()，附带首个失败断言/错误信息
    """
    session = pytest_driver.current_session()
    assert session is not None, "执行会话缺失"

    # 套件失败策略：前序失败已置 aborted，剩余用例记为 skipped 并中止
    if session.aborted:
        res = aborted_result(case)
        session.record(res)
        pytest.skip(res["error"])

    res = exec_case_with_refs(session, case)
    session.record(res)
    status = res.get("status")

    if status == "passed":
        return

    if status == "skipped":
        reason = res.get("error") or _first_step_error(res) or "用例被跳过"
        pytest.skip(reason)

    # failed / error：置中止标志（若策略为 stop），再让 pytest 记失败
    if session.on_failure == "stop":
        session.aborted = True
    pytest.fail(_failure_message(res), pytrace=False)


def _first_step_error(res: dict) -> str | None:
    for s in res.get("steps") or []:
        if s.get("error"):
            return str(s["error"])
    return None


def _failure_message(res: dict) -> str:
    """拼装可读的失败原因：优先用例级 error，其次失败断言，再退步骤 error。"""
    if res.get("error"):
        return str(res["error"])
    for s in res.get("steps") or []:
        for a in s.get("assertions") or []:
            if a.get("status") == "failed":
                return (
                    f"断言失败[{a.get('type')}]："
                    f"期望 {a.get('expected')!r}，实际 {a.get('actual')!r}"
                )
        if s.get("error"):
            return f"步骤「{s.get('name')}」失败：{s['error']}"
    return f"用例执行未通过（status={res.get('status')}）"
