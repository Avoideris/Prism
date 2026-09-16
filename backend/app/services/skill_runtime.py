"""Controlled execution for imported skills that declare a Prism run contract."""
from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import skill_sandbox
from app.core.child_env import build_child_env
from app.services.skill_artifacts import copy_into_artifacts, save_artifact_data
from app.models.ai import Skill, SkillArtifact

FUND_CODE = re.compile(r"^[0-9]{6}$")
MAX_RUNTIME_SECONDS = 30 * 60
# 读管道时的最长阻塞切片：只用来周期性回到事件循环重算总超时、响应取消，
# 与"多久出一行"无关（有一行就立刻走）。
_READ_SLICE_SECONDS = 1.0

# 技能运行契约文件名。放独立 JSON 而不是塞进 SKILL.md 的 front-matter：
# SKILL.md 是喂给模型的正文，解析要求宽松（读不到就退 README）；契约要拿去起进程，
# 必须严格校验、字段错就整条作废，两种口径混在一个文件里迟早互相将就。
MANIFEST_NAME = "prism.skill.json"
# 输入占位符。刻意用字面量替换而非 str.format：模板来自导入的仓库，
# format 会把正文里任何 `{}` 都当字段解析，一个花括号就能让整条契约炸在运行时。
INPUT_TOKEN = "{input}"
_MAX_PATTERN_LEN = 200
_MAX_INPUT_LEN = 200
_MAX_ARGS = 32
_MAX_ARTIFACTS = 16
# export 契约支持的格式，与 skill_export.EXPORTERS 一一对应。
_EXPORT_FORMATS = frozenset({"xlsx", "docx", "pdf", "xmind"})

# 未声明契约、但仓库根有 run.py 时套用的内置契约（= 基金技能的历史行为）。
# 保留它是为了让已导入的技能不用改仓库就照旧能跑；任何技能放一份
# prism.skill.json 即可覆盖。
_LEGACY_FUND_CONTRACT = {
    "script": "run.py",
    "args": [INPUT_TOKEN, "--no-browser"],
    # 产物已存在时追加的参数：产物本身就是技能的本地缓存，重跑取数阶段会让
    # 一次对话干等远端行情接口几分钟（或在其不可用时直接失败）。
    "cache_args": ["--skip-fetch"],
    "input": {"pattern": FUND_CODE.pattern, "hint": "6 位基金代码，例如 163417"},
    "artifacts": [f"assets/fund-{INPUT_TOKEN}.html"],
}


@dataclass(frozen=True)
class SkillContract:
    """一个技能"怎么被业务输入启动"的完整声明。"""

    root: Path
    script: Path | None  # 绝对路径，已校验在 root 内且是 .py；纯导出技能（无脚本）为 None
    args: tuple[str, ...]
    cache_args: tuple[str, ...]
    artifacts: tuple[str, ...]  # 相对 root 的模板
    # 知识型技能的回复导出格式（xlsx/docx/pdf）。声明了它、没声明 script 的技能
    # 不再被当成"无法执行"——对话收口后把回复文本转成文件落产物库。
    export: tuple[str, ...]
    input_pattern: re.Pattern[str]
    input_hint: str
    timeout_seconds: int
    source: str  # "manifest" | "legacy-run.py"

    def matches(self, content: str) -> bool:
        value = content.strip()
        if not value:
            return False
        # 导出契约（script=None）的输入是自由对话：不受 _MAX_INPUT_LEN 限制——
        # 用户可能贴一整段需求让技能出用例，那正是要导出成产物的内容。
        if self.script is None:
            return True
        if len(value) > _MAX_INPUT_LEN:
            return False
        return bool(self.input_pattern.fullmatch(value))

    def render(self, template: str, value: str) -> str:
        return template.replace(INPUT_TOKEN, value)


def _contract_dir(skill: Skill) -> Path | None:
    """找到声明了运行契约的目录（自身或祖先），且必须落在 uploads/skills 内。

    三种锚点任一即认定：prism.skill.json（显式契约）、run.py（legacy 可执行）、
    SKILL.md（纯知识型技能——导出能力是平台通用功能，任何装好的技能默认
    都有资格把回复导出成产物，不该要求仓库自己写 manifest）。
    """
    if not skill.install_path:
        return None
    root = Path(skill.install_path).resolve()
    allowed = Path(settings.UPLOAD_DIR, "skills").resolve()
    try:
        root.relative_to(allowed)
    except ValueError:
        return None
    for candidate in (root, *root.parents):
        try:
            candidate.relative_to(allowed)
        except ValueError:
            break
        if (
            (candidate / MANIFEST_NAME).is_file()
            or (candidate / "run.py").is_file()
            or (candidate / "SKILL.md").is_file()
            or (candidate / "skill.md").is_file()
        ):
            return candidate
    return None


