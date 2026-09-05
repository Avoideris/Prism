"""HTML 报告（§3.14 / pytest-xhtml）接线测试。

这一路最容易坏在「看起来有报告」上：报告是**执行期**产物——pytest-xhtml 只能在
pytest 跑的时候写文件，事后拿 `record.logs` 补不出来。而平台有三条路径压根不经
pytest（workers>1 走线程池、没装 pytest 降级直跑、pytest 自身异常再降级）。所以
本文件的重点不是「能生成报告」，而是：

1. 装了插件才加 `--html`，没装一个字不加（探测式，不诈称）；
2. 三条非 pytest 路径一律回 `html_report=None`；
3. 真跑一次，断言 HTML 文件真落地、用例名真在里面 —— 唯一能证明"接上了"的硬证据；
4. 兜底页必须自报家门（页首写明「非 pytest-xhtml」+ 原因），不能冒充 pytest 产物；
5. URL 前缀与 main.py 的静态挂载点必须对得上，否则链接一律 404。
"""
from __future__ import annotations

import json
import os
import re

import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecSession, run_session
from app.services import html_report


def _case(cid: int, name: str = "用例") -> dict:
    return {"id": cid, "name": f"{name}{cid}", "case_type": "api"}


def _result(cid: int, status: str = "passed") -> dict:
    return {
        "case_id": cid,
        "name": f"用例{cid}",
        "status": status,
        "duration_ms": 1,
        "extracted": {},
        "case_type": "api",
        "steps": [],
    }


def _spy_pytest_main(monkeypatch, session: ExecSession) -> list[list[str]]:
    """拦掉 pytest.main，只记参数并把结果补上（否则会被判收集失败去降级直跑）。"""
    captured: list[list[str]] = []

    def fake_main(args, plugins=None):
        captured.append(list(args))
        for item in session.items:
            session.record(_result(item.case["id"]))
        return 0

    monkeypatch.setattr(pytest, "main", fake_main)
    return captured


# ==================== 1. 探测式：装了才加参数 ====================
def test_html_args_appended_when_plugin_available(monkeypatch, tmp_path):
    monkeypatch.setattr(pytest_driver, "_xhtml_available", lambda: True)
    session = ExecSession(cases=[_case(1)], case_map={})
    captured = _spy_pytest_main(monkeypatch, session)

    target = str(tmp_path / "report.html")
    info = run_session(session, None, target, "执行 #9 · 冒烟")

    args = captured[0]
    assert "--html" in args
    assert args[args.index("--html") + 1] == target
    assert "--self-contained-html" in args
    # 文件其实没落地（pytest.main 被拦了），所以不该报路径 —— 宁可没链接，
    # 也不给一个 404 的链接
    assert info["html_report"] is None


def test_no_html_args_when_plugin_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(pytest_driver, "_xhtml_available", lambda: False)
    session = ExecSession(cases=[_case(1)], case_map={})
    captured = _spy_pytest_main(monkeypatch, session)

    info = run_session(session, None, str(tmp_path / "report.html"), "标题")

    assert "--html" not in captured[0]
    assert "--self-contained-html" not in captured[0]
    assert info["html_report"] is None


# ==================== 2. 非 pytest 路径一律 None ====================
def test_parallel_path_has_no_html_report(monkeypatch, tmp_path):
    """workers>1 走线程池，压根不经 pytest —— 报告只能由兜底页补。"""
    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"])
    )
    session = ExecSession(cases=[_case(1), _case(2)], case_map={}, workers=2)
    info = run_session(session, None, str(tmp_path / "report.html"), "标题")

    assert info["engine"] == "pytest-compatible-threaded"
    assert info["html_report"] is None


def test_direct_path_has_no_html_report(monkeypatch, tmp_path):
    """没装 pytest 时降级直跑，同理没有报告。"""
    monkeypatch.setattr(pytest_driver, "pytest_available", lambda: False)
    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"])
    )
    session = ExecSession(cases=[_case(1)], case_map={})
    info = run_session(session, None, str(tmp_path / "report.html"), "标题")

    assert info["engine"] == "direct"
    assert info["html_report"] is None


