from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.routing import Mount

from app.api.v1 import execution
from app.config import settings
from app.core.exceptions import NotFoundError, register_exception_handlers
from app.main import app as main_app


def _router_app():
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(execution.router, prefix=settings.API_V1_PREFIX)
    return app


def _override_view_permission(app: FastAPI, path_suffix: str):
    route = next(route for route in _effective_routes(app) if getattr(route, "path", "").endswith(path_suffix))
    guard = route.dependant.dependencies[0].call
    app.dependency_overrides[guard] = lambda: object()


@pytest.mark.asyncio
async def test_screenshot_route_requires_exec_view_and_serves_png(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    shot_dir = tmp_path / "uploads" / "ui-screenshots"
    shot_dir.mkdir(parents=True)
    (shot_dir / "case-1-20261118-1-failure.png").write_bytes(b"png-bytes")
    app = _router_app()
    url = f"{settings.API_V1_PREFIX}/execution/screenshots/case-1-20261118-1-failure.png"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.get(url)
        assert denied.status_code == 403
        assert denied.json() == {"detail": "Not authenticated"}
        wrong_scheme = await client.get(url, headers={"Authorization": "Basic example"})
        assert wrong_scheme.status_code == 403
        assert wrong_scheme.json() == {"detail": "Not authenticated"}
        invalid = await client.get(url, headers={"Authorization": "Bearer synthetic-invalid-token"})
        assert invalid.status_code == 401
        _override_view_permission(app, "/screenshots/{filename}")
        allowed = await client.get(url)

    assert allowed.status_code == 200
    assert allowed.content == b"png-bytes"
    assert allowed.headers["content-type"] == "image/png"
    assert allowed.headers["cache-control"] == "private, no-store"
    with pytest.raises(NotFoundError):
        await execution.get_ui_screenshot("../secret.png", _=object())


@pytest.mark.asyncio
async def test_report_html_route_authenticates_and_inlines_old_screenshots(tmp_path, monkeypatch):
    html_root = tmp_path / "html"
    report_dir = html_root / "record-7"
    report_dir.mkdir(parents=True)
    (report_dir / "report.html").write_text(
        "<img src='/uploads/ui-screenshots/legacy.png'>", encoding="utf-8"
    )
    upload_dir = tmp_path / "uploads"
    shot_dir = upload_dir / "ui-screenshots"
    shot_dir.mkdir(parents=True)
    (shot_dir / "legacy.png").write_bytes(b"legacy-image")
    monkeypatch.setattr(execution, "HTML_ROOT", str(html_root))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_dir))
    app = _router_app()
    url = f"{settings.API_V1_PREFIX}/execution/report-html"
    params = {"path": "/html-reports/record-7/report.html"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.get(url, params=params)
        assert denied.status_code == 403
        _override_view_permission(app, "/report-html")
        allowed = await client.get(url, params=params)

    assert allowed.status_code == 200
    assert b"data:image/png;base64," in allowed.content
    assert b"/uploads/ui-screenshots/" not in allowed.content
    with pytest.raises(NotFoundError):
        await execution.get_report_html(path="/html-reports/../secret.html", _=object())


@pytest.mark.asyncio
async def test_public_static_routes_hide_screenshots_and_html_but_keep_other_uploads(tmp_path, monkeypatch):
    upload_mount = next(
        route for route in _effective_routes(main_app)
        if isinstance(route, Mount) and route.name == "uploads"
    )
    monkeypatch_dir = tmp_path / "public-upload"
    monkeypatch_dir.mkdir()
    (monkeypatch_dir / "attachment.txt").write_text("still public", encoding="utf-8")
    monkeypatch.setattr(upload_mount.app, "directory", str(monkeypatch_dir))
    monkeypatch.setattr(upload_mount.app, "all_directories", [str(monkeypatch_dir)])
    async with AsyncClient(transport=ASGITransport(app=main_app), base_url="http://test") as client:
        screenshot = await client.get("/uploads/ui-screenshots/private.png")
        report = await client.get("/html-reports/record-1/report.html")
        other = await client.get("/uploads/attachment.txt")

    assert screenshot.status_code == 404
    assert report.status_code == 404
    assert other.status_code == 200 and other.text == "still public"

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