def _inside(root: Path, relative: str) -> Path | None:
    """把契约里的相对路径解析到 root 内，越界（`..` / 绝对路径 / 盘符）返回 None。"""
    if not relative or not isinstance(relative, str):
        return None
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _load_manifest(root: Path) -> tuple[dict | None, str]:
    """读 prism.skill.json；返回 (原始 dict, 失败原因)。没有该文件时返回 (None, "")。"""
    path = root / MANIFEST_NAME
    if not path.is_file():
        return None, ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{MANIFEST_NAME} 解析失败：{exc}"
    if not isinstance(raw, dict):
        return None, f"{MANIFEST_NAME} 顶层必须是对象"
    return raw, ""


def _str_list(raw: object, *, limit: int) -> list[str] | None:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > limit:
        return None
    if any(not isinstance(x, str) or len(x) > 512 for x in raw):
        return None
    return list(raw)


def load_contract(skill: Skill) -> tuple[SkillContract | None, str]:
    """解析技能的运行契约。

    返回 ``(contract, reason)``：contract 为 None 时 reason 是可直接给用户看的原因
    （"没有 prism.skill.json 也没有 run.py"、字段非法等）。**不要**把 reason 咽掉——
    "引用了技能却什么都没发生"是这类功能最难查的形态。

    三种合法形态：
    - 可执行契约：声明 script（或仓库根有 run.py 走 legacy 内置契约）；
    - 导出契约：只声明 export（xlsx/docx/pdf/xmind），没有 script——纯知识型
      技能对话收口后把回复转成文件落产物库；
    - **隐式导出契约**：只有 SKILL.md、什么都没声明的技能。导出是平台通用能力，
      新装的技能零配置即可在聊天里导出回复（格式清单由 resolve_export_formats
      按优先级给出），不再要求仓库自己写 manifest。
    """
    root = _contract_dir(skill)
    if root is None:
        return None, f"技能目录里既没有 {MANIFEST_NAME} 也没有 SKILL.md/run.py，无法直接执行"

    raw, err = _load_manifest(root)
    if err:
        return None, err
    source = "manifest" if raw is not None else "legacy-run.py"
    if raw is None:
        raw = _LEGACY_FUND_CONTRACT

    # export 契约先于 script 校验：声明了 export 且没声明 script 的清单是合法的
    # 知识型技能，不应再因为 run.py 不存在被打回。declared_export 为 None 表示
    # 清单没写 export 字段（或写了非法值）——纯知识型技能走下面的隐式导出契约。
    declared_export = raw.get("export") if isinstance(raw.get("export"), list) else None
    if raw.get("export") is not None and declared_export is None:
        return None, f"{MANIFEST_NAME} 的 export 必须是字符串数组"
    if raw is not _LEGACY_FUND_CONTRACT and not raw.get("script"):
        if declared_export is not None:
            if len(declared_export) > _MAX_ARTIFACTS:
                return None, f"{MANIFEST_NAME} 的 export 不能超过 {_MAX_ARTIFACTS} 项"
            if any(not isinstance(x, str) or x.lower() not in _EXPORT_FORMATS for x in declared_export):
                return None, f"{MANIFEST_NAME} 的 export 只支持 {'/'.join(sorted(_EXPORT_FORMATS))}"
        # export 契约的 input 默认放行任意输入：知识型技能就是普通对话，
        # 不该再要求"输入长得像 6 位基金代码"才能触发。
        spec = raw.get("input") if isinstance(raw.get("input"), dict) else {}
        pattern_src = spec.get("pattern") or r".+"
        if not isinstance(pattern_src, str) or len(pattern_src) > _MAX_PATTERN_LEN:
            return None, f"{MANIFEST_NAME} 的 input.pattern 必须是不超过 {_MAX_PATTERN_LEN} 字的字符串"
        try:
            pattern = re.compile(pattern_src, re.DOTALL)
        except re.error as exc:
            return None, f"{MANIFEST_NAME} 的 input.pattern 不是合法正则：{exc}"
        formats = tuple(x.lower() for x in declared_export)
        hint = spec.get("hint")
        if not isinstance(hint, str) or not hint.strip():
            hint = (
                "任意输入（回复将自动导出为 " + "/".join(formats) + " 产物）"
                if formats
                else "任意输入（回复可导出为产物文件，格式跟随平台/技能配置）"
            )
        return (
            SkillContract(
                root=root,
                script=None,
                args=(),
                cache_args=(),
                artifacts=(),
                export=formats,
                input_pattern=pattern,
                input_hint=hint.strip(),
                timeout_seconds=MAX_RUNTIME_SECONDS,
                source=source,
            ),
            "",
        )

    script = _inside(root, raw.get("script") or "run.py")
    if script is None or not script.is_file():
        # 清单**显式声明**了 script 却越界（`..` 逃逸）或文件不存在 → 属配置错误，
        # 必须回一句能读的原因，不能静默降级：否则"清单写错"和"指向目录外的脚本"
        # 都会变成静默成功，与 test_skill_contract 钉住的防线冲突。
        if raw is not _LEGACY_FUND_CONTRACT and raw.get("script"):
            return None, f"{MANIFEST_NAME} 的 script 必须指向技能目录内已存在的文件"
        # 未显式声明（legacy 契约或只有 SKILL.md 的技能）：降级成纯知识型技能的隐式
        # 导出契约，而不是把整个技能判死。导出格式为空 = 完全跟随全局默认。
        return (
            SkillContract(
                root=root,
                script=None,
                args=(),
                cache_args=(),
                artifacts=(),
                export=(),
                input_pattern=re.compile(r".+", re.DOTALL),
                input_hint="任意输入（回复可导出为产物文件）",
                timeout_seconds=MAX_RUNTIME_SECONDS,
                source=source,
            ),
            "",
        )
    if script.suffix.lower() != ".py":
        # 解释器恒为平台自己的 python，契约只能指定被执行的脚本——不让导入的仓库
        # 自选可执行文件，避免把"跑一段仓库里的 Python"扩大成"跑任意命令"。
        return None, f"{MANIFEST_NAME} 的 script 目前只支持 .py 入口"

    args = _str_list(raw.get("args"), limit=_MAX_ARGS)
    cache_args = _str_list(raw.get("cache_args"), limit=_MAX_ARGS)
    artifacts = _str_list(raw.get("artifacts"), limit=_MAX_ARTIFACTS)
    if args is None or cache_args is None or artifacts is None:
        return None, f"{MANIFEST_NAME} 的 args / cache_args / artifacts 必须是字符串数组"
    for template in artifacts:
        # 模板里的占位符先替成安全字符再校验，否则 `{input}` 本身会干扰路径解析
        if _inside(root, template.replace(INPUT_TOKEN, "x")) is None:
            return None, f"{MANIFEST_NAME} 的 artifacts 不能指向技能目录之外：{template}"

    spec = raw.get("input") if isinstance(raw.get("input"), dict) else {}
    pattern_src = spec.get("pattern") or FUND_CODE.pattern
    if not isinstance(pattern_src, str) or len(pattern_src) > _MAX_PATTERN_LEN:
        return None, f"{MANIFEST_NAME} 的 input.pattern 必须是不超过 {_MAX_PATTERN_LEN} 字的字符串"
    try:
        # 正则来自导入的仓库，理论上可构造灾难性回溯；输入长度已封顶在
        # _MAX_INPUT_LEN，且我们本来就要执行该仓库的 Python 代码，
        # 相较之下这不是新增的风险面。
        pattern = re.compile(pattern_src)
    except re.error as exc:
        return None, f"{MANIFEST_NAME} 的 input.pattern 不是合法正则：{exc}"

    hint = spec.get("hint")
    if not isinstance(hint, str) or not hint.strip():
        hint = f"符合 {pattern_src} 的输入"

    timeout = raw.get("timeout_seconds", MAX_RUNTIME_SECONDS)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= MAX_RUNTIME_SECONDS:
        return None, f"{MANIFEST_NAME} 的 timeout_seconds 必须是 1~{MAX_RUNTIME_SECONDS} 的整数"

    return (
        SkillContract(
            root=root,
            script=script,
            args=tuple(args),
            cache_args=tuple(cache_args),
            artifacts=tuple(artifacts),
            export=(),
            input_pattern=pattern,
            input_hint=hint.strip(),
            timeout_seconds=timeout,
            source=source,
        ),
        "",
    )


