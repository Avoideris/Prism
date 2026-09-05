"""会话级夹具要在**报告**里看得见（2026-08-23 报障，§5.43）。

§5.39 把接口夹具做完了，但报告只接了一半：用例档的记录进 `res["fixtures"]`，
`render_case_detail` 挂在各自用例下面渲染；**会话档的记录哪儿都没进**——
`fixture_notes()` 把它压成字符串扔进 `plan.notes`，而 notes 只在「执行记录」弹窗渲染，
报告页只吃 results。更糟的是 `fixture_notes()` 刻意只报 warn/error/skipped，
于是"夹具跑成功了"在报告里**一个字都没有**。

本机报障那次：夹具 #1「登录获取token」`scope=session`，执行 #1 通过，报告产物
`reports_output/html/record-1/report.html` 里「夹具」「登录获取token」「会话级」全 0 次
（注意 xhtml 报告里中文是 `\\uXXXX` 转义的，不能 grep 原文）。而渲染器
`_fixture_table` 的 `_FIXTURE_SCOPES` **早就有 "session": "会话级" 这一项**——
渲染能力一直在，只是没人喂数据：死代码型偏移第五次。

按四层各自钉：

1. 记录层：`ExecSession.session_fixture_records` 收 setup + teardown，且**只收会话档**
   （用例档的在 `res["fixtures"]`，两处都放就是同一件事两个源）。
2. 渲染层：`render_session_fixtures` 空记录不出面板、带样式与否、失败时默认展开、转义。
3. 产物层：平台自绘页与 pytest-xhtml 产物两条路都要有；xhtml 只能**事后补**
   （teardown 跑在 pytest 写完报告之后），所以还要钉幂等 + "已经补过截图查看器的报告
   仍然补得进面板"（两样共用一个标记的话第二样永远补不进）。
4. 接线层：`run_plan` 的返回值里带 `session_fixtures`，`_attach_html_report` 两条分支都传。
"""
from __future__ import annotations

import pytest

from app.models.execution import ExecutionRecord
from app.runner.pytest_driver import ExecSession, run_session
from app.services import html_report
from app.services.exec_engine import ExecPlan, _attach_html_report, run_plan
from app.services.report_detail import (
    SESSION_FIXTURE_MARKER,
    SHOT_VIEWER_MARKER,
    render_session_fixtures,
)

# ==================== 造数小工具 ====================


def _rec(name: str = "登录获取token", **kw) -> dict:
    """一条夹具执行记录，形态与 `runner/fixtures.py::_rec` 的产物一致。"""
    base = {
        "fixture_id": 1,
        "name": name,
        "scope": "session",
        "phase": "setup",
        "kind": "api",
        "status": "ok",
        "duration_ms": 906,
        "message": "",
    }
    base.update(kw)
    return base


def _api(aid: int, name: str, path: str) -> dict:
    return {
        "id": aid, "name": name, "method": "POST", "path": path,
        "headers": {}, "params": {}, "assertions": [], "extractors": [],
    }


def _fx(fid: int, name: str, **kw) -> dict:
    base = {
        "id": fid, "name": name, "scope": "session", "order_no": fid,
        "setup_kind": "api", "setup_api_id": None,
        "setup_language": "python", "setup_script": None,
        "teardown_kind": "none", "teardown_api_id": None,
        "teardown_language": "python", "teardown_script": None,
        "teardown_db_conn_id": None,
    }
    base.update(kw)
    return base


def _case(cid: int) -> dict:
    return {
        "id": cid, "name": f"用例{cid}", "case_type": "api",
        "method": "GET", "url": "/me", "assertions": [],
    }


@pytest.fixture()
def wire(monkeypatch):
    """打桩 httpx.Client，让夹具与用例都能"跑通"而不出网。"""
    import app.runner.api_runner as mod

    calls: list[str] = []

    class FakeResp:
        status_code = 200
        headers: dict = {}
        cookies: dict = {}
        text = "{}"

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
            calls.append(url)
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    return calls


