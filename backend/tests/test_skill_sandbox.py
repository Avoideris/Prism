"""§1.2 技能执行沙箱：资源上限、文件系统边界、进程树收尾。

分两层测：

1. **纯单元**（不 marker）——配置解析、环境叠加、scratch 生命周期、降级路径。
   这些是"沙箱说不说得清自己做了什么"，不需要真起进程。
2. **真机**（``real_machine``）——真起子进程验 HOME 隔离、内存上限、进程树收尾。
   必须真起：Job Object / rlimit 都是内核行为，mock 掉就等于什么都没测。
   ``run-tests.ps1`` 会把 real_machine 拆到独立会话跑（Windows 句柄残留会互相干扰）。

``test_process_tree_is_torn_down`` 是这一轮的核心回归：旧实现收尾只 ``proc.kill()``，
技能自己起的孙进程会变成孤儿（实测裸跑残留 True / 沙箱残留 False）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.config import settings
from app.core import skill_sandbox
from app.core.child_env import build_child_env

_WINDOWS = sys.platform == "win32"


def _limits(**overrides) -> skill_sandbox.SandboxLimits:
    base = dict(cpu_seconds=60, memory_mb=512, max_processes=8, max_file_mb=64)
    base.update(overrides)
    return skill_sandbox.SandboxLimits(**base)


def _spawn(sb: skill_sandbox.SkillSandbox, code: str) -> subprocess.Popen:
    """在沙箱里起一个 python 子进程（stdout 逐行可读）。"""
    env = build_child_env()
    env.update(sb.env_overlay())
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **sb.spawn_kwargs(),
    )
    sb.adopt(proc)
    return proc


def _alive(pid: int) -> bool:
    """进程是否还在（跨平台）。"""
    if _WINDOWS:
        done = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return str(pid).encode() in (done.stdout or b"")
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


# ==================== 1. 纯单元 ====================
def test_disabled_setting_yields_no_limits(monkeypatch):
    """关掉开关 = 完全不介入，而不是"用默认值悄悄上沙箱"。"""
    monkeypatch.setattr(settings, "SKILL_SANDBOX_ENABLED", False)
    assert skill_sandbox.limits_from_settings() is None


def test_enabled_setting_reads_the_configured_budget(monkeypatch):
    monkeypatch.setattr(settings, "SKILL_SANDBOX_ENABLED", True)
    monkeypatch.setattr(settings, "SKILL_SANDBOX_MEMORY_MB", 1234)
    monkeypatch.setattr(settings, "SKILL_SANDBOX_CPU_SECONDS", 99)
    limits = skill_sandbox.limits_from_settings()
    assert limits is not None
    assert (limits.memory_mb, limits.cpu_seconds) == (1234, 99)


def test_begin_returns_none_without_limits(tmp_path):
    """limits=None（开关关闭）时调用点拿到 None，走原来的裸 Popen 路径。"""
    assert skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=None) is None


def test_env_overlay_redirects_home_and_temp(tmp_path):
    """TEMP 与 HOME 都指到一次性目录：第三方代码读不到 ~/.ssh、~/.aws、~/.netrc。"""
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        env = sb.env_overlay()
        assert sb.scratch_dir.is_dir()
        for key in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR"):
            assert env[key] == str(sb.scratch_dir), key
        # 字节码不许写回技能目录（那目录是仓库里的受管素材）
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    finally:
        sb.close()


def test_pip_cache_survives_outside_scratch(tmp_path):
    """pip 缓存必须落在 scratch 之外：HOME 被改到 scratch 后 pip 会每次重下依赖。"""
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        cache = Path(sb.env_overlay()["PIP_CACHE_DIR"])
        assert cache.parent == tmp_path
        assert not str(cache).startswith(str(sb.scratch_dir))
    finally:
        sb.close()


def test_network_is_blocked_only_when_asked(tmp_path):
    """断网是尽力而为：只把代理指向黑洞端口，不假装是硬边界。"""
    blocked = skill_sandbox.SkillSandbox.begin(
        workdir=tmp_path, limits=_limits(allow_network=False)
    )
    assert blocked is not None
    try:
        env = blocked.env_overlay()
        assert "127.0.0.1:9" in env["HTTPS_PROXY"]
        assert "127.0.0.1:9" in env["http_proxy"]
    finally:
        blocked.close()

    allowed = skill_sandbox.SkillSandbox.begin(
        workdir=tmp_path, limits=_limits(allow_network=True)
    )
    assert allowed is not None
    try:
        assert "HTTPS_PROXY" not in allowed.env_overlay()
    finally:
        allowed.close()


def test_close_is_idempotent_and_burns_scratch(tmp_path):
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    scratch = sb.scratch_dir
    assert scratch.is_dir()
    sb.close()
    assert not scratch.exists()
    sb.close()  # 再关一次不该抛（finally 里可能重复走到）


def test_begin_survives_job_creation_failure(tmp_path, monkeypatch):
    """沙箱是加固不是前置条件：建不出 Job 也必须照常返回可用句柄。"""
    monkeypatch.setattr(
        skill_sandbox._WindowsJob, "create", classmethod(lambda cls, limits: None)
    )
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        assert sb._job is None
        # 没有 Job 也要有进程组参数，收尾退到 kill_tree
        assert sb.spawn_kwargs() is not None
        assert sb.env_overlay()["HOME"] == str(sb.scratch_dir)
    finally:
        sb.close()


def test_spawn_kwargs_are_platform_correct(tmp_path):
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        kwargs = sb.spawn_kwargs()
        if _WINDOWS:
            # 技能是 headless 作业，不许弹控制台窗口
            assert kwargs.get("creationflags")
            assert "preexec_fn" not in kwargs
        else:
            assert kwargs.get("start_new_session") is True
            assert callable(kwargs.get("preexec_fn"))
    finally:
        sb.close()


def test_terminate_is_a_noop_for_finished_processes(tmp_path):
    """已经退出的进程不该再走一遍杀树（taskkill 会刷一行"找不到进程"的噪音）。"""
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", "pass"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **sb.spawn_kwargs(),
        )
        proc.wait(timeout=60)
        sb.terminate(proc)  # 不抛即通过
    finally:
        sb.close()


# ==================== 2. 真机 ====================
@pytest.mark.real_machine
def test_child_process_gets_a_sandboxed_home(tmp_path):
    """子进程里看到的 HOME 必须是 scratch 目录，不是真实家目录。"""
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    try:
        proc = _spawn(sb, "import os;print(os.environ.get('HOME',''))")
        out, _ = proc.communicate(timeout=60)
        assert out.strip() == str(sb.scratch_dir), out
    finally:
        sb.close()


@pytest.mark.real_machine
def test_memory_limit_is_enforced(tmp_path):
    """申请远超上限的内存必须失败 —— 否则一个技能就能把整台机器吃光。"""
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits(memory_mb=256))
    assert sb is not None
    if _WINDOWS and sb._job is None:
        sb.close()
        pytest.skip("本机建不出 Job Object，内存上限无法验证")
    try:
        proc = _spawn(sb, "b = bytearray(900 * 1024 * 1024); print('ALLOCATED')")
        out, _ = proc.communicate(timeout=180)
        assert proc.returncode != 0, f"900MB 申请在 256MB 上限下居然成功了：{out}"
        assert "ALLOCATED" not in out
    finally:
        sb.close()


@pytest.mark.real_machine
def test_process_tree_is_torn_down(tmp_path):
    """技能起的孙进程必须跟着走。

    旧实现收尾只 ``proc.kill()``：技能里 ``subprocess.Popen(...)`` 起的后台任务会
    变成孤儿，一直占着内存/句柄直到重启后端。Job Object（Windows）与进程组
    （POSIX）才是按"归属"而不是"父子快照"收树。
    """
    code = (
        "import subprocess, sys, time\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(300)'])\n"
        "print('GRANDCHILD', g.pid, flush=True)\n"
        "time.sleep(300)\n"
    )
    sb = skill_sandbox.SkillSandbox.begin(workdir=tmp_path, limits=_limits())
    assert sb is not None
    grandchild = 0
    try:
        proc = _spawn(sb, code)
        line = proc.stdout.readline().strip()
        grandchild = int(line.split()[1])
        assert _alive(grandchild), "孙进程没起来，用例前提不成立"

        sb.terminate(proc)
        deadline = time.time() + 10
        while time.time() < deadline and _alive(grandchild):
            time.sleep(0.3)
        assert not _alive(grandchild), f"孙进程 {grandchild} 逃出了进程树收尾"
    finally:
        sb.close()
        if grandchild and _alive(grandchild):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(grandchild)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


@pytest.mark.real_machine
async def test_run_process_wires_the_sandbox_in(tmp_path):
    """端到端：技能真正走的 ``_run_process`` 必须带上沙箱。

    前面那些用例都是直接调 ``skill_sandbox``；这条锁住"接进执行链路"这一步没被
    后续重构摘掉——沙箱再完整，没接上等于没有。
    """
    from app.services import skill_runtime

    lines = [
        line
        async for line in skill_runtime._run_process(
            [sys.executable, "-c", "import os;print('HOME=' + os.environ.get('HOME', ''))"],
            tmp_path,
            timeout=60,
        )
    ]
    home_lines = [line for line in lines if line.startswith("HOME=")]
    assert home_lines, f"子进程没有输出 HOME：{lines}"
    assert "prism-skill-" in home_lines[0], (
        f"_run_process 没把沙箱的 HOME 传下去，实际拿到：{home_lines[0]}"
    )
