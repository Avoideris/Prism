"""用例明细渲染器（`services/report_detail`）测试。

这一路的价值全在「报告里到底能不能看见东西」，所以断言全部盯着**渲染出来的
HTML 片段**，不盯中间数据结构。三条最容易坏的地方各有专门用例：

1. **敏感请求头**：Authorization / Cookie 明文一旦进报告，就等于把令牌散进了一个
   会被下载、转发、贴群的单文件里。所以不止断"有打码形态"，还要断**明文不出现**。
2. **截图的两种写法**：真报告是自包含单文件，只认 base64；兜底页是平台自己服务的，
   用 URL。写混了症状是「报告里全是破图」，而破图在单测里很容易蒙混过关。
3. **附件只能是 html / image**：报告页的 app.js 只渲染 image/video/html，
   `text` / `json` / `url` 附件会被**静默丢掉**——超限截图因此必须退化成片段里的
   `<a>`，不能图省事用 extras.url。
"""
from __future__ import annotations

import base64
import os

from app.services import report_detail as rd

# 1x1 透明 PNG（合法 PNG 字节，够 base64 往返与 getsize 判断用）
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)

_SECRET = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.s3cr3tS1gnatur3"


def _api_res(**over) -> dict:
    res = {
        "case_id": 1,
        "name": "登录接口",
        "status": "failed",
        "duration_ms": 120,
        "case_type": "api",
        "extracted": {"token": "abc123", "user_id": 7},
        "steps": [
            {
                "name": "登录",
                "status": "failed",
                "duration_ms": 88,
                "request": {
                    "method": "POST",
                    "url": "https://api.example.com/v1/login",
                    "headers": {
                        "Authorization": _SECRET,
                        "Cookie": "session=9f8e7d6c5b4a3210; theme=dark",
                        "Content-Type": "application/json",
                    },
                    "params": {"lang": "zh-CN"},
                    "body": {"username": "admin", "password": "admin123"},
                },
                "response": {
                    "status_code": 500,
                    "headers": {"Set-Cookie": "session=deadbeefcafebabe", "Server": "nginx"},
                    "body": {"detail": "内部错误"},
                },
                "assertions": [
                    {"type": "status_code", "expected": 200, "actual": 500, "status": "failed",
                     "error": "状态码不符"},
                    {"type": "response_time", "expected": "<1000", "actual": 88, "status": "passed"},
                ],
                "error": "断言失败：状态码 500",
            }
        ],
    }
    res.update(over)
    return res


def _ui_res(shot_path: str | None = None, shot_url: str = "/uploads/ui-screenshots/a.png") -> dict:
    artifacts = []
    if shot_path is not None:
        artifacts.append(
            {"type": "screenshot", "name": "a.png", "path": shot_path, "url": shot_url}
        )
    return {
        "case_id": 2,
        "name": "登录页冒烟",
        "status": "failed",
        "duration_ms": 3000,
        "case_type": "ui",
        "extracted": {},
        "steps": [
            {
                "name": "1. 点击 登录按钮",
                "status": "failed",
                "duration_ms": 1200,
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
                "artifacts": artifacts,
            }
        ],
    }


# ==================== 1. 接口用例：明细该有的都要有 ====================
def test_api_detail_renders_every_field():
    html = rd.render_case_detail(_api_res())

    for token in (
        "POST", "https://api.example.com/v1/login", "500",          # 步骤表
        "Content-Type", "application/json",                          # 请求头（非敏感，明文）
        "lang", "zh-CN",                                             # Query 参数
        "admin123",                                                  # 请求体
        "内部错误",                                                   # 响应体
        "status_code", "状态码不符",                                   # 断言表
        "提取的变量", "token", "user_id",                              # 用例级提取
        "断言失败：状态码 500",                                        # 步骤错误
    ):
        assert token in html, f"明细里缺了 {token!r}"
    assert "断言（1/2 通过）" in html


