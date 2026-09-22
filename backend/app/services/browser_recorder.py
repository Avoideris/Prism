"""服务器端录制会话管理：一个会话 = 一个 `app.runner.recorder_bridge` 子进程。

后端只做四件事：起进程、把 bridge 说的话记进内存、把前端的输入转给 bridge、收尾时把
动作序列交给纯函数生成脚本。浏览器怎么动是 bridge 的事（见 `app/runner/recorder_bridge.py`）。

## 沿用下来的几条硬教训（都是踩过的）

0. **子进程输出不能丢进 DEVNULL**。起不来（浏览器没装、参数不支持、缺动态库）时唯一的线索
   就是它的 stderr，丢掉它就变成「接口回『已打开』、前端一直转『正在录制』、而进程两秒前就退了」。
   所以 stderr 落 `%TEMP%/prism-recordings/recording-<id>.log`，启动失败时把**日志尾巴**带回给调用方。
   stdout 是协议通道，不落日志。
1. **日志不能落在被 `--reload` 监视的源码树里**：写一个 `*.py` 就热重启，会话连同子进程句柄
   一起消失。所以一律写系统临时目录。
2. **收尾要杀整棵进程树**：bridge 是 python 外壳，真正开浏览器的是它的子进程（node driver
   与 chrome）。只杀外壳会留下孤儿 chromium 一直占内存 —— 统一走 `app.core.process_tree.kill_tree`。
3. **`start` 不能只看「进程还在」**：`ready` 事件才是真的开好了。进程退出要立刻失败（带日志
   尾巴），进程活着但迟迟不 ready 则是超时 —— 两者都不许回复「已打开」。

## 为什么不在这里等 HTTP 请求来驱动画面

画面靠前端轮询 `latest_frame` 取。没人轮询时（用户切走了标签页）会话会发
`{"t":"idle","on":true}` 把 CDP 出帧停掉，重新有人轮询再恢复：省的是编码与带宽，浏览器照旧开着。
"""
from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock
from typing import IO, Any

from app.config import settings
from app.core import process_tree
from app.core.child_env import build_child_env
from app.services.codegen_parser import parse_codegen_script
from app.services.recorder_locators import LocatorError
from app.services.recorder_script import Action, action_from_payload, render_script, unsupported_notes

# 等 bridge 报 `ready` 的上限。**不是**「2 秒没 ready 就失败」：chromium 冷启动 + 首次导航在慢
# 机器上可能超过 2 秒，而这段时间里进程是活的、日志也没有任何错误 —— 把它判死等于用户第一次点
# 录制就失败。进程**退出**才是立即失败（见 `start`）。
STARTUP_PROBE_SECONDS = 8.0
_STARTUP_POLL_SECONDS = 0.1
# `stop` 等 bridge 自己收尾（它要先把页面里没落定的输入 flush 出来）的上限，超时就杀树。
_STOP_GRACE_SECONDS = 8.0
# 多久没人取帧就当「没人在看」：前端轮询间隔是 100~150ms，1.5 秒足够宽容。
_IDLE_AFTER_SECONDS = 1.5
_JANITOR_INTERVAL_SECONDS = 0.5
_ERROR_TAIL_CHARS = 600
_MAX_OUTBOX = 64
_MAX_WARNINGS = 20
# 新标签页事件与「触发它的那次点击」之间只隔几十毫秒；超过这个窗口就不敢认领了
_POPUP_MERGE_SECONDS = 1.5
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


class RecorderStartError(RuntimeError):
    """录制进程起来了又立刻退出 / 迟迟不就绪 —— 带上退出码与日志尾巴。

    别让调用方只看到「已打开」：那正是这个类存在的理由（见模块 docstring 第 0 条）。
    """

    def __init__(self, exit_code: int | None, detail: str) -> None:
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(detail)


class RecorderLimitError(RuntimeError):
    """并发录制场次到顶（`RECORDER_MAX_SESSIONS`）。调用方该回一个「先停一场」的 4xx。"""


