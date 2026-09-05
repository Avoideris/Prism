"""pytest 测试模块：把平台用例参数化成真实的 pytest 测试项。

本文件不是平台自身的单元测试，而是**执行引擎的一部分**——由
`app/runner/pytest_driver.run_session()` 通过 `pytest.main([此文件])` 调起，
收集期从 `pytest_driver.current_session()` 取当前执行会话。

命名以 test_ 开头是 pytest 收集的硬性要求；平台自身的单测放在 tests/ 目录，
两者互不影响（无会话时不产出任何测试项，直接 pytest 整个 backend 不会误报）。

参数化必须走 `pytest_generate_tests` 钩子而非模块级 `@parametrize`：
本模块首次收集后会留在 `sys.modules`，第二次执行不再重新 import，模块级读到的
用例列表会是上一次的陈旧数据。钩子在每轮收集时调用，才能取到当前会话。

参数化的粒度是**执行项**（ExecItem）而非用例：一条绑定了参数化数据集的用例，
它的每一行数据都是一个独立的 pytest 测试项，并把行级开关编译成原生 mark——
「未启用」→ `pytest.mark.skip`，「预期失败」→ `pytest.mark.xfail(strict=False)`。
"""
from __future__ import annotations

import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecItem, aborted_result, case_label, exec_item


def _marks(item: ExecItem) -> list:
    """把执行项的行级开关编译成 pytest mark。

    用 pytest 原生 mark（而不是在测试体里 if-else）才能让 allure 报告、终端摘要、
    `-rs` 的 skip 原因列表全部按 pytest 自己的语义呈现。
    """
    marks = []
    if item.skip_reason:
        marks.append(pytest.mark.skip(reason=item.skip_reason))
    if item.xfail_reason:
        # strict=False：预期失败的行万一通过了记 XPASS 而不是反过来判失败——
        # 数据行被修好不该让整次执行报红。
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

    - passed  → 正常返回
    - skipped → pytest.skip()（未装 Playwright/QuickJS、或套件已中止）
    - 其他    → pytest.fail()，附带首个失败断言/错误信息

    「未启用」的行走 mark.skip，根本进不到这里（结果由 pytest_driver 里的
    _MarkBookkeepingPlugin 补记）；「预期失败」的行会进来照常执行。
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
    # 回填给 HTML 报告的明细附件用（pytest_driver._make_xhtml_extras_plugin 回查）。
    # 必须在下面任何 skip/fail 之前赋值：那几个都是抛异常，之后的代码一行不跑。
    item.last_result = res
    status = res.get("status")

    # 预期失败的行确实失败了：平台侧已按 xfail 口径记成 skipped（不计失败、不中止套件），
    # 但仍要把失败抛给 pytest，才会被 mark.xfail 收成 XFAIL 而不是 SKIPPED。
    if res.get("param_xfail"):
        pytest.fail(str(res.get("error") or item.xfail_reason), pytrace=False)

    if status == "passed":
        return

    if status == "skipped":
        reason = res.get("error") or _first_step_error(res) or "用例被跳过"
        pytest.skip(reason)

    # failed / error：置中止标志（若策略为 stop），再让 pytest 记失败。
    # 预期失败的行走不到这里，因此一个已知缺陷的数据行不会把整个套件中止掉。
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