def test_empty_session_has_no_html_report(tmp_path):
    session = ExecSession(cases=[], case_map={})
    info = run_session(session, None, str(tmp_path / "report.html"), "标题")
    assert info["engine"] == "none"
    assert info["html_report"] is None


# ==================== 3. 真跑一次：文件必须真落地 ====================
def _decode_jsonblob(path: str) -> dict:
    """把报告里的 data-jsonblob 解出来。

    pytest-xhtml 把整份结果塞进一个 HTML 属性：先 `json.dumps`（默认
    ensure_ascii=True，中文成 \\uXXXX），再 HTML 转义（引号成 &#34;）。
    浏览器端 JSON.parse 会还原成中文，**所以断言必须解码后再比**——直接在
    文件字节里找中文一定找不到，那是序列化方式，不是报告没写对。
    """
    import html as htmlmod

    raw = open(path, encoding="utf-8").read()
    match = re.search(r'data-jsonblob="(.*?)"', raw, re.S)
    assert match, "报告里没有 data-jsonblob，pytest-xhtml 的产物结构变了"
    return json.loads(htmlmod.unescape(match.group(1)))


def test_real_pytest_run_writes_report(monkeypatch, tmp_path):
    """唯一能证明"真接上了"的断言：真走一遍 pytest，报告里有这次的用例名。

    顺带钉住 id 不转义（见驱动里的 disable_test_id_escaping）：不关的话解出来的
    testId 是 `test_atp_case[\\u767b\\u5f55\\u5192\\u70df1#1]`，浏览器照原样显示，
    报告最核心的用途（一眼看出哪条用例挂了）当场作废。
    """
    if not pytest_driver._xhtml_available():
        pytest.skip("未安装 pytest-xhtml")

    monkeypatch.setattr(
        pytest_driver, "exec_case", lambda s, cd: _result(cd["id"])
    )
    session = ExecSession(cases=[_case(1, "登录冒烟")], case_map={})
    target = str(tmp_path / "report.html")
    title = "执行 #42 · 登录冒烟回归"

    info = run_session(session, None, target, title)

    assert info["engine"] == "pytest", info
    assert info["html_report"] == target
    assert os.path.exists(target)
    blob = _decode_jsonblob(target)
    ids = list(blob.get("tests", {}))
    assert any("登录冒烟1" in tid for tid in ids), \
        f"报告里没有用例名（id 被转义了？）：{ids}"
    assert blob.get("title") == title, "标题没被改写，pytest_xhtml_report_title 钩子没生效"
    assert title in open(target, encoding="utf-8").read(), "页面 <title> 没落到 HTML 上"