@dataclass
class Session:
    """一场录制的全部状态（进程、已收动作、最新一帧）。"""

    id: str
    project_id: int
    name: str
    url: str
    started_at: float
    status: str = "starting"  # starting | ready | stopped | error
    error: str = ""
    actions: list[Action] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    frame_seq: int = 0
    viewport: dict[str, int] = field(default_factory=dict)
    current_url: str = ""
    capture_version: str = ""
    finished_at: float = 0.0
    process: subprocess.Popen | None = field(default=None, repr=False)
    log_path: Path | None = None
    log_handle: IO[bytes] | None = field(default=None, repr=False)
    lock: Lock = field(default_factory=Lock, repr=False)
    ready: Event = field(default_factory=Event, repr=False)
    reader_done: Event = field(default_factory=Event, repr=False)
    outbox: Queue = field(default_factory=lambda: Queue(maxsize=_MAX_OUTBOX), repr=False)
    frame_bytes: bytes = field(default=b"", repr=False)
    last_poll_at: float = 0.0
    last_action_at: float = 0.0
    idle: bool = False
    dropped_inputs: int = 0

    @property
    def alive(self) -> bool:
        return self.status in {"starting", "ready"}


_sessions: dict[str, Session] = {}
_lock = Lock()
_janitor: threading.Thread | None = None


def _sessions_dir() -> Path:
    """会话日志目录：系统临时目录的**绝对**路径，绝不落在被 --reload 监视的源码树里。"""
    return Path(tempfile.gettempdir(), "prism-recordings").resolve()


def read_log_tail(path: Path | None, limit: int = _ERROR_TAIL_CHARS) -> str:
    """日志尾巴：够看清报错，又不至于把整页 node 栈塞进弹窗。"""
    if path is None or not path.is_file():
        return ""
    try:
        text = io.open(path, encoding="utf-8", errors="replace").read().strip()
    except OSError:
        return ""
    return text[-limit:] if len(text) > limit else text


# ==================== 子进程 ====================


def _child_env() -> dict[str, str]:
    """子进程环境。

    `inherit_system=True`：bridge 是**我们自己的代码**，要的却是完整环境（浏览器驱动路径、
    系统 DLL 搜索路径），逐项甄别的收益远小于弄坏它的风险（与旧的 codegen 同一取舍）。
    另外两个变量是硬要求：`PYTHONIOENCODING` 保证 bridge 的中文选择器不被控制台编码写坏，
    `PYTHONUNBUFFERED` 保证 `ready` 立刻到达（否则管道里攒着，探活必然超时）。
    """
    env = build_child_env(inherit_system=True)
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "RECORDER_HEADLESS": "1" if settings.RECORDER_HEADLESS else "0",
            "RECORDER_VIEWPORT": settings.RECORDER_VIEWPORT,
        }
    )
    return env


def _end_writer(session: Session) -> None:
    """给写线程一个哨兵让它退出（队列满就丢最旧的腾位，绝不阻塞收尾路径）。"""
    try:
        session.outbox.put_nowait(None)
        return
    except Full:
        pass
    try:
        session.outbox.get_nowait()
        session.outbox.put_nowait(None)
    except (Full, Empty):  # pragma: no cover — 只有并发挤爆时才可能走到
        pass


def _writer_loop(session: Session) -> None:
    """把 outbox 里的协议消息写给 bridge。

    单独一个线程是为了让 API 线程永不阻塞在管道写上：管道满了（bridge 卡住）时 API 不该陪着卡。
    """
    stream = session.process.stdin if session.process else None
    if stream is None:
        return
    while True:
        message = session.outbox.get()
        if message is None:
            break
        try:
            stream.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            stream.flush()
        except (OSError, ValueError):
            # 管道断了：进程已经不可用，再写也没有意义（收尾由 reader 负责）
            break


def _push(session: Session, message: dict[str, Any]) -> bool:
    """投递一条协议消息。队列满时丢**最旧**的一条：画面/输入都只关心最新状态。"""
    try:
        session.outbox.put_nowait(message)
        return True
    except Full:
        try:
            session.outbox.get_nowait()
        except Empty:
            pass
        try:
            session.outbox.put_nowait(message)
        except Full:  # pragma: no cover — 只有并发挤爆时才可能走到
            return False
        return True


def _warn(session: Session, message: str) -> None:
    """记一条给用户看的告警（去重、限量）：录制过程里的问题不该只留在日志里。"""
    text = (message or "").strip()
    if not text:
        return
    with session.lock:
        if text in session.warnings:
            return
        session.warnings.append(text)
        del session.warnings[:-_MAX_WARNINGS]


