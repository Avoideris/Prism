"""技能执行沙箱：给从 git 导入的第三方代码套上资源上限与文件系统边界。

**威胁模型**：技能是用户从 git 导入的第三方仓库，由 ``services/skill_runtime.py``
以**后端进程同权限**跑在子进程里。此前唯一的约束是超时——也就是说，一个恶意或写坏的
技能可以吃满内存拖垮整台机器、fork 炸弹、把几十 G 的垃圾写进磁盘，或者读走
``~/.ssh/id_rsa``、``~/.aws/credentials``、``~/.netrc`` 这类凭据文件。

**本模块能给的边界**（进程级，跨平台，不依赖容器）：

1. **资源上限**：CPU 时间、内存、进程数、单文件大小。
   Windows 走 Job Object（``ctypes`` 直调 kernel32，不引第三方依赖）；
   POSIX 走 ``resource.setrlimit``。
2. **文件系统边界**：每次执行开一个一次性 scratch 目录，把 ``TMP``/``TEMP`` 与
   ``HOME``/``USERPROFILE`` 都指过去。第三方代码因此**没有家目录可读**，
   顺手的临时文件也落在跑完即焚的目录里。
3. **进程树收尾**：Job Object 上开 ``KILL_ON_JOB_CLOSE``，句柄一关整棵树跟着走；
   POSIX 靠 ``start_new_session`` 的进程组。收尾统一走 ``core.process_tree``。

**本模块给不了的边界**（需容器部署，见 ``docs/项目任务清单_2026-09-13.md`` §1.2）：

- **网络白名单**：进程级没有可移植的网络隔离。``allow_network=False`` 只是把
  ``HTTP(S)_PROXY`` 指向黑洞端口，挡得住守规矩的 HTTP 客户端，挡不住裸 socket。
  真要断网得靠容器 ``--network none``。
- **低权限用户**：Windows 上要 ``CreateProcessWithLogonW``，POSIX 上要 root 才能
  ``setuid``。都属部署形态问题，不在进程内解决。
- **只读根文件系统**：同样只能靠容器 ``--read-only``。

**降级原则**：沙箱是加固，不是执行的前置条件。任何一步失败（OS 不给 Job Object、
rlimit 不可设、容器里没权限）都只降级、不抛错——技能必须仍然能跑起来，否则
"安全"直接变成了"不可用"。
"""
from __future__ import annotations

import ctypes
import os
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
    """Job Object 包装：给整棵进程树套上限，并在句柄关闭时连带收掉全部子孙。

    为什么用 Job 而不是 ``taskkill /T``：``taskkill`` 靠**当时的父子关系**找树，
    孙进程一旦自己 ``CreateProcess`` 后父进程退出（或改了父子链），就漏了。
    Job 是内核级的归属关系，跑不掉。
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

        **竞态说明**：Python 的 ``Popen`` 不支持 ``CREATE_SUSPENDED`` + 恢复主线程
        （拿不到线程句柄），所以只能在进程起来之后立刻归队。理论上存在"技能在归队
        前就 fork 出孙进程、那个孙进程逃出 Job"的窗口，但窗口只有 ``Popen`` 返回到
        ``assign`` 之间那几微秒，而解释器 import 本身就要几十毫秒，实际不可利用。
        要彻底消除得用 ``STARTUPINFOEX`` 的 ``PROC_THREAD_ATTRIBUTE_JOB_LIST``，
        复杂度与收益不成比例。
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
    """返回 ``preexec_fn``：在 fork 之后、exec 之前给子进程设 rlimit。

    刻意**不设** ``RLIMIT_NPROC``：它按 **UID** 计数而不是按进程树，后端与技能同 UID，
    把子进程的 NPROC 压到 64 会让整个用户的 fork 能力被卡死（后端自己都再起不了子进程）。
    fork 炸弹要挡只能在容器层用 ``--pids-limit``。

    ``preexec_fn`` 在多线程进程里有理论死锁风险（子进程在 malloc 锁上等待）。这里
    接受该风险：它只在 fork 与 exec 之间运行、只做 syscall，且 POSIX 上本就是容器部署
    （容器 cgroup 才是硬边界，这层是纵深防御）。要完全规避得把 rlimit 塞进子进程引导
    脚本，那会改变技能的 ``sys.argv``/``__file__`` 语义，代价更大。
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

    生命周期：``begin()`` → ``env_overlay()`` / ``spawn_kwargs()`` → ``adopt(proc)``
    → ``terminate(proc)`` → ``close()``。除 ``begin`` 外都可安全地在 ``finally`` 里调。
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
        """叠加到 ``build_child_env()`` 之上的环境变量。

        只增不改敏感项：敏感项的清理由 ``core.child_env`` 负责，两者职责不重叠。
        """
        scratch = str(self.scratch_dir)
        overlay = {
            "TMP": scratch,
            "TEMP": scratch,
            "TMPDIR": scratch,
            # 家目录：第三方代码最现实的凭据外带路径就是 ~/.ssh、~/.aws、~/.netrc、
            # ~/.git-credentials。直接让它没有家目录可读，比拦语法可靠。
            "HOME": scratch,
            "USERPROFILE": scratch,
            "XDG_CACHE_HOME": scratch,
            "XDG_CONFIG_HOME": scratch,
            "XDG_DATA_HOME": scratch,
            # 字节码别写回技能目录：那目录是仓库里的受管素材，而且下次导入的代码
            # 可能读到上一版留下的 .pyc。
            "PYTHONDONTWRITEBYTECODE": "1",
            # pip 的缓存指到技能目录下的持久位置（不是 scratch）：HOME 被改到 scratch
            # 后 pip 会每次重下，而重复安装同一 requirements 是常态。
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
        # 子进程可能还有句柄没释放（Windows 上会锁文件），ignore_errors 避免
        # "清理失败"反过来把一次成功的技能执行变成异常。
        shutil.rmtree(self.scratch_dir, ignore_errors=True)


def begin(workdir: Path, limits: SandboxLimits | None = None) -> SkillSandbox | None:
    """便捷入口：按配置建一个沙箱（未启用时返回 None，调用点据此走原路径）。"""
    return SkillSandbox.begin(
        workdir=workdir, limits=limits if limits is not None else limits_from_settings()
    )