_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\xda c\xf8\xcf\xc0\x00\x00"
    b"\x05\x00\x01\xff\xab\xce\x36\x89\x09\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_real_run_attaches_step_detail_extras(monkeypatch, tmp_path):
    """报告里必须真有步骤明细与截图 —— 这是本轮的全部意义所在。

    之前报告只有「过了/没过」：平台与 pytest 之间只传三句话，步骤/请求/响应/断言/
    截图全留在平台自己的 results 里。这条用例真跑一遍 pytest，然后解开报告里的
    data-jsonblob，断言那些东西**真的**以附件形态落在了报告里。
    """
    if not pytest_driver._xhtml_available():
        pytest.skip("未安装 pytest-xhtml")

    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    ui_rich = {
        "case_id": 1,
        "name": "登录冒烟",
        "status": "failed",
        "duration_ms": 30,
        "case_type": "ui",
        "extracted": {},
        "steps": [
            {
                "name": "1. 点击 登录按钮",
                "status": "failed",
                "duration_ms": 12,
                "action": "click",
                "locator": "//button[@id='login']",
                "value": "",
                "error": "元素不可见",
                "request": {},
                "response": {},
                "assertions": [
                    {"type": "visible", "expected": "可见", "actual": "不可见",
                     "status": "failed", "error": "等待超时"}
                ],
                "artifacts": [
                    {"type": "screenshot", "name": "shot.png",
                     "path": str(shot), "url": "/uploads/ui-screenshots/shot.png"}
                ],
            }
        ],
    }
    api_rich = {
        "case_id": 2,
        "name": "查询订单",
        "status": "passed",
        "duration_ms": 40,
        "case_type": "api",
        "extracted": {"order_no": "SN-20260819"},
        "steps": [
            {
                "name": "GET 订单",
                "status": "passed",
                "duration_ms": 22,
                "request": {
                    "method": "GET",
                    "url": "https://api.example.com/orders",
                    "headers": {"Authorization": "Bearer " + "z" * 40, "Accept": "application/json"},
                    "params": {"page": 1},
                    "body": None,
                },
                "response": {"status_code": 200, "headers": {"Server": "nginx"},
                             "body": {"order_no": "SN-20260819"}},
                "assertions": [
                    {"type": "status_code", "expected": 200, "actual": 200, "status": "passed"}
                ],
                "error": None,
            }
        ],
    }
    monkeypatch.setattr(
        pytest_driver,
        "exec_case",
        lambda s, cd: dict(ui_rich if cd["id"] == 1 else api_rich),
    )
    session = ExecSession(cases=[_case(1, "登录冒烟"), _case(2, "查询订单")], case_map={})
    target = str(tmp_path / "report.html")

    info = run_session(session, None, target, "执行 #99 · 明细")
    assert info["html_report"] == target

    blob = _decode_jsonblob(target)
    extras = [e for entry in blob["tests"].values() for r in entry
              for e in (r.get("extras") or [])]
    kinds = [e["format_type"] for e in extras]
    assert kinds.count("html") == 2, f"两条用例都该有明细附件：{kinds}"
    assert "image" in kinds, f"截图附件没进报告：{kinds}"

    details = "".join(e["content"] for e in extras if e["format_type"] == "html")
    for token in (
        "点击 登录按钮", "click", "//button[@id=", "元素不可见", "等待超时",  # UI 明细
        "GET", "https://api.example.com/orders", "200", "Accept",           # 接口明细
        "提取的变量", "order_no", "SN-20260819",                              # 提取变量
    ):
        assert token in details, f"明细里缺了 {token!r}"
    assert "Bearer zzzz****zzzz" in details, "敏感请求头没打码"
    assert "z" * 40 not in details, "令牌明文进了报告"
    # 报告文件本身也不许有明文：blob 是 ensure_ascii 的 JSON，ASCII 令牌会原样落在字节里
    assert "z" * 40 not in open(target, encoding="utf-8").read(), "令牌明文落进了报告文件"

    image = next(e["content"] for e in extras if e["format_type"] == "image")
    assert image.startswith("data:image/png;base64,"), \
        f"截图不是内嵌 base64，单文件报告一挪机器就是破图：{image[:60]!r}"
    # 顺带钉住渲染层：报告页的 app.js 只认 image/video/html，别的格式静默丢弃
    assert set(kinds) <= {"html", "image"}


def test_capture_args_keep_server_noise_out(monkeypatch, tmp_path):
    """别让后端服务自己的输出灌进报告的 log 面板。

    pytest 是在 API 服务进程内跑的，默认 fd 级捕获会把整个进程的 stdout 收走：
    dev 下 DEBUG=true → SQLAlchemy echo，实测一条用例的 log 面板里 38,849 个字符
    全是 SQL。两个通道各走各的，所以两条参数缺一不可（实测 `--capture=sys` 下
    引擎建好时抓住的旧 stdout 引用写去真控制台，而用例自己的 print 照常进报告）。
    """
    monkeypatch.setattr(pytest_driver, "_xhtml_available", lambda: True)
    session = ExecSession(cases=[_case(1)], case_map={})
    captured = _spy_pytest_main(monkeypatch, session)

    run_session(session, None, str(tmp_path / "report.html"), "标题")

    args = captured[0]
    assert "--capture=sys" in args, "stdout 通道没关，报告 log 面板会被服务的 SQL 灌满"
    assert "log_level=WARNING" in args, "logging 通道没关，同一批 SQL 会从 Captured log 段进来"