def _handle_message(session: Session, message: dict[str, Any]) -> None:
    kind = str(message.get("t") or "")
    if kind == "frame":
        data = message.get("data")
        if not isinstance(data, str) or not data:
            return
        try:
            frame = base64.b64decode(data, validate=False)
        except (ValueError, TypeError):  # pragma: no cover — CDP 给的一定是合法 base64
            return
        seq = message.get("seq")
        with session.lock:
            session.frame_bytes = frame
            session.frame_seq = int(seq) if isinstance(seq, int) else session.frame_seq + 1
        return

    if kind == "ready":
        viewport = message.get("viewport")
        with session.lock:
            if session.status == "starting":
                session.status = "ready"
            if isinstance(viewport, dict):
                session.viewport = {
                    "width": int(viewport.get("width") or 0),
                    "height": int(viewport.get("height") or 0),
                }
            session.capture_version = str(message.get("capture") or "")
            session.current_url = str(message.get("url") or session.url)
        session.ready.set()
        return

    if kind == "action":
        _handle_action(session, message)
        return

    if kind == "nav":
        url = str(message.get("url") or "")
        if url:
            with session.lock:
                session.current_url = url
        return

    if kind == "warning":
        _warn(session, str(message.get("message") or ""))
        return

    if kind == "error":
        detail = str(message.get("message") or "").strip() or "录制进程内部错误"
        with session.lock:
            session.status = "error"
            session.error = detail
        session.ready.set()  # 起进程时若正等着 ready，别让它等到超时


def _handle_action(session: Session, message: dict[str, Any]) -> None:
    action = str(message.get("action") or "")
    now = time.time()

    if action == "switch_page":
        # bridge 报的「换了页面」通常是刚才那次点击打开了新标签页。认领到那次点击上：脚本里用
        # `with page.expect_popup()` 包住它 —— 这是 parser 唯一能翻出「切换到新页面」步骤的形态；
        # 认领不了才当作独立动作（渲染成注释 + 一条 warning），绝不静默丢掉。
        with session.lock:
            previous = session.actions[-1] if session.actions else None
            if (
                previous is not None
                and previous.action in {"click", "dblclick"}
                and now - session.last_action_at <= _POPUP_MERGE_SECONDS
            ):
                previous.popup_after = True
                return
            session.actions.append(Action("switch_page"))
            session.last_action_at = now
        return

    try:
        parsed = action_from_payload(message)
    except LocatorError as exc:
        _warn(session, f"录制到一步无法记录的动作：{exc}")
        return

    with session.lock:
        if parsed.action == "goto" and session.actions:
            previous = session.actions[-1]
            if previous.action == "goto" and previous.url == parsed.url:
                return  # 同一地址的重复导航（hash 变化、刷新）不重复记步骤
        session.actions.append(parsed)
        session.last_action_at = now


def _close_log(session: Session) -> None:
    handle = session.log_handle
    if handle is not None:
        try:
            handle.close()
        finally:
            session.log_handle = None


def _finish(session: Session, exit_code: int | None) -> None:
    """进程结束后的收口：状态、错误文案、句柄、写线程。"""
    with session.lock:
        if session.status in {"starting", "ready"}:
            session.status = "error" if exit_code else "stopped"
        if session.status == "error" and not session.error:
            session.error = read_log_tail(session.log_path) or f"录制进程已退出（退出码 {exit_code}）"
        session.finished_at = time.time()
    _end_writer(session)
    _close_log(session)
    session.ready.set()
    session.reader_done.set()


def _reader_loop(session: Session) -> None:
    """读 bridge 的协议输出。阻塞读 + 线程：Windows 的 Proactor 循环没法子进程 `readline`。"""
    stream = session.process.stdout if session.process else None
    exit_code: int | None = None
    if stream is not None:
        while True:
            try:
                raw = stream.readline()
            except (OSError, ValueError):
                break
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                _warn(session, "录制进程输出了无法解析的一行（已忽略）")
                continue
            if isinstance(message, dict):
                try:
                    _handle_message(session, message)
                except Exception as exc:  # noqa: BLE001 — 单条消息坏掉不该杀死整场录制
                    _warn(session, f"处理录制进程消息失败：{exc}")
    if session.process is not None:
        try:
            exit_code = session.process.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            exit_code = None
    _finish(session, exit_code)