def test_api_detail_masks_secrets_and_never_leaks_plaintext():
    html = rd.render_case_detail(_api_res())

    # 明文一个字都不许出现（含 Cookie 值与响应的 Set-Cookie）
    assert _SECRET not in html
    assert "eyJhbGciOiJIUzI1NiJ9" not in html
    assert "9f8e7d6c5b4a3210" not in html
    assert "deadbeefcafebabe" not in html
    # 但要留够对账的信息：认证方案 + 前后几位 + 一个显式的「已打码」标记
    assert "Bearer eyJh****tur3" in html
    assert "已打码" in html


def test_mask_secret_keeps_scheme_and_starres_short_values():
    assert rd.mask_secret("Bearer " + "a" * 40) == "Bearer aaaa****aaaa"
    assert rd.mask_secret("Basic YWRtaW46YWRtaW4xMjM=") == "Basic YWRt****MjM="
    # 短值整条打星：留前 4 后 4 等于把一个 10 位令牌泄露 8 位
    assert rd.mask_secret("short-tok") == "****"
    assert rd.mask_secret("") == ""
    assert rd.mask_secret(None) == ""
    # 无方案前缀的裸值照样打码
    assert rd.mask_secret("9f8e7d6c5b4a3210") == "9f8e****3210"


def test_is_sensitive_header_matches_real_world_names():
    for name in ("Authorization", "authorization", "Cookie", "Set-Cookie", "X-Api-Key",
                 "x-auth-token", "Proxy-Authorization", "X-CSRF-Token", "app_secret"):
        assert rd.is_sensitive_header(name), name
    for name in ("Content-Type", "Accept", "User-Agent", "Host", "Content-Length"):
        assert not rd.is_sensitive_header(name), name


# ==================== 2. UI 用例与截图 ====================
def test_ui_detail_renders_action_columns():
    html = rd.render_case_detail(_ui_res())
    for token in ("动作", "元素定位", "click", "//button[@id=&#x27;login&#x27;]", "元素不可见"):
        assert token in html, f"UI 明细里缺了 {token!r}"


def test_builtin_mode_inlines_screenshot_data(tmp_path):
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    html = rd.render_case_detail(_ui_res(str(shot)), mode="builtin")
    assert "<img class='atpd-shot' src='data:image/png;base64," in html
    assert "/uploads/ui-screenshots/a.png" not in html


def test_pytest_mode_points_at_media_area(tmp_path):
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    html = rd.render_case_detail(_ui_res(str(shot)), mode="pytest")
    assert "见下方截图区" in html, "真报告里截图走图片附件，片段里要有指路"
    assert "<img" not in html, "真报告里不该在片段里重复放图（会和媒体区各显示一遍）"


def test_resolve_screenshots_reads_base64(tmp_path):
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    shots = rd.resolve_screenshots(_ui_res(str(shot)))
    assert len(shots) == 1
    assert base64.b64decode(shots[0]["b64"]) == _PNG
    assert shots[0]["skip_reason"] is None
    assert shots[0]["step_index"] == 1


def test_resolve_screenshots_survives_missing_file(tmp_path):
    shots = rd.resolve_screenshots(_ui_res(str(tmp_path / "gone.png")))
    assert shots[0]["b64"] is None
    assert "不在磁盘" in shots[0]["skip_reason"]


def test_oversize_screenshot_never_falls_back_to_public_link(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "MAX_IMAGE_BYTES", 1)
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    res = _ui_res(str(shot))

    shots = rd.resolve_screenshots(res)
    assert shots[0]["b64"] is None and "上限" in shots[0]["skip_reason"]
    html = rd.render_case_detail(res, mode="pytest", shots=shots)
    assert "未内嵌" in html
    assert "/uploads/ui-screenshots/a.png" not in html


