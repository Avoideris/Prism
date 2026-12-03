"""子进程的「起」与「杀」：每个子进程自成一个进程组，收的时候整棵树一起收。

两处需要杀整棵树：浏览器录制（codegen → node → chrome）与技能执行（脚本 → 孙进程）。
只杀外壳会漏杀孤儿（chrome 一直占内存）。两平台两套机制不能混：
- Windows：taskkill /T 顺父子关系找树；
- POSIX：靠 start_new_session 的独立进程组，os.killpg 一次全发。
taskkill 已在 tests/test_child_env_guard.TRUSTED_ARGV0 白名单（可信二进制），调用点不需 env=build_child_env。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys


def spawn_kwargs(*, creationflags: int = 0) -> dict[str, object]:
    """启动参数：让子进程自成一个进程组/会话，便于整棵树一起收。

    POSIX 给 start_new_session=True；Windows 只透传调用点的 creationflags（如 CREATE_NO_WINDOW）。
    别在 Windows 上加 CREATE_NEW_PROCESS_GROUP：对 taskkill /T 无帮助，却让子进程脱离父控制台。
    """
    if sys.platform == "win32":
        return {"creationflags": creationflags} if creationflags else {}
    return {"start_new_session": True}


def process_group(process: subprocess.Popen) -> int | None:
    """取子进程自己的进程组 id；拿不到、或跟后端同组返回 None。

    同组必须返回 None：说明 start_new_session 没生效，否则 killpg 会把 uvicorn 一起杀。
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
    """杀掉整棵进程树（外壳 + 全部子孙）。

    先礼后兵：POSIX 上先 SIGTERM 整组，grace 秒内没退再 SIGKILL；Windows 上 taskkill /T 直接强杀。
    :param grace: 等 SIGTERM 生效的秒数，给子进程留写日志/落盘时间。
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


def reap_after_exit(process: subprocess.Popen, pgid: int | None = None) -> None:
    """收尾兜底：外壳可能已退，但它起的子孙（chrome/孙进程）可能还活着。

    kill_tree 在外壳已死时直接 return —— 那正是漏杀孤儿的口子。本函数专补这段，可重复调用。
    - POSIX：外壳一死 getpgid 就查不到，故用启动时捕获的 pgid；组已空则 killpg 抛 ProcessLookupError（已吞）。
    - Windows：子进程被重挂父后 taskkill /T 找不到 —— 平台限制。外壳还活着时按 pid 再强杀一次。
    """
    if sys.platform == "win32":
        if process.poll() is None:
            kill_tree(process)
        return
    if pgid is None:
        pgid = process_group(process)
    if pgid is not None:
        signal_group(pgid, signal.SIGKILL)
    elif process.poll() is None:
        process.kill()