def can_execute(skill: Skill, content: str) -> bool:
    """技能声明了可执行契约，且这次输入符合它声明的输入形态。"""
    contract, _ = load_contract(skill)
    return contract is not None and contract.matches(content)


def _discard(future: asyncio.Future) -> None:
    """吞掉被放弃的 readline：没人再 await 它，不取一下 asyncio 会刷 never-retrieved。"""
    if not future.cancelled():
        with suppress(BaseException):
            future.exception()


async def _run_process(
    args: list[str], cwd: Path, *, timeout: int = MAX_RUNTIME_SECONDS,
    status: dict | None = None, extra_env: dict[str, str] | None = None
) -> AsyncGenerator[str, None]:
    """逐行流式跑子进程：读到一行就 yield 一行，不等进程退出。

    这里刻意**不用** ``subprocess.run``：它要等进程结束才交出 stdout，于是技能
    整段跑完前一个字都流不出去，聊天窗口只能一直挂在「思考中」，跑完再一次性刷屏。
    技能动辄几分钟（取数走远端行情接口），那段空白里用户无法分辨是在干活还是卡死。

    也刻意**不用** ``asyncio.create_subprocess_exec``：uvicorn 带 ``--reload``
    启动时会在 Windows 上把事件循环换成 WindowsSelectorEventLoop
    （见 uvicorn/loops/asyncio.py），那种循环上创建子进程会直接抛
    NotImplementedError。放到线程里做阻塞 readline 则不挑平台、不挑事件循环。
    """
    # 技能是用户从 git 导入的第三方代码：环境里不能有 SECRET_KEY / DATABASE_URL。
    env = build_child_env()
    # Skills run as headless server jobs.  The browser override prevents an
    # imported script's optional webbrowser.open() call from launching Windows UI.
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        # 子进程的 stdout 是管道而非终端时，Python 默认按块缓冲：攒满 8KB 或进程
        # 退出才吐字节。少了这一行，上面逐行读也白读 —— 技能的进度行照旧要等到
        # 最后才整坨到达。子进程再起孙进程时环境变量会继承，所以这一层就够。
        "PYTHONUNBUFFERED": "1",
        "PRISM_HEADLESS": "1",
        "BROWSER": f'"{sys.executable}" -c "pass" %s',
    })
    if extra_env:
        env.update(extra_env)

    # §1.2 沙箱：资源上限（CPU/内存/进程数/单文件）+ 一次性 scratch 目录，
    # 并把 TEMP/HOME 都指过去 —— 第三方代码因此没有家目录可读。
    # 未启用或 OS 不给能力时为 None，退回裸 Popen（沙箱是加固，不是执行的前置条件）。
    sandbox = skill_sandbox.begin(cwd)
    if sandbox is not None:
        env.update(sandbox.env_overlay())

    loop = asyncio.get_running_loop()
    proc = subprocess.Popen(
        args,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **(sandbox.spawn_kwargs() if sandbox is not None else {}),
    )
    if sandbox is not None:
        sandbox.adopt(proc)
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    timed_out = False
    code = 0
    # 同一个 readline 要跨多次超时切片存活，否则每切一次就并发多开一次读，行会串。
    pending: asyncio.Future[str] | None = None
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            if pending is None:
                pending = loop.run_in_executor(None, proc.stdout.readline)
            try:
                raw = await asyncio.wait_for(
                    asyncio.shield(pending), timeout=min(remaining, _READ_SLICE_SECONDS)
                )
            except asyncio.TimeoutError:
                continue  # 子进程这会儿没话说，回去重算总超时
            pending = None
            if not raw:
                break  # stdout EOF：进程已退出或即将退出
            line = raw.rstrip()
            if line:
                yield line
        if not timed_out:
            try:
                code = await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=30)
            except asyncio.TimeoutError:
                timed_out = True
    finally:
        # 超时、客户端断开、上游取消都会走到这里。此前用 subprocess.run 时取消只是
        # 丢掉等待、子进程仍在后台跑到底，"停止"按钮等于没按。
        if proc.poll() is None:
            if sandbox is not None:
                # 整棵树一起收：技能起的孙进程不跟着走就会变成占内存的孤儿。
                sandbox.terminate(proc)
            else:
                with suppress(OSError):
                    proc.kill()  # 杀掉后管道自然 EOF，卡在 readline 的线程会自行返回
        if pending is not None:
            pending.add_done_callback(_discard)
        else:
            with suppress(OSError):
                proc.stdout.close()
        if sandbox is not None:
            # 关 Job 句柄（KILL_ON_JOB_CLOSE 连带收尾）并烧掉 scratch 目录。
            sandbox.close()

    if timed_out:
        if status is not None:
            status["returncode"] = -1
        yield "执行超时，已终止任务。"
        return
    if code != 0:
        yield f"执行失败，退出码 {code}。"
    if status is not None:
        status["returncode"] = code


