"""SSH 托管施压机：探测、延迟、固定流程部署 perf-agent。

这里不接受任意 shell 文本。所有远程命令由 Prism 固定生成，用户输入只能
进入经 ``shlex.quote`` 处理的环境变量值。agent 构建上下文从当前镜像的
``/app/backend/app`` 在内存中打包，经 SSH stdin 直接喂给 ``docker build -``，
不在 Prism 服务器或施压机上制造临时脚本。
"""
from __future__ import annotations

import asyncio
import io
import os
import shlex
import tarfile
import time
from datetime import datetime, timezone
from typing import Any

import asyncssh
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.crypto import decrypt
from app.database import async_session_maker
from app.models.perf_agent_hosts import PerfAgentHost
from app.models.perf_agents import PerfAgent
from app.services import perf_agents

SSH_TIMEOUT_SEC = 10.0
BUILD_TIMEOUT_SEC = 900.0
REGISTER_TIMEOUT_SEC = 60.0
CONTAINER_NAME = "prism-perf-agent"
IMAGE_NAME = "prism-perf-agent:managed"
_deploy_tasks: dict[int, asyncio.Task] = {}
_bundle: bytes | None = None
_bundle_lock = asyncio.Lock()

_DOCKERFILE = b"""FROM docker.m.daocloud.io/library/python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
WORKDIR /opt/prism-agent
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
RUN pip install --no-cache-dir --timeout 20 --retries 1 --index-url \"$PIP_INDEX_URL\" locust==2.24.1 httpx==0.27.0 \\
    || pip install --no-cache-dir --timeout 20 --retries 1 --index-url https://mirrors.aliyun.com/pypi/simple locust==2.24.1 httpx==0.27.0 \\
    || pip install --no-cache-dir --timeout 20 --retries 1 --index-url https://pypi.org/simple locust==2.24.1 httpx==0.27.0
COPY app ./app
RUN python -c "from app.services.perf_agent import _capabilities; from app.services.locust_runner import locust_available; assert locust_available()"
CMD [\"python\",\"-X\",\"utf8\",\"-m\",\"app.services.perf_agent\"]
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tail(value: Any, limit: int = 1200) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = " ".join(str(value or "").split())
    return text[-limit:]


def _ssh_kwargs(host: PerfAgentHost) -> dict[str, Any]:
    return {
        "host": host.host,
        "port": host.port,
        "username": host.username,
        "password": decrypt(host.password_encrypted),
        "known_hosts": None,
        # 托管凭据只走这一行密码，不借用后端容器的 agent/私钥。
        "client_keys": [],
        "agent_path": None,
        "connect_timeout": SSH_TIMEOUT_SEC,
        "login_timeout": SSH_TIMEOUT_SEC,
    }


def _fingerprint(conn: asyncssh.SSHClientConnection) -> str:
    key = conn.get_server_host_key()
    return key.get_fingerprint("sha256") if key else ""


def _check_fingerprint(host: PerfAgentHost, actual: str) -> None:
    expected = (host.host_key_fingerprint or "").strip()
    if expected and actual and expected != actual:
        raise RuntimeError(
            f"SSH 主机密钥已变更（原 {expected}，现 {actual}），已拒绝连接"
        )


async def probe_host(db: AsyncSession, host: PerfAgentHost) -> dict[str, Any]:
    """探测 SSH，记录建连 + ``true`` 往返的总延迟。"""
    started = time.perf_counter()
    actual = ""
    try:
        async with asyncssh.connect(**_ssh_kwargs(host)) as conn:
            actual = _fingerprint(conn)
            _check_fingerprint(host, actual)
            result = await conn.run("true", check=False, timeout=SSH_TIMEOUT_SEC)
            if result.exit_status != 0:
                raise RuntimeError(_tail(result.stderr) or "SSH 命令执行失败")
        host.ssh_status = "online"
        host.ssh_latency_ms = max(1, round((time.perf_counter() - started) * 1000))
        host.last_error = None
        if not host.host_key_fingerprint and actual:
            host.host_key_fingerprint = actual
    except (asyncssh.Error, OSError, asyncio.TimeoutError, RuntimeError) as exc:
        host.ssh_status = "offline"
        host.ssh_latency_ms = None
        host.last_error = _tail(exc)
    host.last_ssh_check_at = _now()
    await db.flush()
    return host_to_dict(host)


def host_to_dict(host: PerfAgentHost, agent: PerfAgent | None = None) -> dict[str, Any]:
    """序列化时刻意不带密码密文。"""
    return {
        "id": host.id,
        "name": host.name,
        "host": host.host,
        "port": host.port,
        "username": host.username,
        "has_password": bool(host.password_encrypted),
        "ssh_status": host.ssh_status,
        "deploy_status": host.deploy_status,
        "ready_for_load": bool(host.deploy_status == "running" and agent
                               and agent.status == "online" and agent.current_run_id is None
                               and agent.last_heartbeat_at
                               and (_now() - agent.last_heartbeat_at).total_seconds() < perf_agents.DEFAULT_HEARTBEAT_TIMEOUT_SEC
                               and perf_agents.agent_poll_ready(agent.id)),
        "ssh_latency_ms": host.ssh_latency_ms,
        "last_ssh_check_at": host.last_ssh_check_at.isoformat()
        if host.last_ssh_check_at
        else None,
        "last_deployed_at": host.last_deployed_at.isoformat()
        if host.last_deployed_at
        else None,
        "last_error": host.last_error,
        "host_key_fingerprint": host.host_key_fingerprint,
        "created_at": host.created_at.isoformat() if host.created_at else None,
        "agent": (
            {
                "id": agent.id,
                "status": agent.status,
                "last_heartbeat_at": agent.last_heartbeat_at.isoformat()
                if agent.last_heartbeat_at
                else None,
                "current_run_id": agent.current_run_id,
            }
            if agent
            else None
        ),
    }


async def list_hosts(db: AsyncSession) -> list[dict[str, Any]]:
    rows = await db.execute(select(PerfAgentHost).order_by(PerfAgentHost.id.desc()))
    hosts = list(rows.scalars().all())
    agent_rows = await db.execute(select(PerfAgent))
    agents = {a.name: a for a in agent_rows.scalars().all()}
    return [host_to_dict(h, agents.get(h.name)) for h in hosts]


def _tar_filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = info.name.split("/")
    if "__pycache__" in parts or info.name.endswith((".pyc", ".pyo")):
        return None
    return info


async def _agent_bundle() -> bytes:
    global _bundle
    if _bundle is not None:
        return _bundle
    async with _bundle_lock:
        if _bundle is not None:
            return _bundle

        def _build() -> bytes:
            root = "/app/backend/app"
            if not os.path.isdir(root):
                raise RuntimeError(f"agent 源码目录不存在: {root}")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                dockerfile = tarfile.TarInfo("Dockerfile")
                dockerfile.size = len(_DOCKERFILE)
                dockerfile.mode = 0o644
                tf.addfile(dockerfile, io.BytesIO(_DOCKERFILE))
                tf.add(root, arcname="app", filter=_tar_filter)
            return buf.getvalue()

        _bundle = await asyncio.to_thread(_build)
        return _bundle


async def _set_deploy_state(
    host_id: int,
    status: str,
    *,
    error: str | None = None,
    fingerprint: str | None = None,
    latency_ms: int | None = None,
) -> None:
    async with async_session_maker() as db:
        row = await db.get(PerfAgentHost, host_id)
        if not row:
            return
        row.deploy_status = status
        row.last_error = error
        if fingerprint and not row.host_key_fingerprint:
            row.host_key_fingerprint = fingerprint
        if latency_ms is not None:
            row.ssh_status = "online"
            row.ssh_latency_ms = latency_ms
            row.last_ssh_check_at = _now()
        if status == "running":
            row.last_deployed_at = _now()
        await db.commit()


async def provision_host(host_id: int, backend_url: str) -> None:
    """构建并启动远程 agent；本函数专为脱离请求会话的后台任务设计。"""
    await _set_deploy_state(host_id, "provisioning")
    try:
        async with async_session_maker() as db:
            host = await db.get(PerfAgentHost, host_id)
            if not host:
                return
            # 脱离 session 前触发需要的字段读取。
            _ = (host.host, host.port, host.username, host.password_encrypted)
            expected_fingerprint = host.host_key_fingerprint
            name = host.name
            ssh_kwargs = _ssh_kwargs(host)
            existing = await db.scalar(select(PerfAgent).where(PerfAgent.name == name))
            if existing and existing.current_run_id is not None:
                raise RuntimeError("该施压机正在执行压测，不能重新部署")
        if not settings.PERF_AGENT_REGISTER_TOKEN:
            raise RuntimeError("服务端未配置施压机注册令牌，无法接入机群")

        started = time.perf_counter()
        async with asyncssh.connect(**ssh_kwargs) as conn:
            actual = _fingerprint(conn)
            if expected_fingerprint and actual != expected_fingerprint:
                raise RuntimeError(
                    f"SSH 主机密钥已变更（原 {expected_fingerprint}，现 {actual}），已拒绝部署"
                )
            check = await conn.run(
                "docker version --format '{{.Server.Version}}'",
                check=False,
                timeout=SSH_TIMEOUT_SEC,
            )
            if check.exit_status != 0:
                raise RuntimeError(
                    "远程账号无法使用 Docker："
                    + (_tail(check.stderr) or "请安装 Docker 或给该账号 Docker 权限")
                )
            latency = max(1, round((time.perf_counter() - started) * 1000))
            bundle = await _agent_bundle()
            build = await conn.run(
                f"docker build -t {IMAGE_NAME} -",
                input=bundle,
                encoding=None,
                check=False,
                timeout=BUILD_TIMEOUT_SEC,
            )
            if build.exit_status != 0:
                raise RuntimeError("构建 agent 镜像失败：" + _tail(build.stderr or build.stdout))
            await conn.run(f"docker rm -f {CONTAINER_NAME}", check=False, timeout=30)
            command = " ".join(
                [
                    "docker run -d",
                    f"--name {CONTAINER_NAME}",
                    "--restart unless-stopped",
                    "-e PERF_AGENT_NAME=" + shlex.quote(name),
                    "-e PERF_BACKEND_URL=" + shlex.quote(backend_url.rstrip("/")),
                    "-e PERF_AGENT_REGISTER_TOKEN="
                    + shlex.quote(settings.PERF_AGENT_REGISTER_TOKEN),
                    "-e PERF_AGENT_HEARTBEAT_SEC=5",
                    "-e PERF_AGENT_HOLD_SEC=25",
                    IMAGE_NAME,
                ]
            )
            launched_at = _now()
            poll_since = time.monotonic()
            run = await conn.run(command, check=False, timeout=60)
            if run.exit_status != 0:
                raise RuntimeError("启动 agent 容器失败：" + _tail(run.stderr))
            await asyncio.sleep(2)
            inspect = await conn.run(
                f"docker inspect -f '{{{{.State.Running}}}}' {CONTAINER_NAME}",
                check=False,
                timeout=SSH_TIMEOUT_SEC,
            )
            if inspect.exit_status != 0 or str(inspect.stdout).strip() != "true":
                logs = await conn.run(
                    f"docker logs --tail 30 {CONTAINER_NAME}", check=False, timeout=15
                )
                raise RuntimeError("agent 容器未保持运行：" + _tail(logs.stderr or logs.stdout))
            container_id = str(run.stdout).strip()
            if not await _wait_registered(name, container_id, launched_at, poll_since):
                logs = await conn.run(f"docker logs --tail 30 {CONTAINER_NAME}", check=False, timeout=15)
                raise RuntimeError("施压程序已启动，但未在 60 秒内完成注册、心跳和任务轮询。请检查该机器到 "
                                   + backend_url + " 的网络：" + _tail(logs.stderr or logs.stdout))
        await _set_deploy_state(
            host_id,
            "running",
            fingerprint=actual,
            latency_ms=latency,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 后台任务需把原因落库给页面看
        await _set_deploy_state(host_id, "error", error=_tail(exc))


async def _wait_registered(name: str, container_id: str, launched_at: datetime, poll_since: float) -> bool:
    deadline = time.monotonic() + REGISTER_TIMEOUT_SEC
    while time.monotonic() < deadline:
        async with async_session_maker() as db:
            agent = await db.scalar(select(PerfAgent).where(PerfAgent.name == name))
            if (agent and agent.last_heartbeat_at and agent.last_heartbeat_at >= launched_at
                    and agent.status in {"online", "busy"}
                    and perf_agents.agent_poll_ready(agent.id, since=poll_since)):
                hostname = perf_agents.load_json(agent.host_info).get("hostname")
                if hostname and container_id.startswith(str(hostname)):
                    return True
        await asyncio.sleep(1)
    return False


def schedule_provision(host_id: int, backend_url: str) -> bool:
    current = _deploy_tasks.get(host_id)
    if current and not current.done():
        return False
    task = asyncio.create_task(provision_host(host_id, backend_url))
    _deploy_tasks[host_id] = task

    def _done(_: asyncio.Task) -> None:
        _deploy_tasks.pop(host_id, None)

    task.add_done_callback(_done)
    return True


async def stop_remote_agent(host: PerfAgentHost) -> None:
    async with asyncssh.connect(**_ssh_kwargs(host)) as conn:
        actual = _fingerprint(conn)
        _check_fingerprint(host, actual)
        result = await conn.run(
            f"docker rm -f {CONTAINER_NAME}", check=False, timeout=30
        )
        # 容器本来就不在视为幂等成功。
        if result.exit_status != 0 and "No such container" not in str(result.stderr):
            raise RuntimeError(_tail(result.stderr) or "停止远程 agent 失败")


async def probe_all_hosts() -> None:
    """常驻循环的单轮工作；顺序执行避免一次推高 SSH 连接数。"""
    async with async_session_maker() as db:
        rows = await db.execute(select(PerfAgentHost.id).order_by(PerfAgentHost.id))
        ids = [row[0] for row in rows.all()]
    for host_id in ids:
        async with async_session_maker() as db:
            host = await db.get(PerfAgentHost, host_id)
            if not host:
                continue
            await probe_host(db, host)
            await db.commit()
