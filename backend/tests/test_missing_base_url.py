"""没选环境（base_url 为空）时，"拼不出完整 URL" 要报成能定位的话。

2026-08-22 报障：执行 #1 的报告首屏只有一句
``Request URL is missing an 'http://' or 'https://' protocol.``——那是 httpx 的原文，
既不说是哪个接口、也不说该去哪儿补。真因是那次执行**没有选择环境**：``build_plan`` 里
``base_url = ""``（只有 ``if env_id:`` 才填），而接口资产存的是相对路径，两者一撞就拼不出
合法地址。因为会话级夹具排在最前面，整轮执行连 pytest 都没进，报告降级成平台自绘页，
那句英文于是成了用户看到的全部内容。

本文件按"三个执行层措辞必须一致"钉（口径函数在 ``runner/varsub.unroutable_url_error``）：

1. 判据只看有没有 scheme，且**只在完全没有 scheme 时开火**——``file://`` 之类交给驱动自己报。
2. 两种成因分开报：没选环境 vs 环境的 base_url 漏了协议头。同一句英文对应两件事、
   修法完全不同，这是原报障最难查的地方。
3. 接口执行拒发，且**根本没碰 httpx**（会炸的假 client 钉死，不是"看着像没发"）。
4. 占位符未命中与本闸门同时成立时，让**占位符**那句赢：它更具体。
5. 端到端还原报障那一幕：会话级夹具 + 相对路径 + 无环境 → 夹具提示里是诊断而不是那句英文。
6. UI 执行同一个闸门，且浏览器都不开。
"""
from __future__ import annotations

from app.runner.api_runner import ApiCaseRunner
from app.runner.pytest_driver import ExecSession, run_session
from app.runner.varsub import unroutable_url_error

HTTPX_RAW = "missing an 'http://'"


# ==================== 1. 口径函数本身 ====================
def test_returns_none_when_the_url_is_already_absolute():
    assert unroutable_url_error("http://x/a", base_url="http://x", path="/a", aborted="x") is None
    assert unroutable_url_error("https://x/a", base_url="https://x", path="/a", aborted="x") is None


def test_other_schemes_are_left_to_the_driver():
    """``file://`` / ``ws://`` 不是本闸门要判的事：拦下来等于替驱动判"不支持"。"""
    assert unroutable_url_error("file:///c/a.html", base_url="", path="file:///c/a.html", aborted="x") is None
    assert unroutable_url_error("ws://x/s", base_url="", path="ws://x/s", aborted="x") is None


def test_scheme_must_be_at_the_start():
    """路径里带 ``://`` 的（``/redirect?to=http://x``）仍然算没有 scheme。"""
    msg = unroutable_url_error(
        "/redirect?to=http://x", base_url="", path="/redirect?to=http://x", aborted="未发送请求"
    )
    assert msg and "相对路径" in msg


# ==================== 2. 两种成因分开报 ====================
def test_no_environment_branch_names_the_path_and_where_to_fix_it():
    msg = unroutable_url_error(
        "/api/web/sys/admin/authorization/login",
        base_url="",
        path="/api/web/sys/admin/authorization/login",
        aborted="未发送请求",
    )
    assert msg
    assert "/api/web/sys/admin/authorization/login" in msg, f"没点名是哪个地址：{msg}"
    assert "没有选择环境" in msg, msg
    # 可行动那句话必须在报文里，否则人只知道"错了"不知道去哪改
    assert "新建执行" in msg, f"没说该去哪儿选环境：{msg}"
    assert HTTPX_RAW not in msg, "又把 httpx 的原文抄进来了"


def test_missing_scheme_in_base_url_is_a_different_message():
    """环境里写成 ``host:port`` 是另一件事：要去环境管理改，不是去选环境。"""
    msg = unroutable_url_error(
        "118.31.53.69:8081/login", base_url="118.31.53.69:8081", path="/login", aborted="未发送请求"
    )
    assert msg
    assert "base_url" in msg and "118.31.53.69:8081" in msg, msg
    assert "环境管理" in msg, f"没说去哪个页面改：{msg}"
    assert "http://118.31.53.69:8081" in msg, "没给出改成什么样，人还得自己猜"
    assert "没有选择环境" not in msg, "两种成因串了：环境是选了的，只是写漏了协议头"