async def _ensure_runtime(root: Path) -> AsyncGenerator[str, None]:
    """Install declared dependencies into an isolated per-skill target directory."""
    requirements = root / "requirements.txt"
    if not requirements.is_file():
        return
    package_dir = root / ".prism-packages"
    marker = package_dir / ".requirements.sha256"
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    installed = marker.read_text(encoding="ascii").strip() if marker.is_file() else ""
    if installed != digest:
        yield "正在安装技能依赖..."
        package_dir.mkdir(parents=True, exist_ok=True)
        status: dict = {}
        async for line in _run_process(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--target",
                str(package_dir),
                "-r",
                str(requirements),
            ],
            root,
            status=status,
        ):
            yield line
        if status.get("returncode", 1) == 0:
            marker.write_text(digest, encoding="ascii")
        else:
            raise RuntimeError("技能依赖安装失败")


def _safe_component(name: str) -> str:
    """把产物文件名收成单一路径段，供拷贝到 uploads/artifacts 时用。"""
    cleaned = re.sub(r"[^A-Za-z0-9._一-鿿-]", "_", Path(name).name).strip("._")
    return cleaned[:120] or "artifact"


async def execute_skill(
    db: AsyncSession, skill_id: int, content: str, session_id: int
) -> AsyncGenerator[str, None]:
    """按技能自己声明的契约执行它，并把声明的产物落库成 SkillArtifact。

    导出契约（contract.script is None）不走子进程：这里只发一句识别提示，
    真正的产物生成在 chat 收口拿到模型回复后由 export_session_reply 完成——
    知识型技能没有"运行结果"，可导出的素材是那一轮的回复文本本身。
    """
    skill = await db.get(Skill, skill_id)
    if not skill:
        yield "技能不存在，已回退到模型对话。"
        return
    contract, reason = load_contract(skill)
    if contract is None:
        yield f"技能 {skill.name} 无法直接执行（{reason}），已回退到模型对话。"
        return
    value = content.strip()
    if not contract.matches(value):
        yield f"技能 {skill.name} 需要的输入是「{contract.input_hint}」，本次输入不符，已回退到模型对话。"
        return

    if contract.script is None:
        yield (
            f"已识别技能 {skill.name}（导出模式：本轮回复完成后将自动导出为 "
            f"{'/'.join(contract.export)} 产物）。"
        )
        return

    started = time.perf_counter()
    yield f"已识别技能 {skill.name}，开始执行：{value}"
    async for line in _ensure_runtime(contract.root):
        yield line

    package_dir = contract.root / ".prism-packages"
    python_path = str(package_dir)
    existing_path = os.environ.get("PYTHONPATH")
    if existing_path:
        python_path += os.pathsep + existing_path

    # 声明的产物路径必须在替换掉真实输入后**再**校验一次：input.pattern 由导入的仓库
    # 自己写，允许 `..` 之类字符的正则会让渲染后的路径逃出技能目录。
    targets: list[Path] = []
    for template in contract.artifacts:
        resolved = _inside(contract.root, contract.render(template, value))
        if resolved is None:
            yield f"技能声明的产物路径越界，已终止：{template}"
            raise RuntimeError("技能产物路径越界")
        targets.append(resolved)

    run_args = [sys.executable, str(contract.script)]
    run_args += [contract.render(a, value) for a in contract.args]
    # 产物齐备时追加契约声明的"复用缓存"参数（基金技能即 --skip-fetch）。
    if targets and all(p.is_file() for p in targets):
        run_args += [contract.render(a, value) for a in contract.cache_args]

    process_status: dict = {}
    async for line in _run_process(
        run_args,
        contract.root,
        timeout=contract.timeout_seconds,
        extra_env={"PYTHONPATH": python_path},
        status=process_status,
    ):
        yield line
    if process_status.get("returncode", 1) != 0:
        raise RuntimeError("技能运行失败")

    artifact_dir = Path(settings.UPLOAD_DIR, "artifacts")
    duration_ms = round((time.perf_counter() - started) * 1000)
    saved: list[str] = []
    for resolved in targets:
        if not resolved.is_file():
            raise FileNotFoundError(f"未找到技能声明的产物：{resolved.name}")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        filename = _safe_component(resolved.name)
        target = artifact_dir / f"art_{os.urandom(4).hex()}_{filename}"
        shutil.copyfile(resolved, target)
        db.add(
            SkillArtifact(
                skill_id=skill.id,
                session_id=session_id,
                filename=filename,
                file_path=str(target),
                size_bytes=target.stat().st_size,
                content_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
                generation_duration_ms=duration_ms,
            )
        )
        saved.append(filename)
    if saved:
        await db.flush()
        yield f"报告已生成并存入 Skills 产物库：{'、'.join(saved)}"
    else:
        yield f"技能 {skill.name} 执行完成（该技能未声明产物文件）。"


