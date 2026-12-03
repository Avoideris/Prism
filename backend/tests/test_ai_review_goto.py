"""Batch approval and generated UI navigation contracts."""

from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.core.exceptions import ConflictError
from app.database import Base
from app.models.ai_testing import AITestCaseDraft, AITestJob, AITestRequirement
from app.models.project import Project
from app.runner import ui_runner
from app.services.ai_test_factory import normalize_case


@pytest.mark.asyncio
async def test_approve_all_reviews_only_valid_current_phase_drafts(tmp_path):
    from app.api.v1.ai_testing import approve_all_drafts

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'approval.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            project = Project(name="smoke")
            db.add(project)
            await db.flush()
            job = AITestJob(project_id=project.id, created_by=1, name="smoke", scope="ui",
                            coverage="smoke", workflow_mode="staged", phase="smoke",
                            status="smoke_review", stage="smoke_review")
            db.add(job)
            await db.flush()
            requirement_key = "REQ-LOGIN"
            db.add(AITestRequirement(job_id=job.id, requirement_key=requirement_key,
                                     title="登录后展示工作台"))
            await db.flush()

            def draft(name, *, phase="smoke", status="draft", error=None, published=None,
                      payload_json="{}", requirement_keys=None):
                return AITestCaseDraft(job_id=job.id, project_id=project.id, name=name,
                                       case_type="ui", phase=phase, review_status=status,
                                       validation_error=error, published_case_id=published,
                                       payload_json=payload_json,
                                       requirement_keys=json.dumps(requirement_keys or []))

            valid_payload = json.dumps({
                "ui_steps": [{"action": "expect_visible", "selector": "#dashboard"}]
            })
            fresh = draft("fresh", payload_json=valid_payload,
                          requirement_keys=[requirement_key])
            approved = draft("approved", status="approved", payload_json=valid_payload,
                             requirement_keys=[requirement_key])
            invalid = draft("invalid", error="结构不完整")
            rejected = draft("rejected", status="rejected")
            other_phase = draft("other-phase", phase="remaining")
            published = draft("published", status="published", published=999)
            db.add_all([fresh, approved, invalid, rejected, other_phase, published])
            await db.commit()

            response = await approve_all_drafts(job.id, current=SimpleNamespace(id=1, is_superuser=False), db=db)
            await db.commit()
            assert response["data"]["ids"] == [fresh.id, approved.id]
            assert fresh.review_status == "approved"
            assert invalid.review_status == "draft"
            assert rejected.review_status == "rejected"
            assert other_phase.review_status == "draft"
            assert published.review_status == "published"
            job.status = "processing"
            await db.commit()
            with pytest.raises(ConflictError):
                await approve_all_drafts(job.id, current=SimpleNamespace(id=1, is_superuser=False), db=db)
    finally:
        await engine.dispose()


def test_generator_moves_url_selector_into_goto_value_and_rejects_missing_address():
    raw = {
        "name": "login", "case_type": "ui", "url": "http://example.invalid/",
        "ui_steps": [
            {"name": "login page", "action": "goto", "selector_type": "css",
             "selector": "http://example.invalid/login", "value": ""},
            {"name": "dashboard visible", "action": "expect_visible", "selector_type": "css",
             "selector": "#dashboard", "value": ""},
        ],
    }
    case, error = normalize_case(raw, project_url="http://example.invalid/")
    assert error is None
    step = json.loads(case["ui_steps"])[0]
    assert step["value"] == "http://example.invalid/login"
    assert "selector" not in step

    raw["ui_steps"][0]["selector"] = "div.login"
    _, error = normalize_case(raw, project_url="http://example.invalid/")
    assert "页面地址" in (error or "")


def test_existing_published_goto_case_reads_absolute_url_from_selector(monkeypatch):
    page = SimpleNamespace(visits=[])
    page.on = lambda *_args: None
    page.set_default_timeout = lambda *_args: None
    page.goto = lambda url, **_kwargs: page.visits.append(url)
    browser = SimpleNamespace(new_page=lambda: page, close=lambda: None)
    driver = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **_kwargs: browser))
    monkeypatch.setattr(ui_runner, "playwright_available", lambda: True)
    monkeypatch.setattr(ui_runner, "_playwright_driver", lambda: nullcontext(driver))

    result = ui_runner.run_ui_case({
        "id": 1, "name": "legacy login", "case_type": "ui", "url": "http://example.invalid/",
        "ui_steps": [{"name": "open login", "action": "goto", "selector_type": "css",
                      "selector": "http://example.invalid/login", "value": ""}],
    }, {})
    assert result.status == "passed"
    assert page.visits == ["http://example.invalid/", "http://example.invalid/login"]
