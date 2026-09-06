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
from app.core.child_env import build_child_env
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
    script: Path  # 绝对路径，已校验在 root 内且是 .py
    args: tuple[str, ...]
    cache_args: tuple[str, ...]
    artifacts: tuple[str, ...]  # 相对 root 的模板
    input_pattern: re.Pattern[str]
    input_hint: str
    timeout_seconds: int
    source: str  # "manifest" | "legacy-run.py"

    def matches(self, content: str) -> bool:
        value = content.strip()
        if not value or len(value) > _MAX_INPUT_LEN:
            return False
        return bool(self.input_pattern.fullmatch(value))

    def render(self, template: str, value: str) -> str:
        return template.replace(INPUT_TOKEN, value)


def _contract_dir(skill: Skill) -> Path | None:
    """找到声明了运行契约的目录（自身或祖先），且必须落在 uploads/skills 内。"""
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
        if (candidate / MANIFEST_NAME).is_file() or (candidate / "run.py").is_file():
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
    """
    root = _contract_dir(skill)
    if root is None:
        return None, f"技能目录里既没有 {MANIFEST_NAME} 也没有 run.py，无法直接执行"

    raw, err = _load_manifest(root)
    if err:
        return None, err
    source = "manifest" if raw is not None else "legacy-run.py"
    if raw is None:
        raw = _LEGACY_FUND_CONTRACT

    script = _inside(root, raw.get("script") or "run.py")
    if script is None or not script.is_file():
        return None, f"{MANIFEST_NAME} 的 script 必须指向技能目录内已存在的文件"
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
    )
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
            with suppress(OSError):
                proc.kill()  # 杀掉后管道自然 EOF，卡在 readline 的线程会自行返回
        if pending is not None:
            pending.add_done_callback(_discard)
        else:
            with suppress(OSError):
                proc.stdout.close()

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
    """按技能自己声明的契约执行它，并把声明的产物落库成 SkillArtifact。"""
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


@dataclass(frozen=True)
class SkillResolution:
    """一次对话里"技能引用"的解析结果。"""

    skill: Skill | None
    # 被引用、本可执行、但这次输入没对上的技能 → (名称, 输入提示)。
    # 必须回传给对话层：否则"引用了技能却直接走模型闲聊"是彻底静默的，
    # 用户只会觉得技能没生效，而看不到"输入形态不对"这个真正的原因。
    hints: tuple[tuple[str, str], ...] = ()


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
    for skill in rows.scalars().all():
        contract, _ = load_contract(skill)
        if contract is None:
            continue
        if contract.matches(content):
            return SkillResolution(skill=skill)
        hints.append((skill.name, contract.input_hint))
    return SkillResolution(skill=None, hints=tuple(hints))
