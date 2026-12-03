"""SSH access must remain independent from agent deployment."""

from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1 import perf
from app.database import Base
from app.core.crypto import encrypt
from app.core.exceptions import BadRequestError
from app.models.perf_agent_hosts import PerfAgentHost


@pytest.mark.asyncio
async def test_creating_host_probes_ssh_without_deploying(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'hosts.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def get_server_host_key(self):
            return SimpleNamespace(get_fingerprint=lambda _kind: "SHA256:trusted")

        async def run(self, command, **_kwargs):
            assert command == "true"
            return SimpleNamespace(exit_status=0, stderr="")

    def connect(**kwargs):
        assert kwargs["host"] == "192.0.2.11"
        assert kwargs["username"] == "root"
        assert kwargs["password"] == "example-password"
        return Connection()

    def unexpected_deploy(*_args, **_kwargs):
        pytest.fail("saving an SSH host must not deploy an agent")

    monkeypatch.setattr("app.services.perf_ssh_hosts.asyncssh.connect", connect)
    monkeypatch.setattr("app.services.perf_ssh_hosts.schedule_provision", unexpected_deploy)
    try:
        async with maker() as db:
            result = await perf.create_perf_agent_host(
                perf.AgentHostIn(name="loadgen", host="192.0.2.11", username="root", password="example-password"),
                current=SimpleNamespace(id=1),
                db=db,
            )
            host_id = result["data"]["id"]
            assert result["data"]["ssh_status"] == "online"
            assert result["data"]["deploy_status"] == "pending"
            assert result["data"]["host_key_fingerprint"] == "SHA256:trusted"
            async with maker() as check:
                row = await check.get(PerfAgentHost, host_id)
                assert row.ssh_status == "online"
                assert row.deploy_status == "pending"
                assert row.password_encrypted != "example-password"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_deploy_rejects_unreachable_ssh_host(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'unreachable.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    def unavailable(**_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr("app.services.perf_ssh_hosts.asyncssh.connect", unavailable)
    monkeypatch.setattr(
        "app.services.perf_ssh_hosts.schedule_provision",
        lambda *_args: pytest.fail("unreachable SSH host must not start deployment"),
    )
    try:
        async with maker() as db:
            host = PerfAgentHost(
                name="unreachable", host="192.0.2.12", port=22,
                username="root", password_encrypted=encrypt("example-password"),
                ssh_status="online", deploy_status="pending",
            )
            db.add(host)
            await db.commit()
            with pytest.raises(BadRequestError, match="SSH"):
                await perf.deploy_perf_agent_host(
                    host.id,
                    request=SimpleNamespace(headers={}, url=SimpleNamespace(scheme="http")),
                    db=db,
                )
            async with maker() as check:
                saved = await check.get(PerfAgentHost, host.id)
                assert saved.ssh_status == "offline"
                assert saved.deploy_status == "pending"
    finally:
        await engine.dispose()