async def export_session_reply(
    db: AsyncSession,
    skill_id: int,
    reply: str,
    session_id: int,
    duration_ms: int,
    formats: list[str] | None = None,
) -> tuple[list[dict], list[str]]:
    """把一轮对话的最终回复按技能的导出契约转成产物落库。

    由 chat 收口路径调用（流式/非流式各自调用一次）。``formats`` 是本次请求
    确认弹框里最终勾选的清单——给了就整体覆盖配置的默认；None 按优先级
    （技能覆盖 > manifest 声明 > 全局默认）算出的清单走。

    返回 (落库产物, 失败说明)，失败说明由调用方接进回复，不静默。

    产物元素给 {id, filename, size_bytes, content_type}：**id 是关键**——前端
    产物卡片要靠它拉预览与下载，只回文件名的话卡片点不开。字段取得与
    ``GET /skills/artifacts`` 列表同形，前端两个数据源用同一套渲染逻辑。
    （注：不返回 kind——列表端点也没有它，只有详情端点算；
    在这里额外造一份会让「刚生成」与「刷新后」两种卡片形状不一致。）
    """
    from app.services.skill_export import export_reply

    skill = await db.get(Skill, skill_id)
    if not skill:
        return [], ["技能不存在"]
    contract, reason = load_contract(skill)
    if contract is None or contract.script is not None:
        return [], [reason or "该技能不支持回复导出"]

    if formats is not None:
        chosen = [f.strip().lower() for f in formats if isinstance(f, str) and f.strip()]
    else:
        default = await get_export_default_formats(db)
        chosen = list(resolve_export_formats(contract, skill.export_override, default))
    if not chosen:
        return [], ["本次未勾选任何导出格式"]
    produced, errors = export_reply(reply, chosen, title=skill.name)
    artifact_dir = Path(settings.UPLOAD_DIR, "artifacts")
    rows: list[SkillArtifact] = []
    for item in produced:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        filename = _safe_component(item["filename"])
        target = artifact_dir / f"art_{os.urandom(4).hex()}_{filename}"
        target.write_bytes(item["data"])
        row = SkillArtifact(
            skill_id=skill.id,
            session_id=session_id,
            filename=filename,
            file_path=str(target),
            size_bytes=len(item["data"]),
            content_type=item["content_type"],
            generation_duration_ms=duration_ms,
        )
        db.add(row)
        rows.append(row)
    if rows:
        # flush 之后主键才落定。无需逐条 flush：一次 flush 会给本批全部行分配 id。
        await db.flush()
    saved = [
        {
            "id": r.id,
            "filename": r.filename,
            "size_bytes": r.size_bytes,
            "content_type": r.content_type,
        }
        for r in rows
    ]
    return saved, errors


