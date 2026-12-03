"""平台原生 HTML 报告（§3.14 · B3）接线测试。

用户报的第三件事：「pytest-xhtml 需要改造」。根子是 pytest-xhtml 是**执行期**插件，
报告只能在 pytest 跑的时候写文件，事后拿 `record.logs` 补不出来——并发/降级路径下
干脆没有。native_report 这一支只吃 logs、任何时候都能重画，把那条死路补上。

本文件钉四件事，每件都是这支相对另外两支的**立身之本**：
1. 画得出来：环形图 + 通过率 + 状态筛选 + 逐用例卡片，从一串结果 dict 现算；
2. 复用同一个用例明细渲染器（`render_case_detail(mode="builtin")`）——与 pytest 报告、
   兜底页三处同源，写成三份必然漂；
3. **不自报「非 pytest-xhtml」**：那条横幅是兜底页（冒充风险）专有的，本支明写是 Prism
   平台报告、不冒充谁，所以外壳共用、只差这一条横幅；
4. 时区纯净：本模块不碰时间，`started` 由调用方按本地时区格式化好再传进来
   （naive UTC 串塞给 JS new Date() 会差 8 小时，那个坑修在 reports.py 那侧）。

服务层直测（照 test_xhtml_report 的路子）：conftest 没有异步 client 夹具，也不需要——
`build_native_report` / `render_report_document` 都是纯函数，喂 logs 形态的 dict 即可。
"""
from __future__ import annotations

import os

from app.services import html_report, native_report
from app.services.native_report import (
    build_native_report,
    native_report_path,
    native_report_url,
    render_report_document,
)

# 一像素 PNG：截图要真落在磁盘上，builtin 模式才会渲染 <img>（读不到就退成一条说明）。
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\xda c\xf8\xcf\xc0\x00\x00"
    b"\x05\x00\x01\xff\xab\xce\x36\x89\x09\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _passed_api() -> dict:
    return {
        "case_id": 1,
        "name": "查询订单",
        "status": "passed",
        "duration_ms": 40,
        "case_type": "api",
        "extracted": {"order_no": "SN-20260824"},
        "steps": [
            {
                "name": "GET 订单",
                "status": "passed",
                "duration_ms": 22,
                "request": {
                    "method": "GET",
                    "url": "https://api.example.com/orders",
                    # 登录取 token 往下传是最常见的一段：报告会被下载转发，令牌不能明文躺着
                    "headers": {"Authorization": "Bearer " + "z" * 40, "Accept": "application/json"},
                    "params": {"page": 1},
                    "body": None,
                },
                "response": {"status_code": 200, "headers": {}, "body": {"order_no": "SN-20260824"}},
                "assertions": [
                    {"type": "status_code", "expected": 200, "actual": 200, "status": "passed"}
                ],
            }
        ],
    }


def _failed_ui(shot_path: str) -> dict:
    return {
        "case_id": 2,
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
                "assertions": [
                    {"type": "visible", "expected": "可见", "actual": "不可见",
                     "status": "failed", "error": "等待超时"}
                ],
                "artifacts": [
                    {"type": "screenshot", "name": "shot.png",
                     "path": shot_path, "url": "/uploads/ui-screenshots/shot.png"}
                ],
            }
        ],
    }


def _error_case() -> dict:
    return {"case_id": 3, "name": "启动就挂", "status": "error", "duration_ms": 0,
            "case_type": "api", "error": "连接被拒绝", "steps": []}


def _skipped_case() -> dict:
    return {"case_id": 4, "name": "被跳过", "status": "skipped", "duration_ms": 0,
            "case_type": "api", "steps": []}


def _four_cases(shot_path: str) -> list[dict]:
    """1 过 1 败 1 错 1 跳 = 4 条，通过率 25%——四种状态全走到。"""
    return [_passed_api(), _failed_ui(shot_path), _error_case(), _skipped_case()]


