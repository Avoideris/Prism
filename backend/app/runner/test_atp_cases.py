"""pytest 测试模块：把平台用例参数化成真实的 pytest 测试项。

不是平台自身单测，而是执行引擎的一部分——由 pytest_driver.run_session() 经 pytest.main([此文件]) 调起，
收集期从 pytest_driver.current_session() 取当前会话。命名以 test_ 开头是 pytest 收集的硬性要求。

参数化必须走 pytest_generate_tests 钩子而非模块级 @parametrize：本模块首次收集后留在 sys.modules，
第二次执行不再 import，模块级读到的是陈旧数据；钩子每轮收集时调用才能取到当前会话。
参数化粒度是执行项（ExecItem）：一条绑定参数化数据集的用例每行数据都是独立测试项，行级开关编译成原生 mark
（未启用 → mark.skip，预期失败 → mark.xfail(strict=False)）。
"""
from __future__ import annotations

import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecItem, aborted_result, case_label, exec_item


def _marks(item: ExecItem) -> list:
    """把执行项的行级开关编译成 pytest mark（用原生 mark 才能让 allure/终端/-rs 按 pytest 语义呈现）。"""
    marks = []
    if item.skip_reason:
        marks.append(pytest.mark.skip(reason=item.skip_reason))
    if item.xfail_reason:
        # strict=False：预期失败的行万一通过了记 XPASS，不反过来判失败（数据行被修好不该报红）。
        marks.append(pytest.mark.xfail(reason=item.xfail_reason, strict=False))
    return marks


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """每轮收集时按当前会话生成测试项（避免模块缓存导致的陈旧参数）。"""
    if "item" not in metafunc.fixturenames:
        return
    session = pytest_driver.current_session()
    items = session.items if session else []
    metafunc.parametrize(
        "item",
        [pytest.param(it, marks=_marks(it)) for it in items],
        ids=[it.pytest_id or case_label(it.case) for it in items],
    )


def test_atp_case(item: ExecItem) -> None:
    """执行一个平台执行项，用 pytest 原生语义表达结果。

    passed → 正常返回；skipped → pytest.skip()；其他 → pytest.fail() 附首个失败断言/错误。
    未启用的行走 mark.skip 进不到这里（由 _MarkBookkeepingPlugin 补记）；预期失败的行会进来照常执行。
    """
    session = pytest_driver.current_session()
    assert session is not None, "执行会话缺失"

    # 套件失败策略：前序失败已置 aborted，剩余用例记为 skipped 并中止
    if session.aborted:
        res = aborted_result(item.case)
        session.record(res)
        item.last_result = res
        pytest.skip(res["error"])

    res = exec_item(session, item)
    session.record(res)
    # 回填给 HTML 报告附件用（_make_xhtml_extras_plugin 回查）。必须在下面 skip/fail 之前赋值（它们都抛异常）。
    item.last_result = res
    status = res.get("status")

    # 预期失败的行确实失败了：平台侧已记 skipped，但仍要把失败抛给 pytest 才会被 mark.xfail 收成 XFAIL。
    if res.get("param_xfail"):
        pytest.fail(str(res.get("error") or item.xfail_reason), pytrace=False)

    if status == "passed":
        return

    if status == "skipped":
        reason = res.get("error") or _first_step_error(res) or "用例被跳过"
        pytest.skip(reason)

    # failed/error：置中止标志（若 stop），再让 pytest 记失败。预期失败的行走不到这里，不会中止整个套件。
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
