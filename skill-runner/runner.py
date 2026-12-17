"""Private broker: validates a narrow request then creates a fixed-policy one-shot container."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import select
import subprocess
import tempfile
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath

SKILLS = Path(os.environ.get("SKILLS_ROOT", "/skills")).resolve()
RUNS = Path(os.environ.get("RUNS_ROOT", "/runs")).resolve()
ARTIFACTS = Path(os.environ.get("ARTIFACTS_ROOT", "/artifacts")).resolve()
IMAGE = os.environ.get("SKILL_EXEC_IMAGE", "prism-backend:latest")
MAX_LOG_BYTES = 512 * 1024
MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 128 * 1024 * 1024
MAX_CONCURRENT_RUNS = 2
RUN_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_RUNS)
_ID = re.compile(r"^[a-f0-9-]{1,64}$")


def relative_path(raw: object) -> str:
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise ValueError("路径必须是非空相对路径")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in raw.split("/")):
        raise ValueError("路径越界")
    return str(p)


def command(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=False, capture_output=True, timeout=timeout)


def bounded_output(args: list[str], timeout: int) -> tuple[int, bytes, bool]:
    """Drain output without unbounded memory, retaining only the first 512 KiB."""
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = bytearray()
    deadline = time.monotonic() + timeout
    assert proc.stdout is not None
    while True:
        ready, _, _ = select.select([proc.stdout], [], [], 0.2)
        if ready:
            chunk = os.read(proc.stdout.fileno(), 8192)
            if chunk and len(out) < MAX_LOG_BYTES:
                out.extend(chunk[:MAX_LOG_BYTES - len(out)])
            elif not chunk and proc.poll() is not None:
                break
        elif proc.poll() is not None:
            break
        if time.monotonic() >= deadline:
            proc.kill()
            proc.wait(timeout=5)
            return -1, bytes(out), True
    return proc.wait(), bytes(out), False


def execute(payload: dict) -> dict:
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
        raise ValueError("run_id 非法")
    skill_rel = relative_path(payload.get("skill_path"))
    script_rel = relative_path(payload.get("script"))
    if PurePosixPath(script_rel).suffix.lower() != ".py":
        raise ValueError("仅支持 Python 入口")
    source = (SKILLS / skill_rel).resolve()
    if not source.is_relative_to(SKILLS) or not source.is_dir():
        raise ValueError("技能目录不存在或越界")
    if not (source / script_rel).is_file():
        raise ValueError("入口脚本不存在")
    args, outputs = payload.get("args", []), payload.get("artifacts", [])
    timeout = payload.get("timeout_seconds", 1800)
    if not isinstance(args, list) or len(args) > 32 or any(not isinstance(x, str) or len(x) > 512 for x in args):
        raise ValueError("args 格式错误")
    if not isinstance(outputs, list) or len(outputs) > 16:
        raise ValueError("artifacts 格式错误")
    outputs = [relative_path(x) for x in outputs]
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 1800:
        raise ValueError("timeout_seconds 超出 1~1800 秒")

    RUNS.mkdir(parents=True, exist_ok=True)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    job_dir = Path(tempfile.mkdtemp(prefix=f"{run_id}-", dir=RUNS))
    staged = job_dir / "source"
    container = f"prism-skill-{run_id}"
    created = False
    log = bytearray()
    timed_out = False
    returncode = -1
    saved = []
    try:
        for item in source.rglob("*"):
            if item.is_symlink():
                raise ValueError("技能目录包含符号链接，拒绝执行")
        shutil.copytree(source, staged, ignore=shutil.ignore_patterns(".git", ".prism-pip-cache", "__pycache__"))
        for item in staged.rglob("*"):
            os.chmod(item, 0o777 if item.is_dir() else 0o666)
        os.chmod(staged, 0o777)
        run_args = [
            "docker", "run", "--rm", "--name", container, "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--pids-limit", "64", "--memory", "1g", "--cpus", "1",
            "--user", "65534:65534", "--workdir", "/work",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=64m",
            "--mount", f"type=bind,src={staged},dst=/work",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp", "--env", "PYTHONUNBUFFERED=1",
            "--env", "PYTHONUTF8=1", "--entrypoint", "python", IMAGE, "-u", f"/work/{script_rel}", *args,
        ]
        created = True
        returncode, stream, timed_out = bounded_output(run_args, timeout)
        log.extend(stream)
        if timed_out:
            command(["docker", "kill", container], 15)
            log.extend(b"\nSkill run timed out and was terminated.\n")
        elif len(stream) >= MAX_LOG_BYTES:
            log.extend("\n[日志已截断：超过 512 KiB]\n".encode("utf-8"))
        total = 0
        for rel in outputs:
            candidate = (staged / rel).resolve()
            parts = PurePosixPath(rel).parts
            cursor = staged
            has_symlink = False
            for part in parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    has_symlink = True
                    break
            if has_symlink or not candidate.is_relative_to(staged) or not candidate.is_file():
                continue
            size = candidate.stat().st_size
            if size > MAX_ARTIFACT_BYTES or total + size > MAX_TOTAL_ARTIFACT_BYTES:
                continue
            stored = f"run_{run_id}_{len(saved) + 1}_{candidate.name}"
            shutil.copyfile(candidate, ARTIFACTS / stored)
            total += size
            saved.append({"filename": candidate.name, "stored_name": stored, "size_bytes": size,
                          "content_type": mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"})
        return {"returncode": returncode, "timed_out": timed_out,
                "output": log.decode("utf-8", "replace"), "artifacts": saved}
    finally:
        if created:
            command(["docker", "rm", "-f", container], 30)
        shutil.rmtree(job_dir, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "PrismSkillRunner/1"

    def _reply(self, status: int, value: dict) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._reply(200, {"status": "ok"})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/run":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 64 * 1024:
                raise ValueError("请求大小非法")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是对象")
            if not RUN_SEMAPHORE.acquire(blocking=False):
                self._reply(429, {"error": "执行器繁忙，请稍后重试"})
                return
            try:
                result = execute(payload)
                self._reply(200, result)
            finally:
                RUN_SEMAPHORE.release()
        except (ValueError, json.JSONDecodeError) as exc:
            self._reply(400, {"error": str(exc)})
        except subprocess.TimeoutExpired:
            self._reply(200, {"error": "容器执行超时"})
        except Exception as exc:
            self._reply(200, {"error": f"执行器失败：{type(exc).__name__}: {exc}"})

    def log_message(self, fmt, *args):
        print(f"runner {self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8090), Handler).serve_forever()