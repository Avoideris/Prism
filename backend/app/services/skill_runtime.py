"""Controlled execution for imported skills that expose a fixed ``run.py`` entrypoint."""
from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.ai import Skill, SkillArtifact

FUND_CODE = re.compile(r"^[0-9]{6}$")
MAX_RUNTIME_SECONDS = 30 * 60


def _repo_root(skill: Skill) -> Path | None:
    """Resolve the imported repository root while keeping traversal inside uploads."""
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
        if (candidate / "run.py").is_file():
            return candidate
    return None


def can_execute(skill: Skill, content: str) -> bool:
    """Only allow the repository's fixed Python entrypoint and a six-digit code."""
    return bool(FUND_CODE.fullmatch(content.strip())) and _repo_root(skill) is not None


async def _run_process(
    args: list[str], cwd: Path, *, timeout: int = MAX_RUNTIME_SECONDS,
    status: dict | None = None, extra_env: dict[str, str] | None = None
) -> AsyncGenerator[str, None]:
    env = os.environ.copy()
    # Skills run as headless server jobs.  The browser override prevents an
    # imported script's optional webbrowser.open() call from launching Windows UI.
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PRISM_HEADLESS": "1",
        "BROWSER": f'"{sys.executable}" -c "pass" %s',
    })
    if extra_env:
        env.update(extra_env)
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            args,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
        output = result.stdout.decode("utf-8", errors="replace") if isinstance(result.stdout, bytes) else (result.stdout or "")
        code = result.returncode
    except subprocess.TimeoutExpired:
        if status is not None:
            status["returncode"] = -1
        yield "执行超时，已终止任务。"
        return
    for line in output.splitlines():
        if line.strip():
            yield line.rstrip()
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


async def execute_skill(
    db: AsyncSession, skill_id: int, content: str, session_id: int
) -> AsyncGenerator[str, None]:
    """Run a skill and persist its generated HTML report as a SkillArtifact."""
    skill = await db.get(Skill, skill_id)
    if not skill or not can_execute(skill, content):
        yield "该技能没有可执行的固定入口，已回退到模型对话。"
        return
    root = _repo_root(skill)
    assert root is not None
    code = content.strip()
    started = time.perf_counter()
    yield f"已识别技能 {skill.name}，开始执行基金代码 {code}..."
    async for line in _ensure_runtime(root):
        yield line
    package_dir = root / ".prism-packages"
    python_path = str(package_dir)
    existing_path = os.environ.get("PYTHONPATH")
    if existing_path:
        python_path += os.pathsep + existing_path
    report = root / "assets" / f"fund-{code}.html"
    process_status: dict = {}
    # A generated report is also the skill's local cache.  Re-running the
    # repository's fetch phase for the same code can make a chat request wait
    # on remote market-data providers for several minutes (or fail when they
    # are unavailable).  Reuse the cached inputs and rebuild the report
    # locally whenever the requested report already exists.
    run_args = [sys.executable, "run.py", code, "--no-browser"]
    if report.is_file():
        run_args.append("--skip-fetch")
    async for line in _run_process(
        run_args,
        root,
        extra_env={"PYTHONPATH": python_path},
        status=process_status,
    ):
        yield line
    if process_status.get("returncode", 1) != 0:
        raise RuntimeError("技能运行失败")

    if not report.is_file():
        raise FileNotFoundError("未找到生成的报告文件")
    artifact_dir = Path(settings.UPLOAD_DIR, "artifacts")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"art_{os.urandom(4).hex()}_fund-{code}.html"
    target = artifact_dir / safe_name
    shutil.copyfile(report, target)
    db.add(
        SkillArtifact(
            skill_id=skill.id,
            session_id=session_id,
            filename=f"fund-{code}.html",
            file_path=str(target),
            size_bytes=target.stat().st_size,
            content_type=mimetypes.guess_type(target.name)[0] or "text/html",
            generation_duration_ms=round((time.perf_counter() - started) * 1000),
        )
    )
    await db.flush()
    yield f"报告已生成并存入 Skills 产物库：fund-{code}.html"


async def find_executable_skill(
    db: AsyncSession, names: list[str], content: str
) -> Skill | None:
    if not names or not FUND_CODE.fullmatch(content.strip()):
        return None
    rows = await db.execute(select(Skill).where(Skill.name.in_(names), Skill.status == "installed"))
    for skill in rows.scalars().all():
        if can_execute(skill, content):
            return skill
    return None
