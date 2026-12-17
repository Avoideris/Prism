"""Controlled execution for imported skills that declare a Prism run contract."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core import skill_sandbox
from app.core.child_env import build_child_env
from app.models.ai import Skill, SkillArtifact, SkillRun

FUND_CODE = re.compile(r"^[0-9]{6}$")
MAX_RUNTIME_SECONDS = 30 * 60
# 读管道的最长阻塞切片：只用来周期回事件循环重算超时/响应取消，与"多久出一行"无关。
_READ_SLICE_SECONDS = 1.0

# 技能子进程的 readline 是阻塞读，每个在跑的技能占一个线程直到下一行，单次上限达 30 分钟。
# 给技能独立线程池，避免长阻塞占满默认执行器拖垮全应用。守护线程，随进程退出。
_READ_EXECUTOR = ThreadPoolExecutor(max_workers=32, thread_name_prefix="skill-readline")

# 技能运行契约文件名。独立 JSON 而非塞进 SKILL.md front-matter：契约要起进程、必须严格校验，
# 与喂模型的 SKILL.md 正文口径不同。
MANIFEST_NAME = "prism.skill.json"
# 输入占位符。用字面量替换而非 str.format：模板来自导入仓库，format 会把正文任何 {} 当字段。
INPUT_TOKEN = "{input}"
_MAX_PATTERN_LEN = 200
_MAX_INPUT_LEN = 200
_MAX_ARGS = 32
_MAX_ARTIFACTS = 16
# export 契约支持的格式，与 skill_export.EXPORTERS 一一对应。
_EXPORT_FORMATS = frozenset({"pptx", "xlsx", "docx", "pdf", "xmind"})

# 未声明契约但仓库根有 run.py 时套用的内置契约（基金技能历史行为）。放 prism.skill.json 即可覆盖。
_LEGACY_FUND_CONTRACT = {
    "script": "run.py",
    "args": [INPUT_TOKEN, "--no-browser"],
    # 产物已存在时追加：产物即本地缓存，重跑取数会干等远端行情接口几分钟。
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
    # 知识型技能的回复导出格式；声明了它、没声明 script 的技能对话收口后把回复转文件落产物库。
    export: tuple[str, ...]
    input_pattern: re.Pattern[str]
    input_hint: str
    timeout_seconds: int
    source: str  # "manifest" | "legacy-run.py"
    parameters: tuple[dict, ...] = ()

    def matches(self, content: str) -> bool:
        value = content.strip()
        if not value:
            return False
        # 导出契约（script=None）输入是自由对话：不受 _MAX_INPUT_LEN 限制。
        if self.script is None:
            return True
        if len(value) > _MAX_INPUT_LEN:
            return False
        return bool(self.input_pattern.fullmatch(value))

    def render(self, template: str, value: str) -> str:
        return template.replace(INPUT_TOKEN, value)


def _contract_dir(skill: Skill) -> Path | None:
    """找到声明了运行契约的目录（自身或祖先），必须落在 uploads/skills 内。

    三种锚点任一即认定：prism.skill.json、run.py、SKILL.md（纯知识型技能默认有资格导出产物）。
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


_PARAM_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_PARAM_TYPES = {"string", "integer", "number", "boolean", "select"}


