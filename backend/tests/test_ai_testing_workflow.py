"""AI testing workshop state and model permissions."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.ai_testing import JobCreate, PublishIn, _PinnedNetworkBackend, _select_public_ip, create_job, publish_cases
from app.core.exceptions import BadRequestError, ConflictError
from app.database import Base
from app.models.ai import LLMConfig
from app.models.ai_testing import AITestCaseCredential, AITestCaseDraft, AITestCredential, AITestJob, AITestRequirement
from app.models.project import Project
from app.models.system import User
from app.models.execution import ExecutionRecord
from app.models.testdesign import CaseFolder, TestCase
from app.services.ai_test_factory import _prompt, _validated_generation, normalize_case


def test_login_draft_can_capture_masked_screenshot():
    payload, error = normalize_case({
        "name": "login", "case_type": "ui", "url": "https://example.invalid/login",
        "ui_steps": [
            {"name": "password", "action": "fill", "selector": "#password", "value": "${AI_LOGIN_PASSWORD}"},
            {"name": "signed in", "action": "expect_visible", "selector": "#dashboard"},
            {"name": "snapshot", "action": "screenshot"},
        ],
    })
    assert error is None
    assert "screenshot" in payload["ui_steps"]


def test_cases_without_decision_assertions_are_invalid():
    _, api_error = normalize_case({
        "name": "health", "case_type": "api", "url": "/health",
        "assertions": [{"type": "status_code", "expected": 200}],
    })
    _, ui_error = normalize_case({
        "name": "dashboard", "case_type": "ui", "url": "https://example.invalid",
        "ui_steps": [{"action": "goto", "value": "https://example.invalid"}],
    })
    _, empty_expectation = normalize_case({
        "name": "dashboard text", "case_type": "ui", "url": "https://example.invalid",
        "ui_steps": [{"action": "expect_text", "selector": "#title"}],
    })
    assert "仅有 HTTP 状态码" in api_error
    assert "缺少可判定的 UI 断言" in ui_error
    assert "缺少预期值" in empty_expectation


@pytest.mark.asyncio
async def test_new_jobs_use_full_review_workflow(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'workflow.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="workflow")
            db.add(project)
            await db.flush()
            result = await create_job(
                JobCreate(project_id=project.id, name="workflow", test_context="checkout flow"),
                current=SimpleNamespace(id=1, is_superuser=False), db=db,
            )
            job = await db.get(AITestJob, result["data"]["id"])
            assert job.workflow_mode == "staged"
            assert job.phase == "smoke"
    finally:
        await engine.dispose()


@pytest.mark.parametrize("records", [
    [(None, None, None, None, ("127.0.0.1", 80))],
    [(None, None, None, None, ("10.1.2.3", 80))],
    [(None, None, None, None, ("169.254.169.254", 80))],
    [(None, None, None, None, ("8.8.8.8", 80)), (None, None, None, None, ("192.168.1.2", 80))],
])
def test_url_dns_rejects_non_public_addresses(records):
    with pytest.raises(BadRequestError):
        _select_public_ip(records)


def test_url_dns_selects_public_address():
    records = [(None, None, None, None, ("8.8.8.8", 80))]
    assert _select_public_ip(records) == "8.8.8.8"


@pytest.mark.asyncio
async def test_pinned_backend_connects_to_validated_ip():
    async def respond(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        transport = httpx.AsyncHTTPTransport(trust_env=False)
        backend = _PinnedNetworkBackend()
        backend.addresses["example.com"] = "127.0.0.1"
        transport._pool._network_backend = backend
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            response = await client.get(f"http://example.com:{port}/")
        assert response.status_code == 200
        assert response.text == "ok"
    finally:
        server.close()
        await server.wait_closed()


def test_generation_requires_login_case_for_every_role():
    reply = {
        "requirements": [{"key": "R1", "title": "login"}],
        "cases": [{
            "name": "user login", "case_type": "ui", "role_label": "user",
            "url": "https://example.invalid/login", "requirement_keys": ["R1"],
            "ui_steps": [
                {"action": "fill", "selector": "#user", "value": "${AI_LOGIN_USERNAME}"},
                {"action": "fill", "selector": "#password", "value": "${AI_LOGIN_PASSWORD}"},
                {"action": "click", "selector": "#submit"},
                {"action": "expect_visible", "selector": "#dashboard"},
            ],
        }],
    }
    with pytest.raises(RuntimeError, match="缺少可执行登录用例"):
        _validated_generation(json.dumps(reply), scope="ui", max_cases=10,
                              project_url=None, require_login=True, role_labels=["user", "admin"])
    messages = _prompt(scope="ui", coverage="core", max_cases=10, project_url=None,
                       sources="", skills="", existing_apis=[], has_credentials=True,
                       role_labels=["user", "admin"])
    assert "每个角色至少生成一条完整的登录" in messages[0]["content"]


@pytest.mark.asyncio
async def test_can_publish_masked_screenshot_with_credential_role(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publish-role.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            owner = SimpleNamespace(id=1, is_superuser=False)
            created = await create_job(
                JobCreate(project_id=project.id, name="smoke", project_url="https://example.invalid/login",
                          login_username="demo-user", login_password="sample-password-123"),
                current=owner, db=db,
            )
            job = await db.get(AITestJob, created["data"]["id"])
            job.workflow_mode = "staged"
            job.phase = "smoke"
            job.status = "smoke_review"
            requirement = AITestRequirement(job_id=job.id, requirement_key="REQ-SNAPSHOT", title="snapshot")
            db.add(requirement)
            await db.flush()
            draft = AITestCaseDraft(
                job_id=job.id, project_id=project.id, name="snapshot", case_type="ui", role_label="default",
                phase="smoke", review_status="approved", payload_json=json.dumps({
                    "name": "snapshot", "case_type": "ui", "url": "https://example.invalid/login",
                    "ui_steps": json.dumps([{"action": "fill", "selector": "#username", "value": "${AI_LOGIN_USERNAME}"}, {"action": "fill", "selector": "#password", "value": "${AI_LOGIN_PASSWORD}"}, {"action": "expect_visible", "selector": "#account"}, {"action": "screenshot", "name": "snapshot"}]),
                }),
                requirement_keys=json.dumps(["REQ-SNAPSHOT"]),
            )
            db.add(draft)
            await db.flush()
            result = await publish_cases(job.id, PublishIn(draft_ids=[draft.id]), current=owner, db=db)
            assert len(result["data"]) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cannot_select_another_users_model(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'workshop.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="workshop")
            cfg = LLMConfig(
                name="private-model", provider="custom", model="model-x",
                api_key="test-key", enabled=1, is_default=0, priority=10,
                created_by=2,
            )
            db.add_all([project, cfg])
            await db.flush()
            with pytest.raises(BadRequestError, match="模型"):
                await create_job(
                    JobCreate(project_id=project.id, name="smoke", llm_config_id=cfg.id),
                    current=SimpleNamespace(id=1, is_superuser=False),
                    db=db,
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("primary_failure", ["http", "invalid_cases"])
async def test_workshop_smoke_switches_model_and_never_sends_password(tmp_path, monkeypatch, primary_failure):
    from app.services import ai_test_factory
    from app.models.ai_testing import AITestCaseDraft
    from app.services.llm_credentials import store_api_key

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'failover.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    reply = {
        "requirements": [{"key": "REQ-001", "title": "login", "priority": "P0"}],
        "cases": [{
            "name": "login smoke", "case_type": "ui", "requirement_keys": ["REQ-001"],
            "url": "https://example.invalid/login", "ui_steps": [
                {"name": "account", "action": "fill", "selector_type": "id", "selector": "username", "value": "${AI_LOGIN_USERNAME}"},
                {"name": "password", "action": "fill", "selector_type": "id", "selector": "password", "value": "${AI_LOGIN_PASSWORD}"},
                {"name": "submit", "action": "click", "selector_type": "id", "selector": "submit"},
                {"name": "logged in", "action": "expect_visible", "selector_type": "id", "selector": "dashboard"},
            ],
        }],
    }
    remaining_reply = {
        "requirements": [{"key": "R" * 64, "title": "health endpoint", "priority": "P1"}],
        "cases": [{"name": "read health", "case_type": "api", "requirement_keys": ["R" * 64],
                   "method": "GET", "url": "https://example.invalid/health",
                   "assertions": [{"type": "status_code", "expected": 200}, {"type": "jsonpath", "expr": "$.status", "expected": "ok"}]}],
    }
    requests = []

    def handler(req):
        data = json.loads(req.content)
        requests.append(data)
        assert "sample-password-123" not in req.content.decode()
        if data["model"] == "preferred":
            if primary_failure == "invalid_cases":
                return httpx.Response(200, json={"choices": [{"message": {"content": '{"requirements":[],"cases":[]}'}}]})
            return httpx.Response(500, json={"error": {"message": "model unavailable"}})
        remaining = "冒烟已执行" in json.dumps(data, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(remaining_reply if remaining else reply)}}]})

    real_client = httpx.AsyncClient

    class StubClient(real_client):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **{**kwargs, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "AsyncClient", StubClient)
    monkeypatch.setattr(ai_test_factory, "async_session_maker", maker)
    try:
        async with maker() as db:
            owner = User(username="owner", email="owner@example.invalid", hashed_password="hash")
            db.add(owner)
            await db.flush()
            project = Project(name="workshop", owner_id=owner.id)
            bad = LLMConfig(name="primary", provider="custom", model="preferred", api_key=store_api_key("test"),
                            base_url="https://example.invalid/v1", enabled=1, priority=50, created_by=owner.id)
            good = LLMConfig(name="backup", provider="custom", model="fallback", api_key=store_api_key("test"),
                             base_url="https://example.invalid/v1", enabled=1, priority=10, created_by=owner.id)
            db.add_all([project, bad, good])
            await db.flush()
            created = await create_job(
                JobCreate(project_id=project.id, name="smoke", project_url="https://example.invalid/login",
                          llm_config_id=bad.id, login_username="demo-user", login_password="sample-password-123"),
                current=owner, db=db,
            )
            job_id = created["data"]["id"]
            job = await db.get(AITestJob, job_id)
            job.workflow_mode = "staged"
            job.phase = "smoke"
            await db.commit()
        await ai_test_factory.run_job(job_id)
        async with maker() as db:
            job = await db.get(AITestJob, job_id)
            assert job.status == "smoke_review", job.error
            assert job.phase == "smoke"
            assert [r["model"] for r in requests] == ["preferred", "fallback"]
            assert [a["ok"] for a in json.loads(job.usage_json)["diag"]["attempts"]] == [False, True]
            draft = await db.scalar(select(AITestCaseDraft).where(AITestCaseDraft.job_id == job_id))
            assert draft.phase == "smoke"
            assert "sample-password-123" not in draft.payload_json
            smoke_draft_id = draft.id
            job.phase = "remaining"
            job.status = "processing"
            await db.commit()
        await ai_test_factory.run_job(job_id)
        async with maker() as db:
            job = await db.get(AITestJob, job_id)
            drafts = list((await db.execute(select(AITestCaseDraft).where(AITestCaseDraft.job_id == job_id))).scalars().all())
            assert job.status == "review_required"
            assert {draft.phase for draft in drafts} == {"smoke", "remaining"}
            assert smoke_draft_id in {draft.id for draft in drafts}
            assert [row["model"] for row in requests] == ["preferred", "fallback", "preferred", "fallback"]
            from app.models.ai_testing import AITestRequirement
            remaining_key = await db.scalar(select(AITestRequirement.requirement_key).where(
                AITestRequirement.job_id == job_id, AITestRequirement.title == "health endpoint"))
            assert len(remaining_key) <= 64
            remaining_draft = next(d for d in drafts if d.phase == "remaining")
            assert json.loads(remaining_draft.requirement_keys) == [remaining_key]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record_status", "passed", "skipped", "coverage", "want_status"),
    [
        ("failed", 0, 0, "core", "smoke_failed"),
        ("passed", 0, 1, "core", "smoke_failed"),
        ("error", 0, 0, "core", "smoke_failed"),
        ("passed", 1, 0, "core", "queued"),
        ("passed", 1, 0, "smoke", "published"),
    ],
)
async def test_smoke_gate_uses_actual_execution_outcome(
    tmp_path, record_status, passed, skipped, coverage, want_status,
):
    from app.services.ai_test_smoke import sync_smoke_records

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'gate.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            record = ExecutionRecord(
                project_id=project.id, name="smoke", target_type="case", target_id=1,
                status=record_status, total=1, passed=passed,
                skipped=skipped, failed=int(record_status == "failed"),
            )
            db.add(record)
            await db.flush()
            job = AITestJob(
                project_id=project.id, created_by=1, name="job", scope="ui", coverage=coverage,
                workflow_mode="staged", phase="smoke", status="smoke_running",
                stage="smoke_running", smoke_record_id=record.id,
            )
            db.add(job)
            await db.commit()
            await sync_smoke_records(db)
            await db.refresh(job)
            assert job.status == want_status
            if want_status == "smoke_failed":
                from app.api.v1.ai_testing import continue_after_smoke

                result = await continue_after_smoke(
                    job.id, current=SimpleNamespace(id=1, is_superuser=False), db=db,
                )
                assert result["data"]["phase"] == "remaining"
                assert result["data"]["status"] == "queued"
                again = await continue_after_smoke(
                    job.id, current=SimpleNamespace(id=1, is_superuser=False), db=db,
                )
                assert again["data"]["status"] == "queued"
            if want_status == "queued":
                assert job.phase == "remaining"
            await sync_smoke_records(db)
            await db.refresh(job)
            assert job.status == ("queued" if want_status == "smoke_failed" else want_status)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_staged_smoke_requires_approval_before_publishing(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publish.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            owner = SimpleNamespace(id=1, is_superuser=False)
            created = await create_job(
                JobCreate(project_id=project.id, name="smoke", project_url="https://example.invalid/login",
                          login_username="demo-user", login_password="sample-password-123"),
                current=owner, db=db,
            )
            job = await db.get(AITestJob, created["data"]["id"])
            job.workflow_mode = "staged"
            job.phase = "smoke"
            job.status = "smoke_review"
            requirement = AITestRequirement(job_id=job.id, requirement_key="REQ-LOGIN", title="login")
            db.add(requirement)
            await db.flush()
            payload, error = normalize_case({
                "name": "仅填写密码不填用户名提交应被拦截", "case_type": "ui", "url": "https://example.invalid/login",
                "ui_steps": [
                    {"name": "username", "action": "fill", "selector_type": "id", "selector": "username", "value": "${AI_LOGIN_USERNAME}"},
                    {"name": "password", "action": "fill", "selector_type": "id", "selector": "password", "value": "${AI_LOGIN_PASSWORD}"},
                    {"name": "submit", "action": "click", "selector_type": "id", "selector": "submit"},
                    {"name": "signed in", "action": "expect_visible", "selector_type": "id", "selector": "dashboard"},
                ],
            })
            assert error is None
            draft = AITestCaseDraft(
                job_id=job.id, project_id=project.id, name="仅填写密码不填用户名提交应被拦截", case_type="ui",
                module_name="登录认证", phase="smoke", review_status="draft", payload_json=json.dumps(payload),
                requirement_keys=json.dumps(["REQ-LOGIN"]),
            )
            db.add(draft)
            await db.commit()

            with pytest.raises(ConflictError, match="审核"):
                await publish_cases(job.id, PublishIn(draft_ids=[draft.id]), current=owner, db=db)
            draft.review_status = "approved"
            await db.commit()
            result = await publish_cases(job.id, PublishIn(draft_ids=[draft.id]), current=owner, db=db)
            await db.commit()
            assert len(result["data"]) == 1
            assert job.status == "smoke_ready"
            link = await db.scalar(select(AITestCaseCredential).where(AITestCaseCredential.case_id == result["data"][0]["case_id"]))
            assert link is not None
            published = await db.get(TestCase, result["data"][0]["case_id"])
            assert (await db.get(CaseFolder, published.folder_id)).name == "登录认证"

            from app.api.v1.ai_testing import run_smoke
            started = await run_smoke(job.id, current=owner, db=db)
            duplicate = await run_smoke(job.id, current=owner, db=db)
            assert started["data"]["record_id"] == duplicate["data"]["record_id"]
            assert job.status == "smoke_running"
            from app.api.v1.ai_testing import delete_job
            from app.services.ai_test_smoke import sync_smoke_records
            from app.services.exec_engine import build_plan

            with pytest.raises(ConflictError, match="运行中"):
                await delete_job(job.id, current=owner, db=db)
            record = await db.get(ExecutionRecord, started["data"]["record_id"])
            record.status = "failed"
            record.failed = 1
            await db.commit()
            await sync_smoke_records(db)
            await delete_job(job.id, current=owner, db=db)
            await db.commit()
            retained = await build_plan(db, case_ids=[result["data"][0]["case_id"]])
            assert retained.items[0].case["_private_variables"]["AI_LOGIN_PASSWORD"] == "sample-password-123"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_creating_job_encrypts_login_and_hides_password(tmp_path):
    from sqlalchemy import select
    from app.core.crypto import decrypt_or_none

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'credentials.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            result = await create_job(
                JobCreate(
                    project_id=project.id, name="login smoke", project_url="https://example.invalid/login",
                    test_context="login page: /login", login_username="demo-user",
                    login_password="sample-password-123",
                ),
                current=SimpleNamespace(id=1, is_superuser=False), db=db,
            )
            await db.commit()
            credential = await db.scalar(select(AITestCredential).where(AITestCredential.job_id == result["data"]["id"]))
            assert credential is not None
            assert credential.password_encrypted != "sample-password-123"
            assert decrypt_or_none(credential.password_encrypted) == "sample-password-123"
            assert result["data"]["has_credentials"] is True
            assert "sample-password-123" not in repr(result)
            from app.api.v1.ai_testing import JobInputUpdate, update_job_input
            updated = await update_job_input(
                result["data"]["id"],
                JobInputUpdate(test_context="New smoke goal", login_username="new-user", login_password="new-secret"),
                current=SimpleNamespace(id=1, is_superuser=False), db=db,
            )
            await db.commit()
            await db.refresh(credential)
            assert decrypt_or_none(credential.password_encrypted) == "new-secret"
            assert updated["data"]["test_context"] == "New smoke goal"
            assert "new-secret" not in repr(updated)
            with pytest.raises(BadRequestError, match="项目地址"):
                await update_job_input(
                    result["data"]["id"], JobInputUpdate(project_url=None),
                    current=SimpleNamespace(id=1, is_superuser=False), db=db,
                )
    finally:
        await engine.dispose()