def test_legacy_screenshot_urls_are_inlined_within_budget(tmp_path):
    shot_dir = tmp_path / "uploads" / "ui-screenshots"
    shot_dir.mkdir(parents=True)
    (shot_dir / "legacy.png").write_bytes(_PNG)
    html = "<img src='/uploads/ui-screenshots/legacy.png'>"

    result = rd.inline_legacy_screenshot_urls(html, str(tmp_path / "uploads"))

    assert "data:image/png;base64," + base64.b64encode(_PNG).decode("ascii") in result
    assert "/uploads/ui-screenshots/" not in result


def test_legacy_screenshot_urls_are_removed_when_over_budget(tmp_path, monkeypatch):
    shot_dir = tmp_path / "uploads" / "ui-screenshots"
    shot_dir.mkdir(parents=True)
    (shot_dir / "legacy.png").write_bytes(_PNG)
    monkeypatch.setattr(rd, "MAX_REPORT_IMAGE_BYTES", 1)

    result = rd.inline_legacy_screenshot_urls(
        "<img src='/uploads/ui-screenshots/legacy.png'>", str(tmp_path / "uploads")
    )

    assert "data:image/png;base64," in result
    assert "/uploads/ui-screenshots/" not in result


def test_case_image_budget_stops_inlining(tmp_path, monkeypatch):
    """单条用例的内嵌总量有上限：一条 UI 用例截十几张图不该把报告撑爆。"""
    monkeypatch.setattr(rd, "MAX_CASE_IMAGE_BYTES", len(_PNG))
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    res = _ui_res(str(shot))
    res["steps"][0]["artifacts"] = list(res["steps"][0]["artifacts"]) * 3

    shots = rd.resolve_screenshots(res)
    assert [bool(s["b64"]) for s in shots] == [True, False, False]
    assert all("上限" in s["skip_reason"] for s in shots[1:])


# ==================== 3. pytest 附件：只能 html / image ====================
def test_build_pytest_extras_shape(tmp_path):
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    extras = rd.build_pytest_extras(_ui_res(str(shot)))

    assert extras[0]["format_type"] == "html"
    assert "atpd-st" in extras[0]["content"]
    images = [e for e in extras if e["format_type"] == "image"]
    assert len(images) == 1
    assert images[0]["mime_type"] == "image/png"
    assert base64.b64decode(images[0]["content"]) == _PNG
    # 附件名＝步骤名，序号不许重复一遍（UI 步骤名自带 "1. "，见 ui_runner._step_name）
    assert images[0]["name"] == "1. 点击 登录按钮"
    # app.js 只渲染 image/video/html，别的格式会被静默丢掉 —— 一个都不许有
    assert {e["format_type"] for e in extras} <= {"html", "image"}


def test_build_pytest_extras_without_screenshot_is_html_only():
    extras = rd.build_pytest_extras(_api_res())
    assert [e["format_type"] for e in extras] == ["html"]


def test_extra_name_gets_index_when_step_name_lacks_one(tmp_path):
    """接口步骤名不带序号（UI 的带），这时才该补前缀 —— 补错了媒体区标题对不上步骤表。"""
    shot = tmp_path / "a.png"
    shot.write_bytes(_PNG)
    res = _ui_res(str(shot))
    res["steps"][0]["name"] = "打开登录页"
    images = [e for e in rd.build_pytest_extras(res) if e["format_type"] == "image"]
    assert images[0]["name"] == "1. 打开登录页"


# ==================== 4. 健壮性：明细坏了不许连带弄没报告 ====================
def test_long_body_is_truncated(monkeypatch):
    monkeypatch.setattr(rd, "MAX_TEXT_CHARS", 20)
    res = _api_res()
    res["steps"][0]["request"]["body"] = "x" * 500
    html = rd.render_case_detail(res)
    assert "已截断" in html
    assert "x" * 500 not in html


