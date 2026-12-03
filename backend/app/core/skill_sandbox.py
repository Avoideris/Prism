"""技能执行沙箱：给从 git 导入的第三方代码套上资源上限与文件系统边界。

威胁模型：技能以后端进程同权限跑在子进程里，此前唯一约束是超时——恶意技能可吃满内存、
fork 炸弹、写满磁盘，或读走 ~/.ssh、~/.aws、~/.netrc 等凭据。

本模块能给的边界（进程级、跨平台、不依赖容器）：
1. 资源上限：CPU/内存/进程数/单文件大小。Windows 走 Job Object（ctypes 直调 kernel32），POSIX 走 setrlimit。
2. 文件系统边界：每次执行开一次性 scratch 目录，TMP/TEMP 与 HOME/USERPROFILE 都指过去（无家目录可读）。
3. 进程树收尾：Job Object 开 KILL_ON_JOB_CLOSE；POSIX 靠 start_new_session 的进程组。统一走 core.process_tree。

给不了的边界（需容器）：网络白名单（allow_network=False 只把代理指黑洞端口，挡不住裸 socket）、
低权限用户、只读根文件系统。

降级原则：沙箱是加固不是前置条件，任何一步失败都只降级、不抛错，技能必须仍能跑起来。
"""
from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.core import process_tree

_IS_WINDOWS = sys.platform == "win32"

# 断网模式下的代理黑洞。9 是 discard 端口，正常机器上没人监听 → 连接直接拒绝。
_NO_NETWORK_ENV = {
    "HTTP_PROXY": "http://127.0.0.1:9",
    "HTTPS_PROXY": "http://127.0.0.1:9",
    "http_proxy": "http://127.0.0.1:9",
    "https_proxy": "http://127.0.0.1:9",
    "NO_PROXY": "",
    "no_proxy": "",
}


@dataclass(frozen=True)
class SandboxLimits:
    """一次技能执行的资源上限。单位在字段名里，避免调用点记混。"""

    cpu_seconds: int
    memory_mb: int
    max_processes: int
    max_file_mb: int
    allow_network: bool = True


def limits_from_settings() -> SandboxLimits | None:
    """从配置读沙箱上限；``SKILL_SANDBOX_ENABLED=False`` 时返回 None（完全不介入）。"""
    if not settings.SKILL_SANDBOX_ENABLED:
        return None
    return SandboxLimits(
        cpu_seconds=settings.SKILL_SANDBOX_CPU_SECONDS,
        memory_mb=settings.SKILL_SANDBOX_MEMORY_MB,
        max_processes=settings.SKILL_SANDBOX_MAX_PROCESSES,
        max_file_mb=settings.SKILL_SANDBOX_MAX_FILE_MB,
        allow_network=settings.SKILL_SANDBOX_ALLOW_NETWORK,
    )


# ==================== Windows：Job Object ====================
# 常量取自 winnt.h。命名保持与 SDK 一致，方便对照文档。
_JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectExtendedLimitInformation = 9

# 每 100 纳秒一个单位（Windows 的 FILETIME 口径）。
_NS100_PER_SECOND = 10_000_000