# ==================== 1. 记录层 ====================
def test_session_records_collect_setup_and_teardown_in_order(wire):
    """setup 与 teardown 都要收，且 setup 在前——报告里的顺序就是这个顺序。"""
    session = ExecSession(
        cases=[_case(1), _case(2)],
        case_map={},
        base_url="http://x",
        apis={1: _api(1, "登录", "/login"), 2: _api(2, "登出", "/logout")},
        fixtures=[_fx(1, "登录夹具", setup_api_id=1, teardown_kind="api", teardown_api_id=2)],
    )
    run_session(session)

    got = [(r["phase"], r["name"], r["scope"], r["status"]) for r in session.session_fixture_records]
    assert got == [
        ("setup", "登录夹具", "session", "ok"),
        ("teardown", "登录夹具", "session", "ok"),
    ], got


def test_case_scope_records_stay_out_of_the_session_list(wire):
    """用例档的记录只在 `res["fixtures"]` 里。

    两处都放的话报告顶部的面板会把用例档的也列一遍，而它们已经挂在各自用例下面了——
    同一件事两个源，条数还会随用例数翻倍（§5.35）。
    """
    session = ExecSession(
        cases=[_case(1), _case(2)],
        case_map={},
        base_url="http://x",
        apis={1: _api(1, "建单", "/order")},
        fixtures=[_fx(1, "用例档夹具", scope="case", setup_api_id=1)],
    )
    run_session(session)

    assert session.session_fixture_records == [], "用例档的记录漏进会话档那份了"
    per_case = [len(r.get("fixtures") or []) for r in session.results]
    assert per_case == [1, 1], f"用例档记录没进各自的 res：{per_case}"


def test_aborted_session_still_records_the_failed_setup(monkeypatch):
    """报障那天走的就是这条路：setup 失败 → 不进 pytest → 报告是自绘页。

    那种时候最需要报告里写清楚是哪条夹具挂的，所以记录必须在 abort 分支也收。
    """
    import app.runner.api_runner as mod

    class Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("setup 失败后不该再发请求")

    monkeypatch.setattr(mod.httpx, "Client", Boom)
    session = ExecSession(
        cases=[_case(1)],
        case_map={},
        base_url="",  # 拼不出完整 URL（§5.41），setup 当场拒发
        apis={1: _api(1, "管理员登录", "/api/web/sys/login")},
        fixtures=[_fx(1, "登录获取token", setup_api_id=1)],
    )
    info = run_session(session)

    assert info["engine"] == "fixture-aborted", info
    recs = session.session_fixture_records
    assert [r["phase"] for r in recs] == ["setup"], recs
    assert recs[0]["status"] == "error" and recs[0]["name"] == "登录获取token"
    assert "没有选择环境" in recs[0]["message"], recs[0]["message"]


# ==================== 2. 渲染层 ====================
def test_no_records_renders_nothing():
    """空面板等于告诉人"这次有夹具但什么都没干"，比不画更误导。"""
    assert render_session_fixtures([]) == ""
    assert render_session_fixtures(None) == ""
    assert render_session_fixtures(["不是 dict", 42]) == ""


def test_panel_names_the_fixture_and_translates_every_column():
    html = render_session_fixtures([_rec(), _rec(phase="teardown", kind="sql", status="warn")])

    assert SESSION_FIXTURE_MARKER in html, "没带幂等标记，事后补会插出两份"
    assert "登录获取token" in html
    assert "会话级" in html and "前置" in html and "后置" in html
    assert "接口" in html and "清理 SQL" in html
    assert "906 ms" in html
    # 状态词用的是 `_BADGES` 那一套，不另认一套（报告里色板与用例段一致）
    assert "通过" in html


