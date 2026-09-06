"""本机 Playwright codegen 录制会话管理。

2026-08-18 修四个坑（用户报「点击录制后浏览器自动关闭」）：

0. **真根因：`--output` 必须是绝对路径**。旧代码把 `./uploads/recordings/recording-*.py`
   这个相对路径交给 codegen，同时又把 `cwd` 设成同一个相对目录，于是 node driver 按自己的 cwd
   又解析了一遍 → `uploads/recordings/uploads/recordings/recording-*.py` → 目录不存在。
   codegen 不是启动就炸：它靠 `ThrottledFile` 定时器攒着写脚本，第一次 flush（起来后 2~4 秒）
   才 `ENOENT` 抛在 node 里，进程退 1 —— 表现就是浏览器开出来了、用户还没点几下就自己关掉。
   现在产物目录一律 `.resolve()`。
1. **输出脚本不能写进后端自己的目录树**。`uvicorn --reload`（`scripts/project.ps1` dev 模式默认带）
   监视 cwd 下的 `*.py`，codegen 一启动就写 `recording-*.py` → 后端热重启 → `_recordings`
   连同 Popen 句柄一起没了，浏览器要么被顺带带走、要么变成谁也管不了的孤儿。
   现在写系统临时目录（`%TEMP%/prism-recordings/`），与后端源码树彻底隔离；脚本内容在 stop
   时直接读进 `TestScript.content`，文件本身是过程产物，不需要长期留存。
2. **子进程输出不能丢进 DEVNULL**。codegen 起不来（浏览器没装、`--target` 不支持、环境缺 DLL、
   端口被占）时，唯一的线索就是它的 stderr——上面那个 ENOENT 栈就是被 DEVNULL 吃掉的。
   丢掉的后果是接口照样回「浏览器已打开，请开始操作」，前端一直显示「正在录制 · 12s」，
   而进程 2 秒前就退了——正是本次用户看到的现象。
   现在每个会话落一份 `recording-<id>.log`，并在起进程后**探活 2 秒**：已退出就带日志尾巴报错。
   注意探活只挡「秒退」，像 0 那样死在定时器上的必须靠前端轮询状态端点才看得见。
3. **stop 只 terminate python 壳会留下孤儿浏览器**。`python -m playwright codegen` 只是外壳，
   真正开浏览器的是它的子进程（driver node）与孙进程 chrome；只杀外壳，Chromium 会一直挂着。
   现在按进程树杀，两个平台各用一套：Windows 走 `taskkill /T`（顺父子关系），
   POSIX 走 `start_new_session` + `os.killpg`（整个进程组）。见 `_kill_tree`。
"""
from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import IO

from app.core.child_env import build_child_env

# 起进程后探活多久才认为「真的开起来了」。启动失败（缺浏览器/参数不支持）通常 1 秒内就退，
# 2 秒足够区分；这段等待在 API 层用 asyncio.to_thread 跑，不占事件循环。
STARTUP_PROBE_SECONDS = 2.0
_PROBE_STEP = 0.1
# 回给前端的日志尾巴长度：够看清报错，又不至于把整页 node 栈塞进弹窗。
_ERROR_TAIL_CHARS = 600
_SESSION_TTL_SECONDS = 6 * 3600


class RecorderStartError(RuntimeError):
    """codegen 起来了又立刻退出——带上退出码与日志尾巴，别让前端只看到「已打开」。"""

    def __init__(self, exit_code: int | None, detail: str) -> None:
        self.exit_code = exit_code
        self.detail = detail
        super().__init__(detail)


@dataclass
class Recording:
    id: str
    project_id: int
    name: str
    url: str
    output_path: Path
    process: subprocess.Popen
    started_at: float
    log_path: Path
    log_handle: IO[bytes] | None = field(default=None, repr=False)


_recordings: dict[str, Recording] = {}
_lock = Lock()


def _recordings_dir() -> Path:
    """录制产物目录：系统临时目录的**绝对**路径，绝不落在被 --reload 监视的源码树里。

    绝对路径是硬要求，不是顺手写的：`--output` 会被 codegen 的 node driver 按它自己的 cwd
    再解析一次，相对路径就会被拼成 `uploads/recordings/uploads/recordings/...` 而 ENOENT。
    """
    return Path(tempfile.gettempdir(), "prism-recordings").resolve()