@dataclass(frozen=True)
class SkillResolution:
    """一次对话里"技能引用"的解析结果。"""

    skill: Skill | None
    # 被引用、本可执行、但这次输入没对上的技能 → (名称, 输入提示)。
    # 必须回传给对话层：否则"引用了技能却直接走模型闲聊"是彻底静默的，
    # 用户只会觉得技能没生效，而看不到"输入形态不对"这个真正的原因。
    hints: tuple[tuple[str, str], ...] = ()
    # 命中的导出契约技能在本次对话里**实际生效**的导出格式清单（按
    # resolve_export_formats 的优先级算好）。可执行技能/普通对话为空元组。
    export_formats: tuple[str, ...] = ()


EXPORT_DEFAULT_KEY = "skills.export_default_formats"
# 全局默认（用户还没在界面上配置过时的出厂值）：测试平台的高频产物，四格式全出。
_EXPORT_DEFAULT_FALLBACK = ("xlsx", "docx", "pdf", "xmind")


async def get_export_default_formats(db: AsyncSession) -> tuple[str, ...]:
    """读全局默认导出格式（app_settings 表；没配置过返回出厂默认四格式）。"""
    import json as _json

    from app.models.ai import AppSetting

    row = await db.scalar(select(AppSetting).where(AppSetting.key == EXPORT_DEFAULT_KEY))
    if row is None or not row.value:
        return _EXPORT_DEFAULT_FALLBACK
    try:
        parsed = _json.loads(row.value)
    except ValueError:
        return _EXPORT_DEFAULT_FALLBACK
    if not isinstance(parsed, list):
        return _EXPORT_DEFAULT_FALLBACK
    return tuple(x for x in parsed if isinstance(x, str) and x.lower() in _EXPORT_FORMATS)