def test_extras_plugin_tolerates_items_without_result(tmp_path):
    """没有执行结果的测试项（被 skip mark 挡下等）不能让钩子炸掉整次执行。"""
    plugin = pytest_driver._make_xhtml_extras_plugin()
    sample = tmp_path / "test_no_result_probe.py"
    sample.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('item', [None])\n"
        "def test_ok(item):\n    assert True\n",
        encoding="utf-8",
    )
    code = pytest.main(
        [str(sample), "-q", "--no-header", "-p", "no:cacheprovider",
         "-p", "no:randomly", "--rootdir", str(tmp_path)],
        plugins=[plugin],
    )
    assert int(code) == 0, "明细插件在没有结果的测试项上炸了"


def test_title_plugin_survives_missing_hookspec(monkeypatch, tmp_path):
    """插件没装时标题钩子不能把整次执行搞崩。

    `pytest_xhtml_report_title` 的 hookspec 由 pytest-xhtml 注册，没装就不存在；
    hookimpl 不标 optionalhook 的话 pluggy 会在 check_pending 阶段抛
    PluginValidationError。这里直接把这个插件塞进一次干净的 pytest.main 验证。
    """
    plugin = pytest_driver._make_xhtml_title_plugin("随便什么标题")
    sample = tmp_path / "test_sample_probe.py"
    sample.write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    code = pytest.main(
        [str(sample), "-q", "--no-header", "-p", "no:cacheprovider",
         "-p", "no:randomly", "--rootdir", str(tmp_path)],
        plugins=[plugin],
    )
    assert int(code) == 0, "标题插件让 pytest 起不来（optionalhook 掉了？）"


# ==================== 4. 兜底页必须自报家门 ====================
def test_fallback_report_declares_its_source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    url = html_report.build_fallback_report(
        7,
        "并发冒烟",
        [_result(1), _result(2, "failed") | {"error": "断言失败：期望 200 实际 500"}],
        html_report.fallback_reason("pytest-compatible-threaded"),
    )

    assert url == "/html-reports/record-7/report.html"
    html = open(html_report.report_path(7), encoding="utf-8").read()
    assert "非 pytest-xhtml" in html, "兜底页没自报家门，会被当成 pytest 产物读"
    assert "workers 大于 1" in html, "没写清为什么没有真报告"
    assert "并发冒烟" in html
    assert "断言失败：期望 200 实际 500" in html, "失败原因没进报告"


def test_every_non_pytest_engine_has_a_reason():
    """run_session 能回的每个非 pytest engine 名都要有人话解释，别落到兜底文案。"""
    for engine in ("pytest-compatible-threaded", "direct", "none"):
        assert engine in html_report.FALLBACK_REASONS, f"{engine} 没有对应原因文案"
    # engine == "pytest" 但没装插件：走默认文案，也必须说清是插件缺失
    assert "pytest-xhtml" in html_report.fallback_reason("pytest")


def test_attach_html_report_picks_kind(tmp_path, monkeypatch):
    """finalize 的分岔口：有真产物记 xhtml，没有就自绘并记 builtin。"""
    monkeypatch.chdir(tmp_path)
    from app.models.execution import ExecutionRecord
    from app.services.exec_engine import _attach_html_report

    real = ExecutionRecord(id=11, name="单线程冒烟")
    _attach_html_report(real, {"html_report": "/abs/report.html", "engine": "pytest",
                               "results": [_result(1)]})
    assert real.report_html == "/html-reports/record-11/report.html"
    assert real.report_html_kind == html_report.KIND_XHTML

    fallback = ExecutionRecord(id=12, name="并发冒烟")
    _attach_html_report(fallback, {"html_report": None,
                                   "engine": "pytest-compatible-threaded",
                                   "results": [_result(1)]})
    assert fallback.report_html == "/html-reports/record-12/report.html"
    assert fallback.report_html_kind == html_report.KIND_BUILTIN
    assert "非 pytest-xhtml" in open(html_report.report_path(12), encoding="utf-8").read()


# ==================== 5. URL 前缀 vs 静态挂载点 ====================
def test_url_prefix_matches_static_mount():
    """URL 构造与 main.py 的挂载点必须同源，错开一个字所有链接就 404。"""
    from starlette.routing import Mount

    from app.main import app

    mounts = {
        r.path: getattr(r.app, "directory", None)
        for r in app.routes
        if isinstance(r, Mount)
    }
    assert html_report.HTML_MOUNT in mounts, "main.py 没挂 /html-reports"
    assert os.path.abspath(str(mounts[html_report.HTML_MOUNT])) == os.path.abspath(
        html_report.HTML_ROOT
    )
    assert html_report.report_url(3).startswith(html_report.HTML_MOUNT + "/")