def _parse_parameters(raw: object) -> tuple[dict, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 16:
        return None
    result = []
    names = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        name, kind = item.get("name"), item.get("type", "string")
        if not isinstance(name, str) or not _PARAM_NAME.fullmatch(name) or name in names or kind not in _PARAM_TYPES:
            return None
        label = item.get("label", name)
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            return None
        param = {"name": name, "type": kind, "label": label.strip(), "required": bool(item.get("required", True))}
        hint = item.get("hint")
        if hint is not None:
            if not isinstance(hint, str) or len(hint) > 240:
                return None
            param["hint"] = hint
        pattern = item.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or len(pattern) > _MAX_PATTERN_LEN:
                return None
            try:
                re.compile(pattern)
            except re.error:
                return None
            param["pattern"] = pattern
        if kind == "select":
            options = item.get("options")
            if not isinstance(options, list) or not 1 <= len(options) <= 100 or any(not isinstance(x, str) or len(x) > 128 for x in options):
                return None
            param["options"] = options
        param["sensitive"] = bool(item.get("sensitive", False))
        names.add(name)
        result.append(param)
    return tuple(result)


def validate_parameters(contract: SkillContract, values: dict | None) -> tuple[dict[str, str] | None, str]:
    if not contract.parameters:
        return {}, ""
    if not isinstance(values, dict):
        return None, "请填写技能要求的参数"
    allowed = {p["name"] for p in contract.parameters}
    if set(values) - allowed:
        return None, "包含未声明的技能参数"
    clean: dict[str, str] = {}
    for param in contract.parameters:
        name = param["name"]
        value = values.get(name, "")
        if not isinstance(value, str) or len(value) > 512:
            return None, f"参数「{param['label']}」格式不正确"
        if not value and param["required"]:
            return None, f"请填写参数「{param['label']}」"
        if value and param["type"] == "integer":
            try:
                int(value)
            except ValueError:
                return None, f"参数「{param['label']}」必须是整数"
        if value and param["type"] == "number":
            try:
                float(value)
            except ValueError:
                return None, f"参数「{param['label']}」必须是数字"
        if value and param["type"] == "boolean" and value not in {"true", "false"}:
            return None, f"参数「{param['label']}」必须是 true 或 false"
        if value and param["type"] == "select" and value not in param["options"]:
            return None, f"参数「{param['label']}」不是有效选项"
        if value and param.get("pattern") and not re.fullmatch(param["pattern"], value):
            return None, f"参数「{param['label']}」格式不符合要求"
        clean[name] = value
    return clean, ""


def load_contract(skill: Skill) -> tuple[SkillContract | None, str]:
    """解析技能的运行契约。返回 ``(contract, reason)``：contract 为 None 时 reason 可直接给用户看。

    三种合法形态：
    - 可执行契约：声明 script（或仓库根有 run.py 走 legacy 内置契约）；
    - 导出契约：只声明 export，无 script（知识型技能对话收口后把回复转文件落产物库）；
    - 隐式导出契约：只有 SKILL.md、什么都没声明的技能，零配置即可导出回复。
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

    # export 契约先于 script 校验：声明了 export 且没 script 的清单是合法知识型技能。
    # declared_export 为 None 表示清单没写 export（或写了非法值）。
    declared_export = raw.get("export") if isinstance(raw.get("export"), list) else None
    if raw.get("export") is not None and declared_export is None:
        return None, f"{MANIFEST_NAME} 的 export 必须是字符串数组"
    if raw is not _LEGACY_FUND_CONTRACT and not raw.get("script"):
        if declared_export is not None:
            if len(declared_export) > _MAX_ARTIFACTS:
                return None, f"{MANIFEST_NAME} 的 export 不能超过 {_MAX_ARTIFACTS} 项"
            if any(not isinstance(x, str) or x.lower() not in _EXPORT_FORMATS for x in declared_export):
                return None, f"{MANIFEST_NAME} 的 export 只支持 {'/'.join(sorted(_EXPORT_FORMATS))}"
        # export 契约的 input 默认放行任意输入（知识型技能就是普通对话）。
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
        # 显式声明的 script 越界或不存在 → 配置错误，必须回可读原因、不能静默降级。
        if raw is not _LEGACY_FUND_CONTRACT and raw.get("script"):
            return None, f"{MANIFEST_NAME} 的 script 必须指向技能目录内已存在的文件"
        # 未显式声明（legacy 或只有 SKILL.md）：降级成隐式导出契约而非判死。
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
        # 解释器恒为平台 python，契约只能指定脚本，避免把"跑仓库 Python"扩成"跑任意命令"。
        return None, f"{MANIFEST_NAME} 的 script 目前只支持 .py 入口"

    args = _str_list(raw.get("args"), limit=_MAX_ARGS)
    cache_args = _str_list(raw.get("cache_args"), limit=_MAX_ARGS)
    artifacts = _str_list(raw.get("artifacts"), limit=_MAX_ARTIFACTS)
    if args is None or cache_args is None or artifacts is None:
        return None, f"{MANIFEST_NAME} 的 args / cache_args / artifacts 必须是字符串数组"
    for template in artifacts:
        # 占位符先替成安全字符再校验，否则 {input} 本身会干扰路径解析
        if _inside(root, template.replace(INPUT_TOKEN, "x")) is None:
            return None, f"{MANIFEST_NAME} 的 artifacts 不能指向技能目录之外：{template}"

    spec = raw.get("input") if isinstance(raw.get("input"), dict) else {}
    pattern_src = spec.get("pattern") or FUND_CODE.pattern
    if not isinstance(pattern_src, str) or len(pattern_src) > _MAX_PATTERN_LEN:
        return None, f"{MANIFEST_NAME} 的 input.pattern 必须是不超过 {_MAX_PATTERN_LEN} 字的字符串"
    try:
        # 正则来自导入仓库，理论上可构造灾难性回溯，但输入长度已封顶、且本就要执行其 Python。
        pattern = re.compile(pattern_src)
    except re.error as exc:
        return None, f"{MANIFEST_NAME} 的 input.pattern 不是合法正则：{exc}"

    hint = spec.get("hint")
    if not isinstance(hint, str) or not hint.strip():
        hint = f"符合 {pattern_src} 的输入"
    parameters = _parse_parameters(raw.get("parameters"))
    if parameters is None:
        return None, f"{MANIFEST_NAME} 的 parameters 格式无效"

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
            parameters=parameters,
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
    """逐行流式跑子进程：读到一行就 yield，不等进程退出。

    不用 subprocess.run（要等进程结束才交出 stdout，技能动辄几分钟、期间聊天窗一直挂着）。
    也不用 asyncio.create_subprocess_exec（uvicorn --reload 在 Windows 上换成
    WindowsSelectorEventLoop，在其上建子进程会抛 NotImplementedError）。放线程里做阻塞 readline。
    """
    # 技能是用户从 git 导入的第三方代码：环境里不能有 SECRET_KEY / DATABASE_URL。
    env = build_child_env()
    # Skills run as headless server jobs.  The browser override prevents an
    # imported script's optional webbrowser.open() call from launching Windows UI.
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        # stdout 是管道时 Python 默认块缓冲，少这一行逐行读也白读。孙进程继承此变量。
        "PYTHONUNBUFFERED": "1",
        "PRISM_HEADLESS": "1",
        "BROWSER": f'"{sys.executable}" -c "pass" %s',
    })
    if extra_env:
        env.update(extra_env)

    # §1.2 沙箱：资源上限 + 一次性 scratch 目录（TEMP/HOME 都指过去）。
    # 未启用或 OS 不支持时为 None，退回裸 Popen（沙箱是加固，非前置条件）。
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
    # 同一个 readline 要跨多次超时切片存活，否则每切一次就并发多开一次读、行会串。
    pending: asyncio.Future[str] | None = None
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            if pending is None:
                pending = loop.run_in_executor(_READ_EXECUTOR, proc.stdout.readline)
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
        # 超时/客户端断开/上游取消都走到这里；此前用 subprocess.run 时"停止"按钮等于没按。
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


def _safe_component(name: str) -> str:
    """把产物文件名收成单一路径段，供拷贝到 uploads/artifacts 时用。"""
    cleaned = re.sub(r"[^A-Za-z0-9._一-鿿-]", "_", Path(name).name).strip("._")
    return cleaned[:120] or "artifact"


async def next_artifact_version(db: AsyncSession, skill_id: int | None, filename: str) -> dict:
    """Return a version link for a new same-name artifact; uploads without a Skill stay unversioned."""
    if skill_id is None:
        return {"version_of_id": None, "version_no": 1}
    previous = await db.scalar(
        select(SkillArtifact).where(
            SkillArtifact.skill_id == skill_id, SkillArtifact.filename == filename
        ).order_by(SkillArtifact.id.desc()).limit(1)
    )
    return {
        "version_of_id": (previous.version_of_id or previous.id) if previous else None,
        "version_no": previous.version_no + 1 if previous else 1,
    }


async def execute_skill(
    db: AsyncSession, skill_id: int, content: str, session_id: int,
    *, user_id: int | None = None, inputs: dict[str, str] | None = None,
) -> AsyncGenerator[str, None]:
    """Run an installed script only through the private, network-disabled container broker."""
    skill = await db.get(Skill, skill_id)
    if not skill:
        yield "技能不存在，已回退到模型对话。"
        return
    contract, reason = load_contract(skill)
    if contract is None:
        yield f"技能 {skill.name} 无法直接执行（{reason}），已回退到模型对话。"
        return
    value = content.strip()
    clean_inputs = inputs or {}
    if contract.parameters:
        clean_inputs, error = validate_parameters(contract, clean_inputs)
        if clean_inputs is None:
            yield f"技能 {skill.name} 参数无效：{error}。本轮继续模型对话。"
            return
    elif not contract.matches(value):
        yield f"技能 {skill.name} 需要的输入是「{contract.input_hint}」，本次输入不符，已回退到模型对话。"
        return

    if contract.script is None:
        yield (
            f"已识别技能 {skill.name}（导出模式：本轮回复完成后将自动导出为 "
            f"{'/'.join(contract.export)} 产物）。"
        )
        return

    started = time.perf_counter()
    run = SkillRun(
        skill_id=skill.id, session_id=session_id, user_id=user_id, status="running",
        input_json=json.dumps({p["name"]: ("[已隐藏]" if p.get("sensitive") else clean_inputs.get(p["name"], "")) for p in contract.parameters}, ensure_ascii=False),
    )
    db.add(run)
    await db.flush()
    run_id = run.id
    await db.commit()
    try:
        root = Path(settings.UPLOAD_DIR, "skills").resolve()
        skill_root = contract.root.resolve()
        skill_rel = skill_root.relative_to(root).as_posix()
        args = []
        for template in contract.args:
            rendered = template.replace(INPUT_TOKEN, value)
            for key, val in clean_inputs.items():
                rendered = rendered.replace("{" + key + "}", val)
            args.append(rendered)
        artifact_paths = []
        for template in contract.artifacts:
            rendered = template.replace(INPUT_TOKEN, value)
            for key, val in clean_inputs.items():
                rendered = rendered.replace("{" + key + "}", val)
            artifact_paths.append(rendered)
        # Existing declared outputs are preserved as staged cache; the execution image itself is throwaway.
        if any((skill_root / rel).is_file() for rel in artifact_paths):
            for template in contract.cache_args:
                rendered = template.replace(INPUT_TOKEN, value)
                for key, val in clean_inputs.items():
                    rendered = rendered.replace("{" + key + "}", val)
                args.append(rendered)
        from app.services.skill_container import run_skill
        result = await run_skill({
            "run_id": str(uuid.uuid4()), "skill_path": skill_rel,
            "script": contract.script.relative_to(skill_root).as_posix(),
            "args": args, "artifacts": artifact_paths,
            "timeout_seconds": contract.timeout_seconds,
        }, timeout_seconds=contract.timeout_seconds)
        output = result["output"][:512 * 1024]
        saved_artifacts = []
        for item in result["artifacts"]:
            stored = item.get("stored_name")
            if not isinstance(stored, str) or Path(stored).name != stored:
                continue
            file_path = Path(settings.UPLOAD_DIR, "artifacts", stored)
            if not file_path.is_file():
                continue
            version = await next_artifact_version(db, skill.id, item["filename"])
            row = SkillArtifact(
                skill_id=skill.id, session_id=session_id, filename=item["filename"],
                file_path=str(file_path), size_bytes=file_path.stat().st_size,
                content_type=item.get("content_type"), generation_duration_ms=0, **version,
            )
            db.add(row)
            saved_artifacts.append(row.filename)
        run.output = output
        run.exit_code = result["returncode"]
        run.status = "success" if result["returncode"] == 0 and not result["timed_out"] else "failed"
        if result["timed_out"]:
            run.error = "执行超时，容器已终止"
        elif result["returncode"] != 0:
            run.error = f"容器退出码 {result['returncode']}"
        for line in output.splitlines():
            if line:
                yield line
        for name in saved_artifacts:
            yield f"已保存产物：{name}"
        if run.error:
            yield f"技能执行失败：{run.error}"
    except Exception as exc:
        run.status = "failed"
        run.error = f"{type(exc).__name__}: {exc}"[:2000]
        yield f"技能执行失败：{run.error}"
    finally:
        run.duration_ms = round((time.perf_counter() - started) * 1000)
        run.finished_at = datetime.now(timezone.utc)
        await db.commit()


async def export_session_reply(
    db: AsyncSession,
    skill_id: int,
    reply: str,
    session_id: int,
    duration_ms: int,
    formats: list[str] | None = None,
    message_id: int | None = None,
    template: str = "standard",
) -> tuple[list[dict], list[str]]:
    """把一轮对话的最终回复按技能的导出契约转成产物落库。

    由 chat 收口路径调用。``formats`` 给了就整体覆盖默认；None 按优先级
    （技能覆盖 > manifest 声明 > 全局默认）算清单。返回 (落库产物, 失败说明)，失败不静默。
    产物元素给 {id, filename, size_bytes, content_type}——id 供前端产物卡片拉预览/下载，
    字段与 ``GET /skills/artifacts`` 列表同形。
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
    produced, errors = export_reply(reply, chosen, title=skill.name, template=template)
    artifact_dir = Path(settings.UPLOAD_DIR, "artifacts")
    rows: list[SkillArtifact] = []
    for item in produced:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        filename = _safe_component(item["filename"])
        target = artifact_dir / f"art_{os.urandom(4).hex()}_{filename}"
        target.write_bytes(item["data"])
        version = await next_artifact_version(db, skill.id, filename)
        row = SkillArtifact(
            skill_id=skill.id,
            session_id=session_id,
            message_id=message_id,
            **version,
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
    # 被引用、本可执行、但这次输入没对上的技能 → (名称, 输入提示)，必须回传，否则静默失效。
    hints: tuple[tuple[str, str], ...] = ()
    # 命中的导出契约技能本次实际生效的导出格式清单。可执行技能/普通对话为空。
    export_formats: tuple[str, ...] = ()
    inputs: dict[str, str] | None = None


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
    """把 DB 里的 export_override JSON 解回小写格式数组。

    None = 没配置（跟随默认）；[] = 明确禁用。坏 JSON/非数组一律当没配置（值来自 DB，宁可降级）。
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
    """把请求勾选的格式清单清洗成小写、去空白、去重保序。

    格式非法时抛 BadRequestError——供 API 端点入口校验；解析 DB 存量值走 parse_override（坏值降级不抛）。
    """
    from app.core.exceptions import BadRequestError

    cleaned: dict[str, None] = {}
    for f in formats:
        if not isinstance(f, str) or not f.strip():
            continue
        f = f.strip().lower()
        if f not in _EXPORT_FORMATS:
            raise BadRequestError(
                f"不支持的导出格式：{f}（支持 pptx/xlsx/docx/pdf/xmind）"
            )
        cleaned.setdefault(f)
    return list(cleaned)


async def resolve_skill_run(
    db: AsyncSession, names: list[str] | None, content: str,
    inputs: dict[int, dict[str, str]] | None = None,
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
        values = (inputs or {}).get(skill.id, {})
        if contract.parameters:
            clean, error = validate_parameters(contract, values)
            matched = clean is not None
        else:
            clean, error = {}, ""
            matched = contract.matches(content)
        if matched:
            formats: tuple[str, ...] = ()
            if contract.script is None:
                if default_formats is None:
                    default_formats = await get_export_default_formats(db)
                formats = resolve_export_formats(contract, skill.export_override, default_formats)
            return SkillResolution(skill=skill, export_formats=formats, inputs=clean)
        hints.append((skill.name, error or contract.input_hint))
    return SkillResolution(skill=None, hints=tuple(hints))
