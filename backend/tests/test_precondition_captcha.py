"""前置脚本沙箱的**注入能力**：`uuid4()` 与 `captcha_ocr(url)`（§5.53）。

这批断言分两类，混在一起会看不清哪条在守什么：

1. **闸门类**（不需要装 ddddocr 就能跑）——协议白名单、主机白名单、非 200、空响应，
   以及最要紧的一条：错误话术里**不许出现响应正文**。四条闸都刻意排在
   `import ddddocr` 之前，所以没装包的机器上它们照样有效，而不是变成一堆 skip。
2. **回归类**——`import` / `open` / `__import__` 必须仍然被屏蔽。注入两个函数名
   不等于放开沙箱，这条一松，脚本库编辑权就等于任意文件读写
   （同 `test_script_debug.py::test_debug_path_keeps_the_restricted_builtins`）。

真识别那一支（`test_captcha_ocr_reads_a_real_image`）**不断言认得对不对**：识别率是
探针脚本 `backend/scripts/probe_captcha_ocr.py` 的活，塞进单测只会做出一条随模型版本
飘红的断言。它守的是"整条链路通"：起本机 HTTP → 取字节 → 进 ddddocr → 回字符串。
"""
from __future__ import annotations

import contextlib
import http.server
import socketserver
import threading

import pytest

pytestmark = pytest.mark.real_machine

import app.runner.precondition as pre_mod


# ---------------------------------------------------------------- 本机回声服务
class _Base(http.server.BaseHTTPRequestHandler):
    payload = b""
    status = 200
    ctype = "image/png"

    def do_GET(self):  # noqa: N802
        self.send_response(self.status)
        self.send_header("Content-Type", self.ctype)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        if self.payload:
            self.wfile.write(self.payload)

    def log_message(self, *args):  # 别把 pytest 输出洗成访问日志
        pass


@contextlib.contextmanager
def serve(payload: bytes = b"", status: int = 200):
    """起一个一次性 HTTP 服务，端口交给内核挑（0），返回可直接 GET 的 URL。"""

    class Handler(_Base):
        pass

    Handler.payload = payload
    Handler.status = status
    srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/captcha"
    finally:
        srv.shutdown()
        srv.server_close()


def run(script: str, variables: dict | None = None) -> dict:
    return pre_mod.run_pre_python(script, dict(variables or {}))


@pytest.fixture(autouse=True)
def _clean_allowlist(monkeypatch):
    """默认清空白名单：跑测试的机器上如果全局配过这一项，闸门类断言会被它带偏。"""
    monkeypatch.delenv("PRE_SCRIPT_HTTP_ALLOWLIST", raising=False)


# ==================== 1. uuid4：脚本自己造不出来，只能靠注入 ====================
def test_uuid4_is_injected_and_gives_distinct_values():
    res = run("set_var('a', uuid4())\nset_var('b', uuid4())")

    assert res["ok"] is True, res
    a, b = res["variables"]["a"], res["variables"]["b"]
    assert len(a) == 36 and a.count("-") == 4, f"不像 uuid4：{a!r}"
    assert a != b, "两次 uuid4() 拿到同一个值，登录侧的 uuid 就会与图不匹配"


def test_uuid_module_itself_is_still_out_of_reach():
    """注入的是**函数**，不是 import 权限——脚本自己 import uuid 仍然应该失败。"""
    res = run("import uuid\nset_var('u', str(uuid.uuid4()))")

    assert res["ok"] is False, "沙箱把 import 放开了，这不是本轮意图"
    assert "__import__" in (res["error"] or ""), res["error"]


# ==================== 2. 出网两道闸 ====================
def test_non_http_scheme_is_refused():
    """file:// 能把本地文件塞进 OCR——等于拿识别结果当文件读取器。"""
    res = run("set_var('c', captcha_ocr('file:///c:/windows/win.ini'))")

    assert res["ok"] is False, res
    assert "只支持 http/https" in (res["error"] or ""), res["error"]


def test_allowlist_blocks_a_host_that_is_not_listed(monkeypatch):
    monkeypatch.setenv("PRE_SCRIPT_HTTP_ALLOWLIST", "127.0.0.1,localhost")
    res = run("set_var('c', captcha_ocr('http://118.31.53.69:8081/api/x'))")

    assert res["ok"] is False, res
    assert "不在白名单内" in (res["error"] or ""), res["error"]
    # 报错要把当前白名单说出来，否则改配置的人不知道该往哪儿加
    assert "PRE_SCRIPT_HTTP_ALLOWLIST" in res["error"]


def test_allowlist_lets_a_listed_host_through(monkeypatch):
    """白名单命中后就不该再被闸门挡下——挡下的话是白名单匹配写错了（比如带端口没兼容）。"""
    monkeypatch.setenv("PRE_SCRIPT_HTTP_ALLOWLIST", "127.0.0.1")
    with serve(payload=b"") as url:
        res = run(f"set_var('c', captcha_ocr({url!r}))")

    assert res["ok"] is False  # 空图，照样失败
    assert "不在白名单内" not in (res["error"] or ""), res["error"]