def read_log_tail(path: Path, limit: int = _ERROR_TAIL_CHARS) -> str:
    if not path.is_file():
        return ""
    text = io.open(path, encoding="utf-8", errors="replace").read().strip()
    return text[-limit:] if len(text) > limit else text


def _sweep_dead_sessions() -> None:
    """清掉过期的已死会话，免得 _recordings 无限长。"""
    now = time.time()
    with _lock:
        for rid in [
            rid
            for rid, rec in _recordings.items()
            if rec.process.poll() is not None and now - rec.started_at > _SESSION_TTL_SECONDS
        ]:
            rec = _recordings.pop(rid)
            _close_log(rec)


def _close_log(recording: Recording) -> None:
    if recording.log_handle is not None:
        try:
            recording.log_handle.close()
        finally:
            recording.log_handle = None


def start_recording(
    project_id: int,
    name: str,
    url: str,
    browser_channel: str = "",
) -> Recording:
    """拉起 codegen 并确认它活过启动阶段；活不过就抛 RecorderStartError。

    `browser_channel` 空串 = 用 Playwright 自带的 Chromium（原行为）；
    传 "chrome" / "msedge" 则驱动本机已装的发行版。
    """
    _sweep_dead_sessions()
    recording_id = uuid.uuid4().hex
    output_dir = _recordings_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = (output_dir / f"recording-{recording_id}.py").resolve()
    log_path = output_dir / f"recording-{recording_id}.log"
    command = [
        sys.executable,
        "-m",
        "playwright",
        "codegen",
        "--target=python-pytest",
        # 绝对路径：node driver 会拿自己的 cwd 再解析一次，相对路径必 ENOENT（见模块开头第 0 条）
        f"--output={output_path}",
    ]
    # 空串绝不能当真拼成 `--channel=`：codegen 会拿空串去找一个叫空串的发行版并报错。
    # （与 ui_runner 的 launch_kwargs 同一个坑，那边也落了注释）
    if browser_channel:
        command.append(f"--channel={browser_channel}")
    command.append(url)

    # 关掉 Playwright Inspector（录制器面板）。
    #
    # 不关的话 codegen 会另起**第二个**浏览器实例：`--app=data:text/html,`
    # `--window-size=600,600`，启动 URL 就是 `about:blank`。用户看到的就是「怎么多了
    # 一个空白页签」——它是那个面板还没把 UI 注进去的样子，且自带内核与本机 Chrome
    # 都会出现（实测两种模式的进程参数完全一致），跟 --channel 无关。
    #
    # 关了它不影响录制，理由在 recorder.js 里：
    #   1. 写 `--output` 的是 ContextRecorder 的 `_throttledOutputFile.setContent()`，
    #      面板走的是另一条 `setSources()`；关闭/进程退出时的 flush 也不经过面板。
    #   2. `install()` 里是 `recorderApp.setMode(this._mode)` —— 把 Recorder **已有的**
    #      模式推给面板显示，面板不负责开启录制；codegen 启动时 mode 已是 recording。
    # 所以 EmptyRecorderApp 只是少了个看实时代码的窗口，脚本照写。
    # inherit_system=True：跑的是 playwright codegen 这个可信二进制，命令行由我们拼；
    # 而它要的环境格外杂（浏览器驱动路径、图形会话），删错一个就是"录制起不来"。
    child_env = build_child_env(inherit_system=True)
    child_env["PW_CODEGEN_NO_INSPECTOR"] = "1"

    log_handle = io.open(log_path, "wb")
    log_handle.write(f"$ {' '.join(command)}\n".encode())
    log_handle.write(b"$ env PW_CODEGEN_NO_INSPECTOR=1\n")
    log_handle.flush()
    try:
        process = subprocess.Popen(
            command,
            cwd=str(output_dir),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            # env 走 build_child_env(inherit_system=True)：这里必须是完整环境，
            # 只传少量变量会把 PATH / SystemRoot 一并抹掉，Windows 上直接起不来。
            env=child_env,
            # Linux/macOS：让 codegen 单独开一个进程组（会话），这样停止录制时能
            # os.killpg 一次干掉「codegen 外壳 + node driver + chrome」整棵树。
            # 不这么做的话它和后端 uvicorn 同组，既没法整组杀、误杀风险也高。
            # Windows 上这里恒为 False（等于不传），进程树交给 taskkill /T 处理 ——
            # 两边不能混用：taskkill 靠父子关系找树，不看进程组。
            start_new_session=(sys.platform != "win32"),
        )
    except OSError:
        log_handle.close()
        raise

    # 探活：启动失败的 codegen 会在 1 秒内退出，别把它当成「已打开」回给用户。
    deadline = time.time() + STARTUP_PROBE_SECONDS
    while time.time() < deadline:
        if process.poll() is not None:
            log_handle.flush()
            log_handle.close()
            raise RecorderStartError(process.returncode, read_log_tail(log_path))
        time.sleep(_PROBE_STEP)

    recording = Recording(
        id=recording_id,
        project_id=project_id,
        name=name,
        url=url,
        output_path=output_path,
        process=process,
        started_at=time.time(),
        log_path=log_path,
        log_handle=log_handle,
    )
    with _lock:
        _recordings[recording_id] = recording
    return recording