def test_record_exposes_report_columns():
    """执行记录必须带出报告字段，否则前端拿不到链接。"""
    from app.models.execution import ExecutionRecord

    cols = {c.name for c in ExecutionRecord.__table__.columns}
    assert {"report_html", "report_html_kind"} <= cols


# ==================== 6. log 面板与截图查看器 ====================
# 用户报的两件事，根因各自独立：
#   ① 点截图跳转页面显示错误 —— 报告用 --self-contained-html，截图内联成 data: URI，
#      插件的点击处理是 window.open(那串 data URI)，而浏览器禁止顶层窗口导航到 data:。
#   ② log 面板永远是 "No log output captured." —— 平台的执行不经 print/logging，
#      pytest 一个字都没捕到（且刻意关了两条捕获通道挡服务噪音），面板自然是空的。
from app.services import report_detail  # noqa: E402
from app.services.report_detail import MAX_LOG_CHARS, render_case_log  # noqa: E402


def _rich_ui_result(shot_path: str | None = None) -> dict:
    return {
        "case_id": 8,
        "name": "登录冒烟",
        "status": "failed",
        "duration_ms": 1234,
        "case_type": "ui",
        "extracted": {"token": "T" * 40, "order_no": "SN-1"},
        "teardown": {"status": "ok", "duration_ms": 12, "message": "已执行 2 条清理 SQL"},
        "error": "用例整体失败",
        "steps": [
            {
                "name": "1. 点击 登录按钮",
                "status": "failed",
                "duration_ms": 523,
                "action": "click",
                "locator": "//button[@id='login']",
                "value": "admin",
                "error": "元素不可见\n等待 5s 超时",
                "assertions": [
                    {"type": "visible", "expected": "可见", "actual": None,
                     "status": "failed", "error": "等待超时"}
                ],
                "artifacts": (
                    [{"type": "screenshot", "name": "shot.png",
                      "path": shot_path, "url": "/uploads/ui-screenshots/shot.png"}]
                    if shot_path else []
                ),
            }
        ],
    }


def test_case_log_carries_the_whole_run(tmp_path):
    """log 面板要能独立读懂这次执行：跑了什么、断在哪、留下了什么。"""
    text = render_case_log(_rich_ui_result(str(tmp_path / "shot.png")))

    for token in (
        "用例「登录冒烟」#8", "类型 UI", "结果 失败", "耗时 1234 ms",   # 抬头
        "步骤 1 个", "[1/1] 失败 · 523 ms · 1. 点击 登录按钮",           # 步骤行
        "click //button[@id='login'] = admin",                          # 动作/定位/输入
        "断言 visible 期望=可见 实际=（空） → 失败：等待超时",             # 断言
        "截图 shot.png /uploads/ui-screenshots/shot.png",                # 截图指路
        "错误：", "元素不可见",                                          # 步骤错误
        "提取的变量：", "order_no=SN-1",                                 # 提取变量
        "后置处理：通过", "已执行 2 条清理 SQL",                          # 后置
        "用例级错误：", "用例整体失败",                                   # 用例级错误
    ):
        assert token in text, f"执行日志里缺了 {token!r}\n---\n{text}"

    # 多行错误必须整块缩进：顶格的续行会被当成新条目读
    assert "\n        等待 5s 超时" in text, f"多行错误没缩进：\n{text}"


def test_case_log_masks_secrets():
    """这段文本失败时会跟着 pytest 摘要进终端和后端日志，比只躺在报告里散得远。"""
    text = render_case_log(_rich_ui_result())

    assert "TTTT****TTTT" in text, "提取到的令牌没打码"
    assert "T" * 40 not in text, "令牌明文进了执行日志"
    assert "order_no=SN-1" in text, "非敏感变量被连坐打码了"