# ==================== 1. 路径 / 落盘 / 挂载 ====================
def test_url_and_path_share_the_html_mount():
    """原生报告与 pytest-xhtml 产物同住 record-{id}/、走同一个 /html-reports 挂载。

    错开挂载点所有链接就 404；不同名（native.html vs report.html）所以两者可并存。
    """
    assert native_report_url(3) == f"{html_report.HTML_MOUNT}/record-3/native.html"
    assert native_report_url(3).startswith(html_report.HTML_MOUNT + "/")
    assert native_report_path(3).endswith("native.html")
    # 同目录：purge_report 删整个 record-{id}/ 时本文件跟着一起清
    assert os.path.dirname(native_report_path(3)) == os.path.dirname(html_report.report_path(3))


def test_build_writes_the_file_and_returns_the_url(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    url = build_native_report(5, "冒烟", [_passed_api()])
    assert url == "/html-reports/record-5/native.html"
    assert os.path.exists(native_report_path(5))


# ==================== 2. 环形图 + 通过率 ====================
def test_draws_donut_and_pass_rate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    build_native_report(7, "回归", _four_cases(str(shot)))
    html = open(native_report_path(7), encoding="utf-8").read()

    # 通过率 = round(1*100/4) = 25%
    assert "25%" in html and "通过率" in html, "通过率没画出来"
    # 环形图是纯 SVG（无 ECharts/CDN，离线也能看）：灰底环 + 12 点起步旋转 + 通过色弧
    assert "viewBox='0 0 120 120'" in html
    assert "rotate(-90 60 60)" in html, "环形图没从 12 点方向起步"
    assert "stroke='#e6eaf2'" in html, "缺灰底环"
    assert "stroke='#18a66a'" in html, "缺通过（绿）那段弧"


# ==================== 3. 状态筛选（带计数） ====================
def test_status_filters_carry_counts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    build_native_report(8, "回归", _four_cases(str(shot)))
    html = open(native_report_path(8), encoding="utf-8").read()

    # 「全部」默认选中，各状态各 1 条
    assert "class='rpt-f rpt-f-all on'" in html, "「全部」筛选没默认选中"
    assert "data-filter='all'" in html and "全部 <b>4</b>" in html
    assert "data-filter='passed'" in html and "通过 <b>1</b>" in html
    assert "data-filter='failed'" in html and "失败 <b>1</b>" in html
    assert "data-filter='error'" in html and "错误 <b>1</b>" in html
    assert "data-filter='skipped'" in html and "跳过 <b>1</b>" in html


# ==================== 4. 逐用例卡片：状态 / 默认展开 / 徽标 ====================
def test_cards_carry_status_and_open_the_failures(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    build_native_report(9, "回归", _four_cases(str(shot)))
    html = open(native_report_path(9), encoding="utf-8").read()

    # 每张卡片带 data-status（筛选靠它显隐）
    for status in ("passed", "failed", "error", "skipped"):
        assert f"data-status='{status}'" in html, f"缺 {status} 卡片"

    # 失败/错误默认展开（失败时第一眼要看的东西）；通过/跳过折起来
    assert "data-status='failed' open>" in html, "失败用例没默认展开"
    assert "data-status='error' open>" in html, "错误用例没默认展开"
    assert "data-status='passed' open>" not in html, "通过用例不该默认展开"
    assert "data-status='skipped' open>" not in html, "跳过用例不该默认展开"

    # 中文徽标 + rpt- 状态类（色板与用例明细一致）
    assert "rpt-badge rpt-passed'>通过" in html
    assert "rpt-badge rpt-failed'>失败" in html
    assert "rpt-badge rpt-error'>错误" in html
    assert "rpt-badge rpt-skipped'>跳过" in html


# ==================== 5. 复用同一个用例明细渲染器 ====================
def test_reuses_the_case_detail_renderer(tmp_path, monkeypatch):
    """明细走 report_detail.render_case_detail(mode="builtin")——与真 pytest 报告同源。"""
    monkeypatch.chdir(tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    build_native_report(10, "回归", _four_cases(str(shot)))
    html = open(native_report_path(10), encoding="utf-8").read()

    assert "atpd-st" in html, "没走用例明细渲染器（缺步骤表）"
    # 接口明细：方法/URL/断言/提取变量
    assert "https://api.example.com/orders" in html
    assert "提取的变量" in html and "order_no" in html and "SN-20260824" in html
    # UI 明细：动作/定位/错误
    assert "//button[@id=" in html and "元素不可见" in html and "等待超时" in html


def test_embeds_screenshots_as_data_uri(tmp_path, monkeypatch):
    """builtin报告自包含截图，不依赖匿名静态上传路径。"""
    monkeypatch.chdir(tmp_path)
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    build_native_report(11, "回归", _four_cases(str(shot)))
    html = open(native_report_path(11), encoding="utf-8").read()

    assert "class='atpd-shot'" in html, "截图没渲染成缩略图"
    assert "<img class='atpd-shot' src='data:image/png;base64," in html
    assert "/uploads/ui-screenshots/shot.png" not in html
    # 查看器脚本一次都不该出现（塞了就是死代码）
    assert native_report.__dict__.get("shot_viewer_snippet") is None
    assert 'data-atpd="shot-viewer"' not in html


def test_native_report_enforces_report_wide_screenshot_budget(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(native_report, "MAX_REPORT_IMAGE_BYTES", len(_PNG))
    shot = tmp_path / "shot.png"
    shot.write_bytes(_PNG)
    case = {
        "name": "UI用例",
        "case_type": "ui",
        "status": "failed",
        "steps": [{"name": "step", "status": "failed", "artifacts": [
            {"type": "screenshot", "name": "shot.png", "path": str(shot),
             "url": "/uploads/ui-screenshots/shot.png"}
        ]}],
    }

    build_native_report(12, "预算测试", [case, case])
    html = open(native_report_path(12), encoding="utf-8").read()

    assert html.count("data:image/png;base64,") == 1
    assert "整份报告的截图内嵌预算已用尽" in html
    assert "/uploads/ui-screenshots/shot.png" not in html


def test_masks_sensitive_headers(tmp_path, monkeypatch):
    """报告是会被下载转发的单文件，Authorization 明文躺里等于把令牌散出去。"""
    monkeypatch.chdir(tmp_path)
    build_native_report(12, "回归", [_passed_api()])
    html = open(native_report_path(12), encoding="utf-8").read()

    assert "Bearer zzzz****zzzz" in html, "敏感请求头没打码"
    assert "z" * 40 not in html, "令牌明文进了报告"
    assert "已打码" in html


# ==================== 6. 与兜底页只差一条横幅 ====================
def test_native_has_no_fallback_banner_but_shares_the_shell(tmp_path, monkeypatch):
    """外壳共用、只差横幅：兜底页自报「非 pytest-xhtml」，原生报告不冒充谁所以不带。"""
    monkeypatch.chdir(tmp_path)
    results = [_passed_api()]

    build_native_report(13, "冒烟", results)
    native = open(native_report_path(13), encoding="utf-8").read()

    html_report.build_fallback_report(
        14, "冒烟", results, html_report.fallback_reason("pytest-compatible-threaded")
    )
    fallback = open(html_report.report_path(14), encoding="utf-8").read()

    # 原生报告：不带横幅（.rpt-banner 的 CSS 规则在共用外壳里恒在，所以按渲染出的
    # <div> 元素判，不按类名判——类名在 <style> 里两边都有）
    assert "非 pytest-xhtml" not in native, "原生报告冒了 pytest 的名"
    assert "<div class='rpt-banner'>" not in native
    # 兜底页：必须自报家门
    assert "非 pytest-xhtml" in fallback and "<div class='rpt-banner'>" in fallback
    # 同一套外壳：两边都有 hero / 筛选 / 用例区
    for token in ("rpt-hero", "rpt-filters", "class='rpt-cases'"):
        assert token in native and token in fallback, f"外壳没共用：{token}"


# ==================== 7. 元信息行：只渲染真有的键 ====================
def test_meta_line_renders_only_present_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build_native_report(
        15, "冒烟", [_passed_api()],
        meta={"started": "2026-08-24 09:30:00", "duration_ms": 1500, "triggered_by": "admin"},
    )
    html = open(native_report_path(15), encoding="utf-8").read()
    assert "开始" in html and "2026-08-24 09:30:00" in html
    assert "耗时" in html and "1.50s" in html
    assert "触发" in html and "admin" in html

    # 缺席的键不占位：不能显示「开始 None」
    build_native_report(16, "冒烟", [_passed_api()], meta={"duration_ms": 800})
    html2 = open(native_report_path(16), encoding="utf-8").read()
    assert "开始" not in html2, "没有 started 却画了「开始」"
    assert "None" not in html2, "缺席的键渲染成了 None"
    assert "800ms" in html2, "不足 1 秒该显示 ms"


def test_module_does_not_touch_timezones(tmp_path, monkeypatch):
    """时区纯净：started 原样回显，本模块不 astimezone/不 strftime。

    naive UTC 串塞给前端 new Date() 会当本地时间、差 8 小时——那个坑修在 reports.py
    （`created_at.astimezone().strftime(...)`），报告渲染只负责回显调用方给的字符串。
    """
    monkeypatch.chdir(tmp_path)
    build_native_report(17, "冒烟", [_passed_api()], meta={"started": "2026-08-24 17:05:42"})
    html = open(native_report_path(17), encoding="utf-8").read()
    assert "2026-08-24 17:05:42" in html, "started 被改写了（不该在报告层碰时区）"


# ==================== 8. 空报告：0% 而不是崩 ====================
def test_empty_report_is_zero_percent_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    build_native_report(18, "空跑", [])
    html = open(native_report_path(18), encoding="utf-8").read()

    assert "0%" in html and "通过率" in html
    # 环形图只留灰底环，不编数据（total==0 不能 ZeroDivisionError）
    assert "stroke='#e6eaf2'" in html
    assert "stroke='#18a66a'" not in html, "空报告不该有通过弧"
    # 筛完一个不剩的提示位在（默认 display:none，筛选后由 JS 显出）
    assert "data-empty" in html


# ==================== 9. 筛选脚本自成一体、不撕页面 ====================
def test_filter_script_is_well_formed():
    """整段 JS 里绝不能出现字面量 </script>（除自身闭合），否则注进 HTML 撕开页面。"""
    js = native_report._FILTER_JS
    assert js.count("<script") == 1 and js.count("</script>") == 1, "脚本开合不成对"
    # 去掉自身那对标签后，正文里不该再有闭合标签
    inner = js.split(">", 1)[1].rsplit("</script>", 1)[0]
    assert "</script" not in inner.lower(), "脚本正文里有闭合标签，会把页面撕开"
    # 筛选靠 data-filter 显隐，脚本必须真读它
    assert "data-filter" in js


# ==================== 10. 会话级夹具也能进原生报告 ====================
def test_session_fixtures_render_in_native_report(tmp_path, monkeypatch):
    """外壳共用，所以传进来的会话档夹具面板在原生报告里同样落在总览与用例之间。

    （注意：reports.py 事后生成时会话档夹具不落库、传不进来——那是已知保真缺口，
    不是本渲染器的问题；这里直测渲染能力。）
    """
    monkeypatch.chdir(tmp_path)
    fixtures = [{
        "fixture_id": 1, "name": "登录获取token", "scope": "session",
        "phase": "setup", "kind": "api", "status": "ok", "duration_ms": 906, "message": "",
    }]
    html = render_report_document(
        record_id=19, name="冒烟", results=[_passed_api()], session_fixtures=fixtures
    )
    assert "登录获取token" in html and "会话级" in html
    assert html.index("PRISM 测试报告") < html.index("登录获取token") < html.index(
        "class='rpt-cases'"
    ), "夹具面板没落在总览与用例列表之间"