def test_failed_records_open_the_panel_by_default():
    ok_only = render_session_fixtures([_rec()])
    with_bad = render_session_fixtures([_rec(), _rec(name="清库", status="error", message="连不上")])

    assert "<details class='atpd-sec'>" in ok_only, "全 ok 时该折起来"
    assert "<details class='atpd-sec' open>" in with_bad, "有失败却没默认展开"
    assert "1 条未通过" in with_bad
    assert "连不上" in with_bad, "失败原因没进报告，人还得回后台翻日志"


def test_style_is_carried_only_when_asked():
    """xhtml 报告是第三方模板、没有 atpd-* 样式；自绘页整页已经带了一份。"""
    assert "<style>" in render_session_fixtures([_rec()], with_style=True)
    assert "<style>" not in render_session_fixtures([_rec()], with_style=False)


def test_fixture_name_is_escaped():
    """夹具名是用户填的，直接拼进报告会破版（这页还是 self-contained 的）。"""
    html = render_session_fixtures([_rec(name="<script>alert(1)</script>")])
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# ==================== 3. 产物层 ====================
def test_fallback_report_puts_the_panel_between_summary_and_cases(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    html_report.build_fallback_report(
        7, "冒烟", [{"case_id": 1, "name": "用例1", "status": "passed", "steps": []}],
        "并发线程 大于 1", [_rec()],
    )
    html = (tmp_path / "reports_output" / "html" / "record-7" / "report.html").read_text("utf-8")

    assert SESSION_FIXTURE_MARKER in html
    assert "登录获取token" in html
    # 兜底页与「平台原生报告」共用 native_report 的外壳（rpt-* 类）：面板夹在抬头总览
    # （PRISM 测试报告）与用例列表（<section class='rpt-cases'>）之间。用带引号的
    # `class='rpt-cases'` 而非裸 `rpt-cases`——后者在 <style> 里也有，会先命中 CSS。
    assert html.index("PRISM 测试报告") < html.index(SESSION_FIXTURE_MARKER) < html.index(
        "class='rpt-cases'"
    ), "面板没落在总览与用例列表之间"
    # 自绘页整页只该有一份样式（_SHELL_CSS + DETAIL_CSS 合在一个 <style> 里）
    assert html.count("<style>") == 1, "面板又带了一份样式"


def test_fallback_report_without_fixtures_is_unchanged(tmp_path, monkeypatch):
    """没夹具的执行不该多出任何痕迹（老执行、纯 UI 用例都是这种）。"""
    monkeypatch.chdir(tmp_path)
    html_report.build_fallback_report(8, "冒烟", [], "并发线程 大于 1")
    html = (tmp_path / "reports_output" / "html" / "record-8" / "report.html").read_text("utf-8")
    assert SESSION_FIXTURE_MARKER not in html
    assert "接口夹具" not in html


def test_patch_inserts_the_panel_after_the_hero_header(tmp_path):
    path = tmp_path / "report.html"
    path.write_text(
        "<html><body><header class='report-hero'>头</header><h1>用例</h1></body></html>",
        encoding="utf-8",
    )

    assert html_report.patch_xhtml_report(str(path), [_rec()]) is True
    html = path.read_text("utf-8")
    assert html.index("</header>") < html.index(SESSION_FIXTURE_MARKER) < html.index("<h1>用例</h1>")
    assert "登录获取token" in html
    assert "<style>" in html, "第三方模板没有 atpd-* 样式，面板必须自带一份"


def test_patch_without_a_header_falls_back_to_body(tmp_path):
    """插件模板改了也不能丢内容——报告里只有这一处记着会话档夹具跑没跑。"""
    path = tmp_path / "report.html"
    path.write_text("<html><body><h1>用例</h1></body></html>", encoding="utf-8")

    assert html_report.patch_xhtml_report(str(path), [_rec()]) is True
    html = path.read_text("utf-8")
    assert html.index("<body>") < html.index(SESSION_FIXTURE_MARKER) < html.index("<h1>用例</h1>")


def test_patch_is_idempotent_for_the_panel(tmp_path):
    path = tmp_path / "report.html"
    path.write_text("<html><body><h1>用例</h1></body></html>", encoding="utf-8")

    assert html_report.patch_xhtml_report(str(path), [_rec()]) is True
    once = path.read_text("utf-8")
    assert html_report.patch_xhtml_report(str(path), [_rec()]) is False
    assert path.read_text("utf-8") == once
    assert once.count(SESSION_FIXTURE_MARKER) == 1


def test_panel_still_goes_in_when_the_shot_viewer_is_already_there(tmp_path):
    """两样各认自己的标记。

    共用一个标记（或沿用"认到标记就整体 return"的老写法）时，先补过截图查看器的报告
    就永远补不进夹具面板了——而所有既有报告都已经补过查看器。
    """
    path = tmp_path / "report.html"
    path.write_text("<html><body><h1>用例</h1></body></html>", encoding="utf-8")
    assert html_report.patch_xhtml_report(str(path)) is True  # 只补查看器（没给夹具）
    assert SHOT_VIEWER_MARKER in path.read_text("utf-8")

    assert html_report.patch_xhtml_report(str(path), [_rec()]) is True
    html = path.read_text("utf-8")
    assert html.count(SHOT_VIEWER_MARKER) == 1, "查看器被补了第二遍"
    assert html.count(SESSION_FIXTURE_MARKER) == 1
    assert "登录获取token" in html


def test_patch_with_no_fixtures_reports_no_change(tmp_path):
    """返回值是"真改了文件"，别让"没夹具可补"看着像改过。"""
    path = tmp_path / "report.html"
    path.write_text("<html><body><h1>用例</h1></body></html>", encoding="utf-8")
    assert html_report.patch_xhtml_report(str(path)) is True   # 查看器
    assert html_report.patch_xhtml_report(str(path), []) is False


# ==================== 4. 接线层 ====================
def test_attach_passes_fixtures_to_the_produced_report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    produced = tmp_path / "record-21" / "report.html"
    produced.parent.mkdir()
    produced.write_text("<html><body>报告</body></html>", encoding="utf-8")

    record = ExecutionRecord(id=21, name="单线程冒烟")
    _attach_html_report(record, {
        "html_report": str(produced), "engine": "pytest", "results": [],
        "session_fixtures": [_rec()],
    })

    assert record.report_html_kind == html_report.KIND_XHTML
    html = produced.read_text("utf-8")
    assert SESSION_FIXTURE_MARKER in html, "_attach_html_report 没把夹具传给 patch"
    assert "登录获取token" in html


def test_attach_passes_fixtures_to_the_fallback_report(tmp_path, monkeypatch):
    """两条分支都要传。只接一条的话"报告里有没有夹具"取决于并发线程数。"""
    monkeypatch.chdir(tmp_path)
    record = ExecutionRecord(id=22, name="并发冒烟")
    _attach_html_report(record, {
        "html_report": None, "engine": "pytest-compatible-threaded",
        "results": [{"case_id": 1, "name": "用例1", "status": "passed", "steps": []}],
        "session_fixtures": [_rec()],
    })

    assert record.report_html_kind == html_report.KIND_BUILTIN
    html = (tmp_path / "reports_output" / "html" / "record-22" / "report.html").read_text("utf-8")
    assert SESSION_FIXTURE_MARKER in html
    assert "登录获取token" in html


async def test_run_plan_returns_the_session_fixture_records(wire):
    """接线的上游：`out` 里没这个键，下游两条分支传的就永远是空列表。"""
    plan = ExecPlan(
        project_id=1,
        target_type="case",
        target_id=1,
        cases=[_case(1)],
        case_map={},
        base_url="http://x",
        apis={1: _api(1, "登录", "/login")},
        fixtures=[_fx(1, "登录夹具", setup_api_id=1)],
    )
    out = await run_plan(plan, 999, publish_sse=False)

    recs = out.get("session_fixtures")
    assert isinstance(recs, list) and len(recs) == 1, recs
    assert recs[0]["name"] == "登录夹具" and recs[0]["phase"] == "setup"