# ==================== 3. 响应本身不对劲的两种形态 ====================
def test_non_200_says_the_status_and_does_not_echo_the_body():
    """错误话术带上响应正文，这个函数就成了内网响应回显口。"""
    secret = b"INTERNAL-SECRET-MARKER-8f21"
    with serve(payload=secret, status=404) as url:
        res = run(f"set_var('c', captcha_ocr({url!r}))")

    assert res["ok"] is False, res
    assert "HTTP 404" in (res["error"] or ""), res["error"]
    assert "SECRET" not in res["error"], f"响应正文漏进了错误话术：{res['error']}"


def test_empty_body_is_called_out_as_not_an_image():
    """0 字节要在进 OCR 之前就判掉，否则报出来的是 ddddocr 的内部异常，指不到真因。"""
    with serve(payload=b"") as url:
        res = run(f"set_var('c', captcha_ocr({url!r}))")

    assert res["ok"] is False, res
    assert "空的" in (res["error"] or ""), res["error"]


# ==================== 4. 回归：注入不等于放开沙箱 ====================
@pytest.mark.parametrize(
    "evil",
    ["open('x','w')", "__import__('os').system('echo hi')", "eval('1+1')", "import os"],
)
def test_dangerous_builtins_stay_blocked(evil):
    res = run(evil)

    assert res["ok"] is False, f"{evil} 竟然跑通了：{res}"


# ==================== 5. 真识别（要装 ddddocr） ====================
def _has(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _has("ddddocr"), reason="未安装 ddddocr（见 requirements 里的镜像装法）")
@pytest.mark.skipif(not _has("PIL"), reason="未安装 Pillow（随 ddddocr 一起来）")
def test_captcha_ocr_reads_a_real_image():
    """整条链路通不通：起服务 → 取字节 → ddddocr → 回字符串。

    **不**断言认得对不对：那是识别率，交给 probe_captcha_ocr.py，
    钉在单测里只会随模型版本飘红。
    """
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (120, 44), "white")
    ImageDraw.Draw(img).text((12, 14), "3721", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    with serve(payload=buf.getvalue()) as url:
        res = run(f"set_var('code', captcha_ocr({url!r}))")

    assert res["ok"] is True, res
    assert isinstance(res["variables"]["code"], str), res["variables"]


@pytest.mark.skipif(not _has("ddddocr"), reason="未安装 ddddocr（见 requirements 里的镜像装法）")
@pytest.mark.skipif(not _has("PIL"), reason="未安装 Pillow（随 ddddocr 一起来）")
def test_charset_whitelist_rejects_out_of_range_recognition():
    """识别结果出了白名单就当「没认出来」，回空串交给调用方重取。

    拿一个**故意只允许数字**的白名单去识别一张字母图：无论模型认成什么，
    只要带字母就必然出界 → 空串。不抛异常，因为「认错」不是错误是要重来；
    真正的重试循环在用户脚本里（长度不对就换图）。
    """
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (120, 44), "white")
    ImageDraw.Draw(img).text((12, 14), "abcd", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    with serve(payload=buf.getvalue()) as url:
        res = run(f"set_var('code', captcha_ocr({url!r}, charset='0123456789'))")

    assert res["ok"] is True, res
    assert res["variables"]["code"] == "", res["variables"]
    assert "丢弃重取" in (res.get("output") or ""), res.get("output")


@pytest.mark.skipif(not _has("ddddocr"), reason="未安装 ddddocr（见 requirements 里的镜像装法）")
@pytest.mark.skipif(not _has("PIL"), reason="未安装 Pillow（随 ddddocr 一起来）")
def test_charset_whitelist_lets_in_range_recognition_through():
    """白名单覆盖得住时不能误伤；不传 charset 时逐字节保持旧行为。"""
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (120, 44), "white")
    ImageDraw.Draw(img).text((12, 14), "3721", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png = buf.getvalue()

    with serve(payload=png) as url:
        # 白名单 = 模型能认出的全部小写字母+数字：无论认成哪个都在界内
        wide = run(f"set_var('c', captcha_ocr({url!r}, charset='0123456789abcdefghijklmnopqrstuvwxyz'))")
    with serve(payload=png) as url:
        plain = run(f"set_var('c', captcha_ocr({url!r}))")

    assert wide["ok"] is True and plain["ok"] is True, (wide, plain)
    # 同一张图、同一个引擎：白名单覆盖得住就不应该改变结果
    assert wide["variables"]["c"] == plain["variables"]["c"], (wide, plain)


@pytest.mark.skipif(_has("ddddocr"), reason="本机装了 ddddocr，这条只在没装的机器上有意义")
def test_missing_ddddocr_says_so_instead_of_pretending_to_fail_recognition():
    """没装包时的话术必须点名 ddddocr（探测式，同 quickjs 那条）。"""
    with serve(payload=b"\x89PNG\r\n\x1a\n-not-a-real-image") as url:
        res = run(f"set_var('c', captcha_ocr({url!r}))")

    assert res["ok"] is False, res
    assert "ddddocr" in (res["error"] or ""), res["error"]