def _close_session(session: Session) -> None:
    """把一场会话彻底收掉：先请它自己退，退不掉就杀整棵树。幂等。"""
    process = session.process
    if process is not None and process.poll() is None:
        _push(session, {"t": "stop"})
        try:
            process.wait(timeout=_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            process_tree.kill_tree(process)
        session.reader_done.wait(timeout=2.0)
    _end_writer(session)
    _close_log(session)


# ==================== 后台维护 ====================


def _janitor_loop() -> None:
    """一个常驻线程干两件事：没人看时暂停出帧；清扫过期会话。"""
    while True:
        time.sleep(_JANITOR_INTERVAL_SECONDS)
        try:
            now = time.time()
            with _lock:
                sessions = list(_sessions.values())
            for session in sessions:
                if session.status == "ready":
                    want_idle = now - (session.last_poll_at or session.started_at) > _IDLE_AFTER_SECONDS
                    if want_idle != session.idle:
                        session.idle = want_idle
                        _push(session, {"t": "idle", "on": want_idle})
            _sweep(now)
        except Exception:  # noqa: BLE001 — 维护线程不该因为一次异常就死掉
            continue


def _ensure_janitor() -> None:
    global _janitor
    with _lock:
        if _janitor is None or not _janitor.is_alive():
            _janitor = threading.Thread(target=_janitor_loop, name="recorder-janitor", daemon=True)
            _janitor.start()


def _sweep(now: float | None = None) -> None:
    """清掉过了保留期的已结束会话，免得 `_sessions` 无限长。"""
    ttl = max(60, int(settings.RECORDER_SESSION_TTL))
    now = time.time() if now is None else now
    with _lock:
        expired = [
            _sessions.pop(session.id)
            for session in list(_sessions.values())
            if not session.alive and now - (session.finished_at or session.started_at) > ttl
        ]
    for session in expired:
        _close_session(session)


# ==================== 对外接口 ====================


def start(project_id: int, name: str, url: str) -> Session:
    """起一场录制会话，等它报 `ready` 才算成功。"""
    _ensure_janitor()
    _sweep()
    limit = max(1, int(settings.RECORDER_MAX_SESSIONS))
    with _lock:
        live = sum(1 for session in _sessions.values() if session.alive)
    if live >= limit:
        raise RecorderLimitError(f"同时最多 {limit} 场录制，请先停止正在进行的录制")

    session_id = uuid.uuid4().hex
    out_dir = _sessions_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"recording-{session_id}.log"
    log_handle = io.open(log_path, "wb")
    log_handle.write(f"$ {sys.executable} -m app.runner.recorder_bridge {url}\n".encode("utf-8"))
    log_handle.write(
        (
            f"$ RECORDER_VIEWPORT={settings.RECORDER_VIEWPORT} "
            f"RECORDER_HEADLESS={settings.RECORDER_HEADLESS}\n"
        ).encode("utf-8")
    )
    log_handle.flush()

    command = [sys.executable, "-m", "app.runner.recorder_bridge", url]
    try:
        process = subprocess.Popen(
            command,
            # cwd 必须是后端包根：`-m app.runner.recorder_bridge` 靠它解析
            cwd=str(_BACKEND_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log_handle,
            env=_child_env(),
            **process_tree.spawn_kwargs(creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)),
        )
    except OSError:
        log_handle.close()
        raise

    session = Session(
        id=session_id,
        project_id=project_id,
        name=name,
        url=url,
        started_at=time.time(),
        log_path=log_path,
        log_handle=log_handle,
        process=process,
    )
    with _lock:
        _sessions[session_id] = session

    threading.Thread(
        target=_reader_loop, args=(session,), name=f"recorder-read-{session_id[:6]}", daemon=True
    ).start()
    threading.Thread(
        target=_writer_loop, args=(session,), name=f"recorder-write-{session_id[:6]}", daemon=True
    ).start()

    deadline = time.time() + STARTUP_PROBE_SECONDS
    while time.time() < deadline:
        if session.ready.wait(timeout=_STARTUP_POLL_SECONDS):
            break
        if process.poll() is not None:
            break
    if session.status != "ready":
        exit_code = process.poll()
        detail = session.error or "录制进程未在预期时间内就绪"
        tail = read_log_tail(log_path)
        _close_session(session)
        with _lock:
            _sessions.pop(session_id, None)
        raise RecorderStartError(exit_code, f"{detail}\n{tail}".strip() if tail else detail)
    return session


def get(session_id: str) -> Session | None:
    with _lock:
        return _sessions.get(session_id)


def latest_frame(session_id: str, since: int = 0) -> tuple[int, bytes] | None:
    """取最新一帧。`None` = 没有更新的帧（调用方回 204）。

    顺带记一次「有人在看」：会话空闲判定全靠它（见模块 docstring）。
    """
    session = get(session_id)
    if session is None:
        return None
    with session.lock:
        session.last_poll_at = time.time()
        if session.frame_seq <= max(0, int(since)) or not session.frame_bytes:
            return None
        return session.frame_seq, session.frame_bytes


def submit_input(session_id: str, events: list[dict[str, Any]]) -> int:
    """把一批前端输入事件转给 bridge；返回**收下的事件数**（0 = 会话不在录制中）。"""
    session = get(session_id)
    if session is None or not session.alive or not events:
        return 0
    accepted = [event for event in events if isinstance(event, dict)]
    if not accepted:
        return 0
    if not _push(session, {"t": "input", "events": accepted}):
        with session.lock:
            session.dropped_inputs += len(accepted)
        return 0
    return len(accepted)


def _steps(session: Session) -> list[dict[str, str]]:
    """当前动作 → 真实步骤（渲染 + 解析）。

    为什么不直接照动作拼标题：连续输入合并、新标签页包装这些规则只写在 `render_script` 里，
    面板上看到的步骤必须与「停止后落库的那些步骤」**逐条相同** —— 各算一遍迟早对不上。
    解析是纯函数、没有 IO，几十步的开销可以忽略。
    """
    with session.lock:
        actions = list(session.actions)
    parsed = parse_codegen_script(render_script(session.name, actions))
    return [
        {
            "action": step.action,
            "value": step.value,
            "title": step.title,
            "element": step.locator.name if step.locator is not None else "",
        }
        for step in parsed.steps
    ]


def info(session_id: str, since: int = 0) -> dict[str, Any] | None:
    """会话快照。`since` 是调用方已经拿到的步骤数，只回增量（游标只增不减）。"""
    session = get(session_id)
    if session is None:
        return None
    cursor = max(0, int(since))
    with session.lock:
        warnings = list(session.warnings)
        actions_total = len(session.actions)
    steps = _steps(session)
    return {
        "id": session.id,
        "project_id": session.project_id,
        "name": session.name,
        "url": session.url,
        "current_url": session.current_url or session.url,
        "status": session.status,
        "error": session.error,
        "started_at": session.started_at,
        "duration_seconds": max(0, round((session.finished_at or time.time()) - session.started_at)),
        "frame_seq": session.frame_seq,
        "viewport": dict(session.viewport),
        "capture_version": session.capture_version,
        "actions_total": actions_total,
        "step_count": len(steps),
        "steps": steps[cursor:],
        "warnings": warnings,
    }


def stop(session_id: str) -> tuple[Session, str]:
    """结束录制并**就地生成脚本**（动作是事实、脚本是派生物，bridge 死了也能出脚本）。"""
    session = get(session_id)
    if session is None:
        raise KeyError(session_id)
    _close_session(session)
    with session.lock:
        if session.status != "error":
            session.status = "stopped"
        session.finished_at = session.finished_at or time.time()
        actions = list(session.actions)
    script = render_script(session.name, actions)
    for note in unsupported_notes(actions):
        _warn(session, note)
    return session, script


def close_all() -> None:
    """进程退出时收干净：否则剩下的 chromium 会变成孤儿一直占内存。

    lifespan 的 shutdown 调它（见 `app/main.py`）。幂等。
    """
    with _lock:
        sessions = list(_sessions.values())
        _sessions.clear()
    for session in sessions:
        try:
            _close_session(session)
        except Exception:  # noqa: BLE001 — 收尾阶段不该因为一场会话抛错而漏掉其它会话
            continue