def get_recording(recording_id: str) -> Recording | None:
    with _lock:
        return _recordings.get(recording_id)


def recording_info(recording: Recording) -> dict:
    alive = recording.process.poll() is None
    script_ready = recording.output_path.is_file() and recording.output_path.stat().st_size > 0
    info = {
        "id": recording.id,
        "status": "recording" if alive else "stopped",
        "started_at": recording.started_at,
        "duration_seconds": max(0, round(time.time() - recording.started_at)),
        "script_ready": script_ready,
        "exit_code": None if alive else recording.process.returncode,
        # 进程自己死了又没留下脚本 —— 前端要据此提示用户，而不是继续显示「正在录制」
        "error": "" if alive or script_ready else read_log_tail(recording.log_path),
    }
    return info


def _process_group(process: subprocess.Popen) -> int | None:
    """取子进程自己的进程组 id；拿不到、或者跟后端自己同组就返回 None。

    同组必须返回 None：那说明 start_new_session 没生效（比如有人把它删了），
    这时候 killpg 会把 uvicorn 自己一起杀掉。
    """
    try:
        pgid = os.getpgid(process.pid)
    except (ProcessLookupError, PermissionError):
        return None
    if pgid == os.getpgid(0):
        return None
    return pgid


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        # 整组已经退干净了，或者容器里没权限。两种情况都没有补救动作可做。
        pass


def _kill_tree(process: subprocess.Popen) -> None:
    """杀整棵进程树：codegen 外壳 → driver node → chrome。

    只 terminate 外壳的话，Chromium 会变孤儿一直挂着（Windows 上用户点了「停止录制」
    还得手动关窗；Linux 容器里更糟，看不见的 chrome 会一直占着内存直到重启容器，
    compose 的 init: true 只回收已经死掉的僵尸，不会去杀活着的孤儿）。

    两个平台用两套机制，不能混：
      - Windows：taskkill /T 顺着父子关系找整棵树；
      - POSIX：靠 start_new_session 给的独立进程组，os.killpg 一次全发到。
    """
    if process.poll() is not None:
        return
    pgid: int | None = None
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    else:
        pgid = _process_group(process)
        if pgid is None:
            # 退化路径：至少把外壳收掉，孤儿浏览器只能靠容器重启清。
            process.terminate()
        else:
            _signal_group(pgid, signal.SIGTERM)
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        # SIGTERM 之后 chrome 偶尔会赖着（比如卡在页面的 beforeunload 上），补一刀 KILL。
        if pgid is None:
            process.kill()
        else:
            _signal_group(pgid, signal.SIGKILL)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def stop_recording(recording_id: str) -> tuple[Recording, str]:
    recording = get_recording(recording_id)
    if not recording:
        raise KeyError(recording_id)
    _kill_tree(recording.process)
    _close_log(recording)
    script = ""
    if recording.output_path.is_file():
        script = recording.output_path.read_text(encoding="utf-8", errors="replace").strip()
    return recording, script
