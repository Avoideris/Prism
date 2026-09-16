"""子进程的「起」与「杀」：每个子进程自成一个进程组，收的时候整棵树一起收。

为什么单独抽一层：项目里有两处必须「杀整棵进程树」的场景——浏览器录制
（codegen 外壳 → node driver → chrome）与技能执行（技能脚本 → 它自己起的孙进程）。
两边原先各写一套、机制却必须完全一致，否则就会漏杀孤儿：只杀外壳的话，chrome 会在
容器里一直占内存直到重启，技能起的孙进程同理。

两个平台两套机制，**不能混**：

- **Windows**：``taskkill /T`` 顺着父子关系找树（进程组 API 在这里不适用）；
- **POSIX**：靠 ``start_new_session`` 给的独立进程组，``os.killpg`` 一次全发到。

``taskkill`` 已在 ``tests/test_child_env_guard.py::TRUSTED_ARGV0`` 白名单里（可信二进制、
命令行由我们自己拼），所以这里的调用点不需要 ``env=build_child_env(...)``。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys


def spawn_kwargs(*, creationflags: int = 0) -> dict[str, object]:
    """启动参数：让子进程自成一个进程组/会话，便于整棵树一起收。

    POSIX 上给 ``start_new_session=True``；Windows 上进程组不参与杀树，只把调用点
    自己的 ``creationflags``（如 ``CREATE_NO_WINDOW``）原样透传。**不要**在 Windows 上
    顺手加 ``CREATE_NEW_PROCESS_GROUP``：它对 ``taskkill /T`` 没有帮助，却会让子进程
    脱离父控制台，平添行为差异。
    """
    if sys.platform == "win32":
        return {"creationflags": creationflags} if creationflags else {}
    return {"start_new_session": True}


def process_group(process: subprocess.Popen) -> int | None:
    """取子进程自己的进程组 id；拿不到、或者跟后端自己同组就返回 None。

    同组必须返回 None：那说明 ``start_new_session`` 没生效（比如有人把它删了），
    这时候 ``killpg`` 会把 uvicorn 自己一起杀掉。
    """
    try:
        pgid = os.getpgid(process.pid)
    except (ProcessLookupError, PermissionError):
        return None
    if pgid == os.getpgid(0):
        return None
    return pgid


def signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        # 整组已经退干净了，或者容器里没权限。两种情况都没有补救动作可做。
        pass


def kill_tree(process: subprocess.Popen, *, grace: float = 8.0) -> None:
    """杀掉整棵进程树（外壳 + 它起的全部子孙）。

    先礼后兵：POSIX 上先 ``SIGTERM`` 整组，``grace`` 秒内没退干净再 ``SIGKILL``；
    Windows 上 ``taskkill /T`` 已经是强杀，没有中间态。

    :param grace: 等 SIGTERM 生效的秒数。给子进程留出写日志/落盘的时间。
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
        pgid = process_group(process)
        if pgid is None:
            # 退化路径：至少把外壳收掉，孤儿只能靠容器重启清。
            process.terminate()
        else:
            signal_group(pgid, signal.SIGTERM)
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        # SIGTERM 之后子进程偶尔会赖着（卡在 beforeunload / 阻塞 IO 上），补一刀 KILL。
        if pgid is None:
            process.kill()
        else:
            signal_group(pgid, signal.SIGKILL)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
