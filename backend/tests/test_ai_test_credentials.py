"""AI login credentials must stay private across execution boundaries."""

import json

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.runner import ui_runner
from app.runner import pytest_driver


@pytest.mark.asyncio
async def test_edit_rejects_screenshot_for_bound_case(tmp_path):
    import app.models  # noqa: F401
    from app.api.v1.testdesign.cases import update_case
    from app.core.exceptions import BadRequestError
    from app.database import Base
    from app.models.ai_testing import AITestCaseCredential, AITestCredential
    from app.models.project import Project
    from app.models.testdesign import TestCase
    from app.schemas.testdesign import CaseUpdate

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'edit-screenshot.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            secret = AITestCredential(
                project_id=project.id, username_encrypted="encrypted", password_encrypted="encrypted",
            )
            case = TestCase(project_id=project.id, name="login", case_type="ui", url="https://example.invalid/login")
            db.add_all([secret, case])
            await db.flush()
            db.add(AITestCaseCredential(case_id=case.id, credential_id=secret.id))
            await db.flush()

            with pytest.raises(BadRequestError, match="截图"):
                await update_case(
                    case.id,
                    CaseUpdate(ui_steps=json.dumps([{"action": "screenshot", "name": "snapshot"}])),
                    db=db,
                )
            assert (await update_case(
                case.id, CaseUpdate(ui_steps=json.dumps([{"action": "expect_visible", "selector": "#home"}])), db=db,
            )).ui_steps is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_reparse_cannot_add_screenshot_to_bound_case(tmp_path, monkeypatch):
    import app.models  # noqa: F401
    from app.api.v1.testdesign import cases as cases_api
    from app.core.exceptions import BadRequestError
    from app.database import Base
    from app.models.ai_testing import AITestCaseCredential, AITestCredential
    from app.models.project import Project
    from app.models.testdesign import TestCase

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reparse-screenshot.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            secret = AITestCredential(
                project_id=project.id, username_encrypted="encrypted", password_encrypted="encrypted",
            )
            case = TestCase(
                project_id=project.id, name="login", case_type="ui", url="https://example.invalid/login",
                script_source="recorded script", ui_steps="[]",
            )
            db.add_all([secret, case])
            await db.flush()
            db.add(AITestCaseCredential(case_id=case.id, credential_id=secret.id))
            await db.flush()

            async def parsed_steps(*args):
                return json.dumps([{"action": "screenshot", "name": "snapshot"}]), []

            monkeypatch.setattr(cases_api, "_materialize_recorded_steps", parsed_steps)
            with pytest.raises(BadRequestError, match="截图"):
                await cases_api.reparse_recorded_steps(case.id, db=db)
            assert case.ui_steps == "[]"
    finally:
        await engine.dispose()


def test_ui_step_result_does_not_expose_rendered_login_password(monkeypatch):
    monkeypatch.setattr(ui_runner, "playwright_available", lambda: False)
    result = ui_runner.run_ui_case(
        {
            "id": 1,
            "name": "login",
            "url": "https://example.invalid/login",
            "ui_steps": [{
                "name": "Password", "action": "fill", "selector_type": "id",
                "selector": "password", "value": "${AI_LOGIN_PASSWORD}",
            }],
        },
        {},
        variables={"AI_LOGIN_PASSWORD": "sample-password-123"},
    )
    assert result.status == "skipped"
    assert "sample-password-123" not in repr(result)
    assert result.steps[0].value == "[已隐藏]"


@pytest.mark.asyncio
async def test_credentials_are_bound_only_to_published_case(tmp_path):
    import app.models  # noqa: F401
    from app.core.crypto import encrypt
    from app.database import Base
    from app.models.ai_testing import AITestCaseCredential, AITestCredential
    from app.models.project import Project
    from app.models.testdesign import TestCase
    from app.services.exec_engine import build_plan

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'secrets.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            secret = AITestCredential(
                project_id=project.id,
                username_encrypted=encrypt("test-user"),
                password_encrypted=encrypt("sample-password-123"),
            )
            bound = TestCase(project_id=project.id, name="login", case_type="ui", url="https://example.invalid/login")
            unbound = TestCase(project_id=project.id, name="other", case_type="ui", url="https://example.invalid/login")
            db.add_all([secret, bound, unbound])
            await db.flush()
            db.add(AITestCaseCredential(case_id=bound.id, credential_id=secret.id))
            await db.commit()
            assert secret.password_encrypted != "sample-password-123"

            plan = await build_plan(db, case_ids=[bound.id, unbound.id])
            credentials = plan.items[0].case["_private_variables"]
            assert credentials == {
                "AI_LOGIN_USERNAME": "test-user",
                "AI_LOGIN_PASSWORD": "sample-password-123",
            }
            assert "_private_variables" not in plan.items[1].case
    finally:
        await engine.dispose()


def test_execution_errors_cannot_echo_bound_password(monkeypatch):
    def failing_ui(*_args, **_kwargs):
        raise RuntimeError("upstream error containing sample-password-123")

    monkeypatch.setattr(pytest_driver, "run_ui_case", failing_ui)
    case = {
        "id": 10, "name": "login", "case_type": "ui", "url": "https://example.invalid/login",
        "_private_variables": {
            "AI_LOGIN_USERNAME": "test-user", "AI_LOGIN_PASSWORD": "sample-password-123",
        },
    }
    session = pytest_driver.ExecSession(cases=[case], case_map={10: case})
    result = pytest_driver.exec_case(session, case)
    assert result["status"] == "error"
    assert "sample-password-123" not in repr(result)