class _JobBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        # ULONG_PTR：32 位进程 4 字节、64 位 8 字节，c_size_t 跟着平台走。
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _WindowsJob:
    """Job Object 包装：给整棵进程树套上限，句柄关闭时连带收掉全部子孙。

    用 Job 而非 taskkill /T：taskkill 靠当时的父子关系找树，孙进程逃父后会漏；Job 是内核级归属。
    """

    def __init__(self, handle: int):
        self._handle = handle
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    @classmethod
    def create(cls, limits: SandboxLimits) -> "_WindowsJob | None":
        """建 Job 并设上限；任何一步失败都返回 None（调用点降级到 taskkill）。"""
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            job = cls(handle)
            if not job._apply_limits(kernel32, limits):
                job.close()
                return None
            return job
        except Exception:
            # 容器 / 受限环境下 ctypes 调用可能整段不可用。加固失败不该阻断执行。
            return None

    def _apply_limits(self, kernel32, limits: SandboxLimits) -> bool:
        info = _JobExtendedLimitInformation()
        basic = info.BasicLimitInformation
        basic.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_TIME
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            # 句柄一关就收整棵树：超时/取消路径上不用再补一刀 taskkill。
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        basic.PerProcessUserTimeLimit = limits.cpu_seconds * _NS100_PER_SECOND
        basic.ActiveProcessLimit = max(1, limits.max_processes)
        budget = limits.memory_mb * 1024 * 1024
        info.ProcessMemoryLimit = budget
        info.JobMemoryLimit = budget

        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        ok = kernel32.SetInformationJobObject(
            self._handle,
            _JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        return bool(ok)

    def assign(self, process_handle: int) -> bool:
        """把进程收进 Job。

        竞态：Popen 不支持 CREATE_SUSPENDED，只能进程起来后立刻归队。理论上存在"归队前 fork 的
        孙进程逃出 Job"的几微秒窗口，但解释器 import 就要几十毫秒，实际不可利用。
        """
        try:
            self._kernel32.AssignProcessToJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            self._kernel32.AssignProcessToJobObject.restype = ctypes.c_int
            return bool(
                self._kernel32.AssignProcessToJobObject(self._handle, process_handle)
            )
        except Exception:
            return False

    def terminate(self) -> bool:
        """立刻收掉 Job 里的全部进程。"""
        try:
            self._kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            self._kernel32.TerminateJobObject.restype = ctypes.c_int
            return bool(self._kernel32.TerminateJobObject(self._handle, 1))
        except Exception:
            return False

    def close(self) -> None:
        if not self._handle:
            return
        try:
            self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            self._kernel32.CloseHandle.restype = ctypes.c_int
            self._kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        self._handle = 0


# ==================== POSIX：setrlimit ====================
def _posix_rlimit_hook(limits: SandboxLimits):
    """返回 preexec_fn：在 fork 之后、exec 之前给子进程设 rlimit。

    不设 RLIMIT_NPROC：它按 UID 计数，后端与技能同 UID，压到 64 会卡死整个用户的 fork。
    preexec_fn 有理论死锁风险（子进程在 malloc 锁上等待），但只在 fork 与 exec 之间做 syscall，
    且 POSIX 上本就容器部署（cgroup 才是硬边界，这层是纵深防御）。
    """

    def _apply() -> None:
        import resource

        def _set(which: int, value: int) -> None:
            try:
                soft, hard = resource.getrlimit(which)
                ceiling = value if hard == resource.RLIM_INFINITY else min(value, hard)
                resource.setrlimit(which, (ceiling, hard))
            except (ValueError, OSError):
                pass  # 单个 rlimit 设不上不该让整个子进程起不来

        _set(resource.RLIMIT_CPU, limits.cpu_seconds)
        _set(resource.RLIMIT_AS, limits.memory_mb * 1024 * 1024)
        _set(resource.RLIMIT_DATA, limits.memory_mb * 1024 * 1024)
        _set(resource.RLIMIT_FSIZE, limits.max_file_mb * 1024 * 1024)

    return _apply


# ==================== 沙箱句柄 ====================
class SkillSandbox:
    """一次技能执行的沙箱句柄。

    生命周期：begin() → env_overlay()/spawn_kwargs() → adopt(proc) → terminate(proc) → close()。
    除 begin 外都可安全地在 finally 里调。
    """

    def __init__(
        self,
        limits: SandboxLimits,
        workdir: Path,
        scratch_dir: Path,
        job: _WindowsJob | None,
    ):
        self.limits = limits
        self.workdir = workdir
        self.scratch_dir = scratch_dir
        self._job = job

    @classmethod
    def begin(cls, *, workdir: Path, limits: SandboxLimits | None) -> "SkillSandbox | None":
        if limits is None:
            return None
        try:
            scratch = Path(tempfile.mkdtemp(prefix="prism-skill-"))
        except OSError:
            return None  # 连临时目录都开不出来：不阻断执行，只是没有沙箱
        job = _WindowsJob.create(limits) if _IS_WINDOWS else None
        return cls(limits, workdir, scratch, job)

    # ---------- 环境 ----------
    def env_overlay(self) -> dict[str, str]:
        """叠加到 build_child_env() 之上的环境变量。只增不改敏感项（敏感项清理归 core.child_env）。"""
        scratch = str(self.scratch_dir)
        overlay = {
            "TMP": scratch,
            "TEMP": scratch,
            "TMPDIR": scratch,
            # 家目录：让第三方代码没有家目录可读（~/.ssh、~/.aws 等），比拦语法可靠。
            "HOME": scratch,
            "USERPROFILE": scratch,
            "XDG_CACHE_HOME": scratch,
            "XDG_CONFIG_HOME": scratch,
            "XDG_DATA_HOME": scratch,
            # 字节码别写回技能目录（受管素材，且下次导入可能读到上一版 .pyc）。
            "PYTHONDONTWRITEBYTECODE": "1",
            # pip 缓存指到技能目录下的持久位置（非 scratch）：否则 HOME 改到 scratch 后每次重下。
            "PIP_CACHE_DIR": str(self.workdir / ".prism-pip-cache"),
        }
        if not self.limits.allow_network:
            overlay.update(_NO_NETWORK_ENV)
        return overlay

    # ---------- 启动参数 ----------
    def spawn_kwargs(self) -> dict[str, object]:
        kwargs: dict[str, object] = dict(
            process_tree.spawn_kwargs(
                # 技能是 headless 作业，不该弹控制台窗口。
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        )
        if not _IS_WINDOWS:
            kwargs["preexec_fn"] = _posix_rlimit_hook(self.limits)
        return kwargs

    # ---------- 归队 ----------
    def adopt(self, proc: subprocess.Popen) -> None:
        """进程起来后立刻收进 Job。失败就降级（``terminate`` 会退到 ``kill_tree``）。"""
        if self._job is None:
            return
        handle = getattr(proc, "_handle", None)
        if handle is None or not self._job.assign(int(handle)):
            self._job.close()
            self._job = None

    # ---------- 收尾 ----------
    def terminate(self, proc: subprocess.Popen) -> None:
        """超时 / 取消 / 异常路径统一从这里收整棵树。"""
        if proc.poll() is not None:
            return
        if self._job is not None and self._job.terminate():
            try:
                proc.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return
        process_tree.kill_tree(proc)

    def close(self) -> None:
        """关 Job 句柄（连带 KILL_ON_JOB_CLOSE）并烧掉 scratch 目录。"""
        if self._job is not None:
            self._job.close()
            self._job = None
        # 子进程可能还锁着文件（Windows），ignore_errors 避免清理失败把成功执行变成异常。
        shutil.rmtree(self.scratch_dir, ignore_errors=True)


def begin(workdir: Path, limits: SandboxLimits | None = None) -> SkillSandbox | None:
    """便捷入口：按配置建一个沙箱（未启用时返回 None，调用点据此走原路径）。"""
    return SkillSandbox.begin(
        workdir=workdir, limits=limits if limits is not None else limits_from_settings()
    )