# ==================== 3. 接口执行：拒发且没碰 httpx ====================
def test_api_runner_refuses_and_never_touches_httpx(monkeypatch):
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("拼不出完整 URL 却仍然发了请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    runner = mod.ApiCaseRunner(base_url="")
    step = runner._do_request({"name": "s", "method": "POST", "url": "/api/login"})

    assert step.status == "error"
    assert "/api/login" in (step.error or ""), step.error
    assert "没有选择环境" in (step.error or ""), step.error
    assert HTTPX_RAW not in (step.error or "")
    # 请求回声照样填好：报告里要能看见"本来打算发什么"
    assert step.request["url"] == "/api/login"


def test_multi_step_case_is_gated_too(monkeypatch):
    """报障那条路：用例走 api_steps 引用接口资产，路径在接口上、不在用例上。"""
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("拼不出完整 URL 却仍然发了请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    apis = {6: {"id": 6, "name": "管理员登录", "method": "POST", "path": "/api/web/sys/login"}}
    runner = mod.ApiCaseRunner(base_url="", apis=apis)
    res = runner.run({"id": 1, "name": "登录", "case_type": "api", "api_steps": [{"api_id": 6}]})

    assert res.status == "error"
    assert len(res.steps) == 1
    assert "没有选择环境" in (res.steps[0].error or ""), res.steps[0].error


def test_absolute_path_still_works_without_an_environment(monkeypatch):
    """反面：接口路径本身写成完整地址时，没选环境也照发——闸门不能把这条路堵死。"""
    from app.runner import api_runner as mod

    sent: list[str] = []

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
            sent.append(url)
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    runner = mod.ApiCaseRunner(base_url="")
    step = runner._do_request({"name": "s", "method": "GET", "url": "https://api.example.com/ping"})

    assert step.status == "passed", step.error
    assert sent == ["https://api.example.com/ping"]


# ==================== 4. 与占位符闸门的先后 ====================
def test_unresolved_placeholder_wins_over_the_url_gate(monkeypatch):
    """两个都成立时报占位符那句：它更具体（"哪个变量名写错了"）。"""
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("不该发请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    runner = mod.ApiCaseRunner(base_url="")
    step = runner._do_request({"name": "s", "url": "/u/${没这个变量}"})

    assert step.status == "error"
    assert "占位符未命中" in (step.error or ""), step.error
    assert "没有选择环境" not in (step.error or ""), "抢在占位符前面报了，真因被盖住"


# ==================== 5. 端到端还原报障那一幕 ====================
def test_session_fixture_note_carries_the_diagnosis_not_the_httpx_line(monkeypatch):
    """会话级夹具 + 相对路径 + 没选环境：夹具提示里必须是诊断，不是那句英文。

    这是用户实际看到的那条链：``fixtures._case_error_text`` 取的就是 step.error，
    ``fixture_notes`` 再拼进 ``execution_records.notes``，最后落到报告首屏。
    单点修在 ``_do_request`` 上，这一整条链是白捡的——本条就是来钉"真的白捡到了"。
    """
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("本次执行不该发出任何请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)

    session = ExecSession(
        cases=[{"id": 1, "name": "用例1", "case_type": "api", "method": "GET", "url": "/me"}],
        case_map={},
        base_url="",  # ← 没选环境
        apis={6: {"id": 6, "name": "管理员登录", "method": "POST", "path": "/api/web/sys/login"}},
        fixtures=[
            {
                "id": 1,
                "name": "登录获取token",
                "scope": "session",
                "order_no": 1,
                "setup_kind": "api",
                "setup_api_id": 6,
                "setup_language": "python",
                "setup_script": None,
                "teardown_kind": "none",
                "teardown_api_id": None,
                "teardown_language": "python",
                "teardown_script": None,
                "teardown_db_conn_id": None,
            }
        ],
    )

    info = run_session(session)

    assert info["engine"] == "fixture-aborted", info
    notes = " ".join(session.fixture_notes)
    assert "登录获取token" in notes, notes
    assert "没有选择环境" in notes, f"夹具提示里还是那句英文：{notes}"
    assert HTTPX_RAW not in notes, f"httpx 原文又漏到提示里了：{notes}"
    # 每条用例的 error 同样要带上诊断，否则逐条明细里仍旧是一句英文
    for res in session.results:
        assert "没有选择环境" in res["error"], res["error"]


# ==================== 6. UI 执行同一个闸门 ====================
def test_ui_runner_refuses_before_launching_a_browser(monkeypatch):
    """闸门在 playwright 可用性判定**之后**、真开浏览器**之前**。

    顺序是刻意的：没装浏览器时那份"步骤全 skipped + 值已渲染"的结果是排查参数化的
    唯一线索，抢在它前面报会把"平台缺浏览器"改判成"你没选环境"（连状态都从 skipped
    变成 failed）。所以这里得把 playwright 打桩成**可用**，再用会炸的驱动钉住"没开浏览器"。
    """
    from app.runner import ui_runner as mod

    def _boom():
        raise AssertionError("拼不出完整 URL 却仍然开了浏览器")

    monkeypatch.setattr(mod, "playwright_available", lambda: True)
    monkeypatch.setattr(mod, "_playwright_driver", _boom)
    res = mod.run_ui_case(
        {"id": 1, "name": "登录", "url": "/login", "ui_steps": [{"action": "click"}]},
        {},
        base_url="",
    )

    assert res.status == "failed"
    assert res.steps and res.steps[0].name == "打开起始页"
    assert "起始页地址" in (res.steps[0].error or ""), res.steps[0].error
    assert "没有选择环境" in (res.steps[0].error or ""), res.steps[0].error


def test_missing_playwright_still_wins_over_the_url_gate(monkeypatch):
    """没装浏览器时报的仍是"未安装 playwright"，且步骤值照样渲染出来。"""
    from app.runner import ui_runner as mod

    monkeypatch.setattr(mod, "playwright_available", lambda: False)
    res = mod.run_ui_case(
        {"id": 1, "name": "登录", "url": "/login", "ui_steps": [{"action": "fill", "value": "${u}"}]},
        {},
        base_url="",
        variables={"u": "alice"},
    )

    assert res.status == "skipped", f"状态被闸门改判了：{res.status}"
    assert "playwright" in (res.steps[0].error or ""), res.steps[0].error
    assert res.steps[0].value == "alice", "值没渲染，排查参数化的唯一线索丢了"


def test_recorded_script_case_is_not_gated(monkeypatch):
    """纯录制用例：``_run_recorded_pytest`` 不用 start_url，相对路径也不该拦。"""
    from app.runner import ui_runner as mod

    seen: list[str] = []
    monkeypatch.setattr(mod, "playwright_available", lambda: True)
    monkeypatch.setattr(
        # **_ 吃掉 browser_channel：本条只关心「录制分支没被闸门挡住」
        mod,
        "_run_recorded_pytest",
        lambda case, src, headless=True, **_: seen.append(src)
        or mod.UiCaseResult(case_id=1, name="rec"),
    )
    mod.run_ui_case(
        {"id": 1, "name": "录制", "url": "/login", "ui_steps": [], "script_source": "print(1)"},
        {},
        base_url="",
    )

    assert seen == ["print(1)"], "录制脚本分支被闸门挡住了"


def test_ui_case_without_a_start_page_is_not_gated(monkeypatch):
    """起始页为空是合法的（步骤自己导航）——别把这类用例一并拦掉。"""
    from app.runner import ui_runner as mod

    monkeypatch.setattr(mod, "playwright_available", lambda: False)
    res = mod.run_ui_case({"id": 1, "name": "无起始页", "url": "", "ui_steps": []}, {}, base_url="")

    assert res.status == "passed", f"空起始页被误拦：{[s.error for s in res.steps]}"


# ==================== 7. 接口调试与执行同一个闸门 ====================
async def test_debug_api_reports_the_same_diagnosis():
    """调试放过、执行拦下的话，"调试通了"就又一次证明不了"执行能通"。

    直接调端点函数：``env_id=None`` + ``project_id=None`` 这条路压根不碰 db
    （变量表只在有 project_id 时查、环境只在有 env_id 时取），所以 db 传 None 就够，
    不用为一句文案起一整套 ASGI 夹具。
    """
    from app.api.v1.testdesign import ApiDebugReq, debug_api

    out = await debug_api(
        ApiDebugReq(method="GET", path="/api/web/sys/login", env_id=None),
        _=None,  # type: ignore[arg-type]
        db=None,  # type: ignore[arg-type]
    )

    assert out["ok"] is False, out
    assert "没有选择环境" in (out["error"] or ""), out["error"]
    assert HTTPX_RAW not in (out["error"] or "")
    # 请求回声照样回，界面上「请求地址」栏不能因为拒发就空着
    assert out["request"]["url"] == "/api/web/sys/login"


def test_runner_base_url_is_rstripped_but_still_counts_as_present():
    """``base_url="/"`` 这种被 rstrip 成空串的写法算"没选环境"，别报成"漏协议头"。"""
    runner = ApiCaseRunner(base_url="/")
    assert runner.base_url == ""
    msg = unroutable_url_error("/a", base_url=runner.base_url, path="/a", aborted="未发送请求")
    assert msg and "没有选择环境" in msg