def test_case_log_is_bounded():
    """一条几千步的用例不能把 log 面板撑成几 MB（报告是单文件，要能发给人看）。"""
    res = {
        "case_id": 1, "name": "长跑", "status": "passed", "duration_ms": 1,
        "case_type": "api", "steps": [
            {"name": f"第 {i} 步", "status": "passed", "duration_ms": 1,
             "request": {"method": "GET", "url": "https://api.example.com/" + "p" * 80},
             "response": {"status_code": 200}}
            for i in range(600)
        ],
    }
    text = render_case_log(res)

    assert len(text) <= MAX_LOG_CHARS + 200, f"没截断，长度 {len(text)}"
    assert "已截断" in text, "截断了却没说，读的人会以为用例只跑了这么多步"
    assert "步骤 600 个" in text, "截断不该把抬头的总数一起吃掉"


def test_case_log_clips_one_huge_value():
    """单个值也要收：一个几十 KB 的响应体挤在一行里，日志就没法扫了。"""
    res = {
        "case_id": 1, "name": "大响应", "status": "failed", "duration_ms": 1,
        "case_type": "api", "steps": [
            {"name": "查询", "status": "failed", "duration_ms": 1,
             "request": {"method": "GET", "url": "https://api.example.com/x"},
             "response": {"status_code": 200},
             "assertions": [{"type": "body", "expected": "x", "actual": "y" * 5000,
                             "status": "failed"}]}
        ],
    }
    text = render_case_log(res)

    assert max(len(line) for line in text.split("\n")) < 600, "有一行长到没法读了"
    assert "y" * 300 not in text, "长值没截断"


def test_case_log_says_when_there_is_nothing():
    """没有步骤时也得说句话，不能给一块空白让人以为日志又没接上。"""
    text = render_case_log({"case_id": 1, "name": "启动就挂", "status": "error",
                            "duration_ms": 0, "error": "连接被拒绝"})

    assert "没有步骤明细" in text
    assert "连接被拒绝" in text
    assert "No log output captured." not in text


def test_case_log_carries_pre_skipped():
    """用例级前置被跳过要进纯文本日志（§5.52）：这份文本会跟着 pytest 的失败摘要
    进终端与后端日志，比只躺在报告里的 HTML 明细散布得远，更该带上「脚本没跑」这件事。
    """
    base = {"case_id": 1, "name": "带前置的用例", "status": "passed", "duration_ms": 3,
            "case_type": "api",
            "steps": [{"name": "查询", "status": "passed", "duration_ms": 1,
                       "request": {"method": "GET", "url": "https://api.example.com/x"},
                       "response": {"status_code": 200}}]}
    # 正向对照：没跳过时不该出现这句（否则下面那条断言可能只是在量一段写死的文案）
    assert "前置脚本被跳过" not in render_case_log(dict(base))

    text = render_case_log({**base, "pre_skipped": "未知前置语言「typescript」，已跳过此脚本"})
    assert "前置脚本被跳过：未知前置语言「typescript」，已跳过此脚本" in text
    # 位置跟时序走：排在步骤之前
    assert text.index("前置脚本被跳过") < text.index("[1/1]")


def test_real_run_fills_the_log_panel(monkeypatch, tmp_path):
    """真跑一遍 pytest，报告里那块 log 面板必须真有内容 —— 用户报的就是这一条。

    断言前先 `html.unescape`：pytest-xhtml 对 sections 做过一层 `escape()`，
    而面板是 `innerHTML = log` 渲染的、浏览器会还原，所以按还原后的文本比才等于
    按用户看到的比（直接在文件字节里找引号一定找不到，那是序列化方式）。
    """
    if not pytest_driver._xhtml_available():
        pytest.skip("未安装 pytest-xhtml")
    import html as htmlmod

    monkeypatch.setattr(pytest_driver, "exec_case", lambda s, cd: _rich_ui_result())
    session = ExecSession(cases=[_case(8, "登录冒烟")], case_map={})
    target = str(tmp_path / "report.html")

    run_session(session, None, target, "执行 #8 · 日志")

    blob = _decode_jsonblob(target)
    logs = htmlmod.unescape(
        "\n".join(r.get("log") or "" for e in blob["tests"].values() for r in e)
    )
    assert "No log output captured." not in logs, "面板还是空的，sections 没递到"
    assert "执行日志" in logs, "section 抬头丢了"
    for token in (
        "用例「登录冒烟」#8",
        "[1/1] 失败 · 523 ms · 1. 点击 登录按钮",
        "click //button[@id='login'] = admin",
        "元素不可见",
        "已执行 2 条清理 SQL",
    ):
        assert token in logs, f"log 面板里缺了 {token!r}\n---\n{logs}"
    assert "T" * 40 not in open(target, encoding="utf-8").read(), "令牌明文落进了报告文件"


