"""服务器端录制 bridge：一个独立进程里的 headless chromium（CDP 出画面 + 转发输入 + 采集动作）。

必须是独立进程：Windows 上 uvicorn --reload 把全局事件循环策略换成 Selector，Playwright node 驱动起不来
（异常 str() 为空串、无线索）。独立进程可显式换回 Proactor（见 main），且崩了不带走后端。

协议（stdin/stdout，一行一个 JSON）。stdout 只走协议，stderr 落日志 —— 绝不用 print()（Windows 控制台编码会把中文选择器写坏）。
出（bridge → 后端）::

    {"t":"ready","viewport":{"width":..,"height":..},"url":..,"capture":"1"}
    {"t":"frame","seq":N,"data":"<base64 jpeg>","w":W,"h":H}
    {"t":"action","action":"click","locator_kind":"testid","locator_args":{...},"value":""}
    {"t":"action","action":"goto","url":"https://.."}
    {"t":"nav","url":"https://..","switch":true}
    {"t":"warning","message":".."}
    {"t":"error","message":".."}

入（后端 → bridge）::

    {"t":"input","events":[{"type":"mouse","action":"move","x":1,"y":2,"mods":["ctrl"]}, ..]}
    {"t":"idle","on":true}
    {"t":"stop"}

几个必须守住的事实：
- 每帧必须回 Page.screencastFrameAck，不回 chromium 就不发下一帧、画面卡住。
- 画面只发最新一帧，发不出去就丢旧的（emitting 标志）。
- 定位器用 Playwright 引擎校验唯一性（count()==1），而非 querySelectorAll（role=/internal: 只有 Playwright 有），
  校验用的正是落库执行时那同一串（recorder_locators.LocatorSpec.validation）。
- 动作只上报「做了什么 + 定位器候选」，不在这里生成 python 文本（bridge 崩了也能从动作出脚本）。
- stop 要先 flush 最后一次输入再关浏览器，否则最后打的字会丢。
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import threading
from typing import Any, Mapping, Sequence

from app.services.recorder_capture import INIT_SCRIPT, SCRIPT_VERSION
from app.services.recorder_locators import LocatorError, build

# 姿态：与后端 `recorder_script.SUPPORTED_ACTIONS` 同域的子集（页面里能发生的那些）。
_PAGE_ACTIONS = frozenset(
    {"click", "dblclick", "fill", "press", "select_option", "set_checked"}
)

# 不走定位器校验的页面动作：`scroll` 不带元素时是整页滚轮，没有「哪个元素」要校验，
# 直接按 value（"dx,dy"）落定；带元素的滚动则由带候选的普通路径处理。
_NO_LOCATOR_ACTIONS = frozenset({"scroll"})

_MOD_BITS = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}
_BUTTONS = frozenset({"left", "middle", "right"})
_DEFAULT_VIEWPORT = (1280, 720)
_MAX_EVENTS = 64
_MAX_TEXT = 4096
# flush 之后要等一小会儿：binding 是异步送回来的，立刻关浏览器就把最后一条动作丢了。
_FLUSH_GRACE_SECONDS = 0.25

_write_lock = threading.Lock()


def _emit(payload: Mapping[str, Any]) -> None:
    """写一行协议到 stdout（UTF-8 字节 + 立即 flush）。

    `ensure_ascii=False` 是硬要求：中文选择器转成 `\\uXXXX` 之后，
    日志与后端都读不出「用户点的是哪个元素」。
    """
    data = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8") + b"\n"
    with _write_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def _viewport() -> tuple[int, int]:
    """`RECORDER_VIEWPORT`（`1280x720`）→ (宽, 高)。解析不了就回默认，不猜。"""
    raw = (os.environ.get("RECORDER_VIEWPORT") or "").strip().lower()
    if "x" in raw:
        left, _, right = raw.partition("x")
        try:
            width, height = int(left), int(right)
        except ValueError:
            return _DEFAULT_VIEWPORT
        if width > 0 and height > 0:
            return width, height
    return _DEFAULT_VIEWPORT


def _headless() -> bool:
    """`RECORDER_HEADLESS`：默认 headless。设 false 是排障时「看见浏览器」的逃生开关。"""
    raw = (os.environ.get("RECORDER_HEADLESS") or "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


class _Session:
    """一次录制进程内的全部状态（页面、CDP 会话、待发帧、待处理输入）。"""

    def __init__(self, *, width: int, height: int, headless: bool) -> None:
        self.width = width
        self.height = height
        self.headless = headless
        self.page: Any = None
        self.cdp: Any = None
        self.idle = False
        self.emitting = False
        self.seq = 0
        self.last_goto = ""
        self.popup_seq = 0
        self.warned: set[str] = set()
        self.queue: asyncio.Queue[dict] = asyncio.Queue()

    # ---------- 输出 ----------

    def _warn_once(self, key: str, message: str) -> None:
        if key in self.warned:
            return
        self.warned.add(key)
        _emit({"t": "warning", "message": message})

    # ---------- 画面 ----------

    async def _start_screencast(self) -> None:
        if self.cdp is None:
            return
        await self.cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": 70,
                "maxWidth": self.width,
                "maxHeight": self.height,
                "everyNthFrame": 1,
            },
        )

    def on_frame(self, params: Mapping[str, Any]) -> None:
        """CDP 帧事件（同步回调）：一帧一个 task，绝不阻塞 CDP 的连接。"""
        asyncio.get_running_loop().create_task(self._handle_frame(params))

    async def _handle_frame(self, params: Mapping[str, Any]) -> None:
        session_id = params.get("sessionId")
        if self.cdp is not None and session_id is not None:
            try:
                await self.cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
            except Exception:  # noqa: BLE001 — 会话正在关：ack 失败没有补救动作
                pass
        # 空闲（前端没在轮询）或上一帧还没写完：这一帧直接丢，只保留 ack
        if self.idle or self.emitting:
            return
        data = params.get("data")
        if not data:
            return
        self.emitting = True
        try:
            self.seq += 1
            _emit({"t": "frame", "seq": self.seq, "data": data, "w": self.width, "h": self.height})
        finally:
            self.emitting = False

    async def set_idle(self, on: bool) -> None:
        """前端不再轮询时停帧、重新轮询时续帧（省的是编码与带宽，不省浏览器）。"""
        if on == self.idle:
            return
        self.idle = on
        if self.cdp is None:
            return
        try:
            if on:
                await self.cdp.send("Page.stopScreencast")
            else:
                await self._start_screencast()
        except Exception as exc:  # noqa: BLE001 — 画面暂停/恢复失败不该中断录制
            self._warn_once(f"idle:{on}", f"画面暂停/恢复失败：{exc}")

    # ---------- 页面 ----------

    async def attach(self, page: Any) -> None:
        """切到这张页面：重建 CDP 会话并挂上帧回调与导航上报。"""
        self.page = page
        page.on("framenavigated", lambda frame: self._on_navigated(page, frame))
        # 网络响应采集：录制时把页面发出的 XHR/fetch JSON 响应上报给录制面板，
        # 用户可一键「存为接口元素」（URL 匹配 + 方法）。只报元数据，不传 body（省带宽）。
        page.on("response", lambda resp: asyncio.get_running_loop().create_task(self._on_response(resp)))
        try:
            self.cdp = await page.context.new_cdp_session(page)
        except Exception as exc:  # noqa: BLE001 — 没 CDP 就没画面，但动作采集照旧
            self.cdp = None
            self._warn_once("cdp", f"无法建立 CDP 会话，实时画面不可用：{exc}")
            return
        self.cdp.on("Page.screencastFrame", self.on_frame)
        if not self.idle:
            try:
                await self._start_screencast()
            except Exception as exc:  # noqa: BLE001
                self._warn_once("screencast", f"实时画面启动失败：{exc}")

    def _on_navigated(self, page: Any, frame: Any) -> None:
        if self.page is not page or frame is not getattr(page, "main_frame", None):
            return
        url = frame.url
        if not url or url == "about:blank" or url == self.last_goto:
            return
        self.last_goto = url
        _emit({"t": "action", "action": "goto", "url": url})
        _emit({"t": "nav", "url": url, "switch": False})


    async def _on_response(self, resp: Any) -> None:
        """XHR/fetch JSON 响应 → 上报一条 api 事件（url + method + status）给录制面板。

        只报 JSON 类型，去掉静态资源噪音；不读 body（录制面板只需要知道有哪些接口可抓，
        body 由执行时真抓）。任何异常都吞掉——采集失败不该打断录制。
        """
        try:
            ctype = (resp.headers or {}).get("content-type", "")
            if "json" not in ctype.lower():
                return
            url = resp.url or ""
            # 过滤掉自己的截图/帧通道等噪音（about:/data: 不是业务接口）
            if not url.startswith("http"):
                return
            method = (resp.request.method or "").upper()
            _emit(
                {
                    "t": "api",
                    "url": url,
                    "method": method,
                    "status": resp.status,
                }
            )
        except Exception:  # noqa: BLE001 — 采集失败不打断录制
            pass

    def _on_new_page(self, page: Any) -> None:
        """新标签页（`target=_blank` 等）：切过去，并上报一次「换了页面」。"""
        asyncio.get_running_loop().create_task(self._handle_popup(page))

    async def _handle_popup(self, page: Any) -> None:
        # 触发它的那次点击可能还在路上（binding 是异步的）：先让一步，免得顺序反了
        await asyncio.sleep(0)
        self.popup_seq += 1
        _emit({"t": "action", "action": "switch_page"})
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5_000)
        except Exception:  # noqa: BLE001 — 新页面迟迟没加载完也要切过去，不能卡死录制
            pass
        try:
            await self.attach(page)
        except Exception as exc:  # noqa: BLE001
            self._warn_once("popup", f"切换到新标签页失败：{exc}")
        _emit({"t": "nav", "url": page.url, "switch": True})

    # ---------- 动作上报 ----------

    async def on_report(self, source: Any, payload: Any) -> None:
        """页面注入脚本的 binding 回调（`window.__prism_report(...)`）。"""
        if not isinstance(payload, dict):
            return
        kind = payload.get("kind")
        if kind == "warning":
            message = str(payload.get("message") or "").strip()
            if message:
                _emit({"t": "warning", "message": message[:500]})
            return
        if kind != "action":
            return

        action = str(payload.get("action") or "")
        if action in _NO_LOCATOR_ACTIONS:
            # 无定位器动作（整页滚轮）：没有「哪个元素」要校验，直接按 value 落定
            _emit(
                {
                    "t": "action",
                    "action": action,
                    "value": str(payload.get("value") or "")[:_MAX_TEXT],
                }
            )
            return
        if action not in _PAGE_ACTIONS:
            self._warn_once(f"action:{action}", f"页面里发生了录制器不认识的动作 {action!r}")
            return
        picked = await self._pick_locator(payload.get("candidates"))
        if picked is None:
            self._warn_once(
                f"nolocator:{action}",
                f"{action} 动作找不到唯一可用的定位器，这一步没有进录制结果",
            )
            return
        kind_name, args = picked
        _emit(
            {
                "t": "action",
                "action": action,
                "locator_kind": kind_name,
                "locator_args": args,
                "value": str(payload.get("value") or "")[:_MAX_TEXT],
            }
        )

    async def _pick_locator(self, candidates: Any) -> tuple[str, dict] | None:
        """按候选顺序取第一个「引擎里唯一」的定位器；一个都不唯一就返回 None。

        校验用的是落库后执行时同一串（`LocatorSpec.validation`），所以这里通过 =
        将来执行时那条定位器真的指向同一个元素。
        """
        if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
            return None
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            name = str(candidate.get("kind") or "")
            args = {key: value for key, value in candidate.items() if key != "kind"}
            try:
                spec = build(name, args)
            except LocatorError as exc:
                self._warn_once(f"badlocator:{name}", f"定位器候选不合法（{name}）：{exc}")
                continue
            if self.page is None:
                return None
            try:
                count = await self.page.locator(spec.validation).count()
            except Exception as exc:  # noqa: BLE001 — 引擎不认这一串就试下一个候选
                self._warn_once(f"selector:{spec.validation}", f"定位器校验失败：{spec.validation}（{exc}）")
                continue
            if count == 1:
                return name, args
        return None

    # ---------- 输入 ----------

    @staticmethod
    def _modifiers(raw: Any) -> int:
        bits = 0
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for name in raw:
                bits |= _MOD_BITS.get(str(name).lower(), 0)
        return bits

    @staticmethod
    def _number(event: Mapping[str, Any], key: str) -> float:
        value = event.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        return float(value)

    async def _dispatch_mouse(self, event: Mapping[str, Any]) -> None:
        action = str(event.get("action") or "move")
        button = str(event.get("button") or "left").lower()
        if button not in _BUTTONS:
            button = "left"
        click_count = event.get("clickCount")
        click_count = int(click_count) if isinstance(click_count, int) and not isinstance(click_count, bool) else 1
        common = {
            "x": self._number(event, "x"),
            "y": self._number(event, "y"),
            "modifiers": self._modifiers(event.get("mods")),
        }
        if action == "wheel":
            await self.cdp.send(
                "Input.dispatchMouseEvent",
                {**common, "type": "mouseWheel", "deltaX": self._number(event, "dx"), "deltaY": self._number(event, "dy")},
            )
            return
        if action in {"down", "up"}:
            await self.cdp.send(
                "Input.dispatchMouseEvent",
                {
                    **common,
                    "type": "mousePressed" if action == "down" else "mouseReleased",
                    "button": button,
                    "clickCount": max(1, click_count),
                },
            )
            return
        await self.cdp.send("Input.dispatchMouseEvent", {**common, "type": "mouseMoved", "button": "none"})

    async def _dispatch_key(self, event: Mapping[str, Any]) -> None:
        action = str(event.get("action") or "down")
        text = str(event.get("text") or "")[:_MAX_TEXT]
        payload: dict[str, Any] = {
            "type": "char" if action == "char" else ("keyUp" if action == "up" else "keyDown"),
            "modifiers": self._modifiers(event.get("mods")),
        }
        for source, target in (("key", "key"), ("code", "code"), ("vk", "windowsVirtualKeyCode")):
            value = event.get(source)
            if isinstance(value, int) and not isinstance(value, bool):
                payload[target] = value
            elif isinstance(value, str) and value:
                payload[target] = value[:64]
        if text and action != "up":
            payload["text"] = text
        await self.cdp.send("Input.dispatchKeyEvent", payload)

    async def dispatch(self, events: Any) -> None:
        """一批前端输入事件 → CDP。单条失败只记 warning，不打断整批（长按拖拽不该整体失效）。"""
        if self.cdp is None or not isinstance(events, list):
            return
        for event in events[:_MAX_EVENTS]:
            if not isinstance(event, dict):
                continue
            try:
                kind = str(event.get("type") or "")
                if kind == "mouse":
                    await self._dispatch_mouse(event)
                elif kind == "key":
                    await self._dispatch_key(event)
                elif kind == "text":
                    text = str(event.get("text") or "")[:_MAX_TEXT]
                    if text:
                        await self.cdp.send("Input.insertText", {"text": text})
            except Exception as exc:  # noqa: BLE001
                self._warn_once(f"input:{kind}", f"输入转发失败（{kind}）：{exc}")

    # ---------- 主循环 ----------

    def pump_stdin(self) -> None:
        """stdin 用**阻塞读 + 线程**：Windows 上 Proactor 循环不支持 connect_read_pipe 那套。

        读的是 `os.read` 而不是 `sys.stdin.buffer.readline()`：进程退出时这个线程还堵在
        管道上，而 `BufferedReader` 在读期间握着它自己的锁，解释器 finalize 时会直接
        `Fatal Python error: _enter_buffered_busy` 把退出码改坏（日志里看着像录制崩了，
        其实只是收尾）。`os.read` 不碰那把锁，退出时最多丢掉一个后台线程。
        """

        def dispatch(raw: bytes) -> None:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                return
            try:
                message = json.loads(line)
            except ValueError:
                _emit({"t": "warning", "message": "录制指令不是合法 JSON，已忽略"})
                return
            if isinstance(message, dict):
                loop.call_soon_threadsafe(self.queue.put_nowait, message)

        def reader() -> None:
            fd = sys.stdin.fileno()
            pending = b""
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except (OSError, ValueError):
                    break
                if not chunk:
                    break
                pending += chunk
                while b"\n" in pending:
                    raw, _, pending = pending.partition(b"\n")
                    dispatch(raw)
            if pending.strip():
                dispatch(pending)
            # 管道关了（后端进程没了）等同于停止：不能让浏览器留在这儿
            loop.call_soon_threadsafe(self.queue.put_nowait, {"t": "stop"})

        loop = asyncio.get_running_loop()
        threading.Thread(target=reader, name="recorder-stdin", daemon=True).start()

    async def run(self) -> None:
        self.pump_stdin()
        while True:
            message = await self.queue.get()
            kind = str(message.get("t") or "")
            if kind == "stop":
                return
            if kind == "idle":
                await self.set_idle(bool(message.get("on")))
                continue
            if kind == "input":
                await self.dispatch(message.get("events"))
                continue
            _emit({"t": "warning", "message": f"未知的录制指令 {kind!r}"})

    async def shutdown(self) -> None:
        """收尾：先把页面里没落定的动作 flush 出来，再断 CDP。"""
        page = self.page
        if page is not None:
            try:
                await page.evaluate("() => { if (window.__prismFlush) window.__prismFlush(); }")
                await asyncio.sleep(_FLUSH_GRACE_SECONDS)
            except Exception:  # noqa: BLE001 — 页面已经被关掉了就算了
                pass
        if self.cdp is not None:
            try:
                await self.cdp.send("Page.stopScreencast")
            except Exception:  # noqa: BLE001
                pass
            self.cdp = None


async def _run(url: str) -> int:
    from playwright.async_api import async_playwright

    width, height = _viewport()
    headless = _headless()
    session = _Session(width=width, height=height, headless=headless)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        try:
            context = await browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
            )
            await context.expose_binding("__prism_report", session.on_report)
            await context.add_init_script(INIT_SCRIPT)
            context.on("page", session._on_new_page)

            page = await context.new_page()
            await session.attach(page)
            await page.goto(url, wait_until="domcontentloaded")

            _emit(
                {
                    "t": "ready",
                    "viewport": {"width": width, "height": height},
                    "url": page.url,
                    "headless": headless,
                    "capture": SCRIPT_VERSION,
                    "chromium": browser.version,
                }
            )
            await session.run()
        finally:
            await session.shutdown()
            await browser.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    """入口：`python -m app.runner.recorder_bridge <url>`。"""
    args = list(sys.argv[1:] if argv is None else argv)
    url = args[0] if args else "about:blank"

    if sys.platform == "win32":
        # 必须显式换回 Proactor：父进程（uvicorn --reload）可能把全局策略留成了 Selector，
        # 那种循环上 Playwright 的 node 驱动起不来，且异常 str() 是空串（见模块 docstring）。
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    def _terminate(_signum: int, _frame: Any) -> None:
        # POSIX 下后端按进程组发 SIGTERM：退出码给 0，浏览器由 finally 关，
        # 否则 chromium 会变成孤儿一直占内存。
        raise SystemExit(0)

    for name in ("SIGTERM", "SIGINT"):
        handler = getattr(signal, name, None)
        if handler is not None:
            try:
                signal.signal(handler, _terminate)
            except (ValueError, OSError):  # 非主线程 / 平台不支持
                pass

    try:
        return asyncio.run(_run(url))
    except SystemExit as exc:
        return int(exc.code or 0)
    except BaseException as exc:  # noqa: BLE001 — 起不来必须让后端看见原因，而不是静默退出
        _emit({"t": "error", "message": f"{type(exc).__name__}: {exc}"})
        import traceback

        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