def test_step_name_is_escaped():
    res = _api_res()
    res["steps"][0]["name"] = "<script>alert(1)</script>"
    html = rd.render_case_detail(res)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_malformed_result_does_not_raise():
    for bad in (
        {},
        {"case_type": "ui", "steps": None},
        {"case_type": "api", "steps": ["不是 dict", None]},
        {"case_type": "api", "steps": [{"request": "不是 dict", "response": 42,
                                        "assertions": "不是 list"}]},
        {"extracted": "不是 dict", "teardown": "不是 dict"},
    ):
        html = rd.render_case_detail(bad)
        assert html.startswith("<div class='atpd'>")


def test_no_steps_says_why():
    html = rd.render_case_detail({"case_type": "api", "steps": [], "error": "浏览器启动失败"})
    assert "没有步骤明细" in html
    assert "浏览器启动失败" in html


def test_style_can_be_omitted_for_shared_page():
    """兜底页整页只带一份样式，逐条用例重复注入是白撑体积。"""
    assert "<style>" in rd.render_case_detail(_api_res())
    assert "<style>" not in rd.render_case_detail(_api_res(), with_style=False)
    assert rd.DETAIL_CSS.startswith(".atpd")
    # 类名一律带前缀：这段 HTML 要塞进别人的报告页，不能污染对方的 CSS
    assert all(sel.strip().startswith((".atpd", "@")) for sel in rd.DETAIL_CSS.split("}") if sel.strip())


def test_teardown_shown_only_when_it_ran():
    assert "后置处理" not in rd.render_case_detail(_api_res(teardown={"status": "skipped"}))
    html = rd.render_case_detail(_api_res(teardown={"status": "error", "message": "清理 SQL 失败"}))
    assert "后置处理" in html and "清理 SQL 失败" in html


def test_pre_skipped_is_visible_and_not_painted_red():
    """用例级前置被跳过（未知语言 / 未装 quickjs）时用例状态仍是 passed，所以报告里
    必须有话说——否则「脚本写在那儿、用例绿了、脚本一行没跑」在界面上没有任何痕迹
    （§5.52 的整个理由；执行端写 `res["pre_skipped"]` 的那半没人读就是白写）。
    """
    # 正向对照：不设 pre_skipped 时这句不出现。缺了这条，下面那句"出现了"可能只是
    # 因为模板里无条件写死了一段文案。
    plain = rd.render_case_detail(_api_res(status="passed"))
    assert "前置脚本被跳过" not in plain

    html = rd.render_case_detail(
        _api_res(status="passed", pre_skipped="未安装 quickjs（pip install quickjs），JS 前置脚本暂不可执行")
    )
    assert "前置脚本被跳过" in html
    assert "未安装 quickjs" in html
    # 琥珀提示位而不是 .atpd-err 的红：用例是真通过的，画成红的等于谎报失败
    assert "atpd-note'>前置脚本被跳过" in html
    assert ".atpd-note{" in rd.DETAIL_CSS, "提示位没样式的话在报告里是一行裸文字"
    # 位置跟时序走：前置跑在用例本体之前，提示要在步骤表之前。
    # 这里必须关掉 <style>：DETAIL_CSS 里就有 `.atpd-st{`，带样式渲染时用 "atpd-st"
    # 找位置会命中样式表那一处（在最前面），断言于是恒红。
    bare = rd.render_case_detail(
        _api_res(status="passed", pre_skipped="未安装 quickjs"), with_style=False
    )
    assert bare.index("前置脚本被跳过") < bare.index("<table class='atpd-st'"), "提示排到步骤表后面去了"


def test_screenshot_path_is_absolute_in_runner_artifacts():
    """截图 artifact 的 path 必须是绝对路径：报告要按它读盘做 base64，
    相对路径会跟着进程 CWD 漂（uvicorn 的 CWD 未必是 backend/）。"""
    import inspect

    from app.runner import ui_runner

    src = inspect.getsource(ui_runner._capture_screenshot)
    assert "target.resolve()" in src
    assert os.path.isabs(os.path.abspath("x")) is True