def resolve_export_formats(
    contract: SkillContract | None, override_raw: str | None, default: tuple[str, ...]
) -> tuple[str, ...]:
    """算一个技能本次对话实际生效的导出格式清单。

    优先级（高→低）：
    1. 技能级覆盖 export_override（DB，JSON 数组；空数组 = 明确禁用导出）；
    2. 技能 manifest 里声明的 export；
    3. 全局默认（app_settings，没配过即出厂四格式）。

    可执行契约（script 非 None）恒为空：它的产物由脚本自己产出，不走回复导出。
    """
    if contract is None or contract.script is not None:
        return ()
    override = parse_override(override_raw)
    if override is not None:
        return tuple(f for f in override if f in _EXPORT_FORMATS)
    if contract.export:
        return contract.export
    return default


def parse_override(raw: str | None) -> list[str] | None:
    """把 DB 里的 export_override JSON 解回**小写**格式数组。

    返回 None = 没配置（跟随默认）；[] = 明确禁用。坏 JSON/非数组一律当没配置，
    值来自 DB，宁可降级也不让对话炸掉。market._parse_override 是它的旧副本，
    现已改为直接转调这里——一处解析，两处受益。
    """
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    return [x.lower() for x in parsed if isinstance(x, str) and x.strip()]


def normalize_export_formats(formats: list[str]) -> list[str]:
    """把请求里勾选的格式清单清洗成小写、去空白、去重保序。

    格式名不合法时抛 BadRequestError——这是给 **API 端点**用的入口校验
    （export-reply / export-preview / export-default / rename 四处共用）；
    解析 DB 存量值请走 parse_override（坏值降级，不抛）。
    """
    from app.core.exceptions import BadRequestError

    cleaned: dict[str, None] = {}
    for f in formats:
        if not isinstance(f, str) or not f.strip():
            continue
        f = f.strip().lower()
        if f not in _EXPORT_FORMATS:
            raise BadRequestError(
                f"不支持的导出格式：{f}（支持 xlsx/docx/pdf/xmind）"
            )
        cleaned.setdefault(f)
    return list(cleaned)


async def resolve_skill_run(
    db: AsyncSession, names: list[str] | None, content: str
) -> SkillResolution:
    """一次查询同时得出「跑哪个技能」与「哪些技能因输入不符没跑」。"""
    if not names:
        return SkillResolution(skill=None)
    rows = await db.execute(
        select(Skill).where(Skill.name.in_(names), Skill.status == "installed")
    )
    hints: list[tuple[str, str]] = []
    default_formats: tuple[str, ...] | None = None
    for skill in rows.scalars().all():
        contract, _ = load_contract(skill)
        if contract is None:
            continue
        if contract.matches(content):
            formats: tuple[str, ...] = ()
            if contract.script is None:
                if default_formats is None:
                    default_formats = await get_export_default_formats(db)
                formats = resolve_export_formats(contract, skill.export_override, default_formats)
            return SkillResolution(skill=skill, export_formats=formats)
        hints.append((skill.name, contract.input_hint))
    return SkillResolution(skill=None, hints=tuple(hints))