def test_viewer_script_never_navigates_to_a_data_uri():
    """查看器的立身之本：不许再走 window.open —— 那就是用户点出错误页的原因。"""
    js = report_detail.SHOT_VIEWER_JS
    # 注释里会引用出问题的那行原文（讲清为什么要拦），所以只按代码行断言
    code = "\n".join(ln for ln in js.split("\n") if not ln.strip().startswith("//"))

    assert "window.open" not in code, "又用回 window.open 了，data: 顶层导航一定被浏览器拦"
    # 捕获阶段拦下并掐断传播，插件挂在 img 自己身上的处理才不会跟着跑一遍
    assert "stopPropagation" in code, "没掐断传播，插件的 openImg 照样会开一个打不开的页"
    assert "preventDefault" in code
    assert "}, true);" in code, "监听没挂在捕获阶段，冒泡阶段来不及拦目标元素上的处理"
    assert "</script" not in js.lower(), "脚本里有闭合标签，注进报告会把页面撕开"

    snippet = report_detail.shot_viewer_snippet()
    assert snippet.startswith("<script ") and snippet.endswith("</script>")
    assert report_detail.SHOT_VIEWER_MARKER in snippet, "片段没带标记，幂等判断会失效"


def test_patch_report_injects_viewer_once(tmp_path):
    path = tmp_path / "report.html"
    path.write_text("<html><body><h1>报告</h1></body></html>", encoding="utf-8")

    assert html_report.patch_xhtml_report(str(path)) is True
    patched = path.read_text(encoding="utf-8")
    assert patched.count(report_detail.SHOT_VIEWER_MARKER) == 1
    assert patched.index(report_detail.SHOT_VIEWER_MARKER) < patched.rfind("</body>"), \
        "脚本插到了 </body> 之后"
    assert "<h1>报告</h1>" in patched, "原报告内容被动了"

    # 幂等：同一份报告不会被补第二遍（重跑、或将来别处也调一次）
    assert html_report.patch_xhtml_report(str(path)) is False
    assert path.read_text(encoding="utf-8") == patched


def test_patch_report_without_body_tag_still_injects(tmp_path):
    """插件模板改了/出片段式报告时也要能补上，脚本自带 DOMContentLoaded 兜底。"""
    path = tmp_path / "frag.html"
    path.write_text("<div>片段</div>", encoding="utf-8")

    assert html_report.patch_xhtml_report(str(path)) is True
    assert report_detail.SHOT_VIEWER_MARKER in path.read_text(encoding="utf-8")


def test_patch_report_missing_file_is_not_fatal(tmp_path):
    """补不上就算了：报告本体已经落盘可看，不该为一个查看器把执行收尾搞失败。"""
    assert html_report.patch_xhtml_report(str(tmp_path / "nope.html")) is False


def test_attach_html_report_patches_the_produced_report(tmp_path, monkeypatch):
    """接线断言：真产物这条路上必须顺手补好查看器，否则线上报告照旧点不开截图。"""
    monkeypatch.chdir(tmp_path)
    from app.models.execution import ExecutionRecord
    from app.services.exec_engine import _attach_html_report

    produced = tmp_path / "record-21" / "report.html"
    produced.parent.mkdir()
    produced.write_text("<html><body>报告</body></html>", encoding="utf-8")

    record = ExecutionRecord(id=21, name="单线程冒烟")
    _attach_html_report(record, {"html_report": str(produced), "engine": "pytest",
                                 "results": [_result(1)]})

    assert record.report_html_kind == html_report.KIND_XHTML
    assert report_detail.SHOT_VIEWER_MARKER in produced.read_text(encoding="utf-8"), \
        "_attach_html_report 没调 patch_xhtml_report"
