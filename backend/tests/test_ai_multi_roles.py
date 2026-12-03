"""Role-labelled AI login credentials remain scoped to their generated cases."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.ai_testing import JobCreate, PublishIn, create_job, publish_cases
from app.core.crypto import decrypt_or_none
from app.core.exceptions import BadRequestError
from app.database import Base
from app.models.ai_testing import AITestCaseDraft, AITestCredential, AITestJob, AITestRequirement
from app.models.project import Project
from app.models.execution import ExecutionRecord
from app.models.testdesign import Suite, SuiteItem, TestCase as CaseModel
from app.services.ai_test_factory import _prompt, _validated_generation, normalize_case
from app.services.exec_engine import build_plan


@pytest.mark.asyncio
async def test_job_stores_two_encrypted_named_roles_without_disclosing_values(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'roles.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="IoT")
            db.add(project)
            await db.flush()
            result = await create_job(
                JobCreate(
                    project_id=project.id, name="smoke", project_url="http://example.invalid/login",
                    credentials=[
                        {"label": "admin", "username": "root", "password": "first-secret"},
                        {"label": "operator", "username": "worker", "password": "second-secret"},
                    ],
                ),
                current=SimpleNamespace(id=1, is_superuser=False), db=db,
            )
            await db.commit()
            rows = list((await db.execute(select(AITestCredential).where(
                AITestCredential.job_id == result["data"]["id"]))).scalars().all())
            assert {row.label for row in rows} == {"admin", "operator"}
            assert {decrypt_or_none(row.password_encrypted) for row in rows} == {"first-secret", "second-secret"}
            assert {row.password_encrypted for row in rows}.isdisjoint({"first-secret", "second-secret"})
            assert sorted(result["data"]["credential_labels"]) == ["admin", "operator"]
            assert "first-secret" not in repr(result)
            assert "second-secret" not in repr(result)
            from app.api.v1.ai_testing import remove_job_credential
            removed = await remove_job_credential(
                result["data"]["id"], "operator", current=SimpleNamespace(id=1, is_superuser=False), db=db,
            )
            await db.commit()
            assert removed["data"]["credential_labels"] == ["admin"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_successful_smoke_populates_module_suites_without_duplicates(tmp_path):
    from app.services.ai_test_smoke import sync_smoke_records

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'suites.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="IoT")
            other_project = Project(name="other")
            db.add_all([project, other_project])
            await db.flush()
            foreign = Suite(project_id=other_project.id, name="冒烟测试--设备管理", on_failure="continue")
            existing = Suite(project_id=project.id, name="冒烟测试--设备管理", on_failure="continue")
            db.add_all([foreign, existing])
            cases = [CaseModel(project_id=project.id, name=f"smoke {i}", case_type="ui") for i in range(3)]
            db.add_all(cases)
            await db.flush()
            db.add(SuiteItem(suite_id=existing.id, case_id=cases[0].id, order_no=0, enabled=1))
            record = ExecutionRecord(project_id=project.id, name="smoke", status="passed", total=2,
                                     passed=2, failed=0, skipped=0, target_type="case", target_id=cases[1].id)
            db.add(record)
            await db.flush()
            job = AITestJob(project_id=project.id, created_by=1, name="smoke", scope="ui", coverage="smoke",
                            workflow_mode="staged", phase="smoke", status="smoke_running", stage="smoke_running",
                            smoke_record_id=record.id)
            db.add(job)
            await db.flush()
            for case, module in ((cases[1], "设备管理"), (cases[2], "用户中心")):
                db.add(AITestCaseDraft(job_id=job.id, project_id=project.id, name=case.name,
                                       case_type="ui", phase="smoke", module_name=module,
                                       review_status="published", payload_json="{}", published_case_id=case.id))
            await db.commit()
            assert await sync_smoke_records(db) == 1
            assert await sync_smoke_records(db) == 0
            suites = list((await db.execute(select(Suite).where(Suite.project_id == project.id))).scalars().all())
            assert {suite.name for suite in suites} == {"冒烟测试--设备管理", "冒烟测试--用户中心"}
            device = next(suite for suite in suites if suite.name.endswith("设备管理"))
            assert device.on_failure == "stop"
            members = list((await db.execute(select(SuiteItem).where(SuiteItem.suite_id == device.id).order_by(SuiteItem.order_no))).scalars().all())
            assert [member.case_id for member in members] == [cases[0].id, cases[1].id]
            assert (await db.get(Suite, foreign.id)).on_failure == "continue"
            from app.api.v1.ai_testing import get_job
            detail = await get_job(job.id, current=SimpleNamespace(id=1, is_superuser=False), db=db)
            assert {item["name"] for item in detail["data"]["smoke_suites"]} == {"冒烟测试--设备管理", "冒烟测试--用户中心"}
    finally:
        await engine.dispose()


def test_prompt_receives_role_labels_without_passwords():
    messages = _prompt(
        scope="ui", coverage="smoke", max_cases=4, project_url="http://example.invalid/login",
        sources="login facts", skills="", existing_apis=[], phase="smoke",
        has_credentials=True, role_labels=["admin", "operator"],
    )
    combined = repr(messages)
    assert "admin" in combined and "operator" in combined
    assert "role_label" in combined and "module_name" in combined
    assert "slide_drag" in combined and "slide_gap" in combined
    assert "track_selector" in combined and "success_selector" in combined
    assert "first-secret" not in combined


def test_multi_role_smoke_rejects_missing_login_role():
    reply = {
        "requirements": [{"key": "REQ-001", "title": "login"}],
        "cases": [{
            "name": "admin login", "case_type": "ui", "role_label": "admin",
            "url": "http://example.invalid/login", "ui_steps": [
                {"action": "fill", "selector_type": "id", "selector": "username", "value": "${AI_LOGIN_USERNAME}"},
                {"action": "fill", "selector_type": "id", "selector": "password", "value": "${AI_LOGIN_PASSWORD}"},
                {"action": "click", "selector_type": "id", "selector": "submit"},
                {"action": "expect_visible", "selector_type": "id", "selector": "dashboard"},
            ],
        }],
    }
    with pytest.raises(RuntimeError, match="operator"):
        _validated_generation(json.dumps(reply), scope="ui", max_cases=4,
                              project_url="http://example.invalid/login",
                              require_login=True, role_labels=["admin", "operator"])


@pytest.mark.asyncio
async def test_published_cases_use_their_named_role_only(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bound.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="IoT")
            db.add(project)
            await db.flush()
            owner = SimpleNamespace(id=1, is_superuser=False)
            created = await create_job(JobCreate(
                project_id=project.id, name="multi-role smoke", project_url="http://example.invalid/login",
                credentials=[
                    {"label": "admin", "username": "root", "password": "admin-secret"},
                    {"label": "operator", "username": "worker", "password": "operator-secret"},
                ],
            ), current=owner, db=db)
            job = await db.get(AITestJob, created["data"]["id"])
            job.status = "smoke_review"
            requirement_key = "REQ-LOGIN"
            db.add(AITestRequirement(job_id=job.id, requirement_key=requirement_key,
                                     title="登录后展示工作台"))
            drafts = []
            for role in ("admin", "operator", "missing"):
                payload, error = normalize_case({
                    "name": f"login as {role}", "case_type": "ui", "url": "http://example.invalid/login",
                    "requirement_keys": [requirement_key],
                    "ui_steps": [
                        {"action": "fill", "selector_type": "id", "selector": "username", "value": "${AI_LOGIN_USERNAME}"},
                        {"action": "fill", "selector_type": "id", "selector": "password", "value": "${AI_LOGIN_PASSWORD}"},
                        {"action": "click", "selector_type": "id", "selector": "submit"},
                        {"action": "expect_visible", "selector_type": "id", "selector": "dashboard"},
                    ],
                })
                assert error is None
                draft = AITestCaseDraft(
                    job_id=job.id, project_id=project.id, name=f"login as {role}", case_type="ui",
                    phase="smoke", role_label=role, module_name="设备管理", review_status="approved",
                    payload_json=json.dumps(payload),
                    requirement_keys=json.dumps([requirement_key]),
                )
                db.add(draft)
                drafts.append(draft)
            await db.commit()
            published = await publish_cases(job.id, PublishIn(draft_ids=[d.id for d in drafts[:2]]), current=owner, db=db)
            await db.commit()
            plan = await build_plan(db, case_ids=[r["case_id"] for r in published["data"]])
            assert [item.case["_private_variables"]["AI_LOGIN_PASSWORD"] for item in plan.items] == ["admin-secret", "operator-secret"]
            with pytest.raises(BadRequestError, match="角色"):
                await publish_cases(job.id, PublishIn(draft_ids=[drafts[2].id]), current=owner, db=db)
            assert drafts[2].published_case_id is None
            from app.api.v1.ai_testing import remove_job_credential
            from app.core.exceptions import ConflictError
            with pytest.raises(ConflictError, match="已绑定"):
                await remove_job_credential(job.id, "operator", current=owner, db=db)
    finally:
        await engine.dispose()
