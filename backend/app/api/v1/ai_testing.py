"""AI 测试工坊 API：资料 → Agent 草稿 → 审核 → 正式 TestCase。"""
from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import socket
from urllib.parse import urljoin, urlparse

import httpcore
from httpcore._backends.auto import AutoBackend
import httpx
from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.crypto import encrypt
from app.core.httpclient import host_of, is_metadata_host
from app.core.paths import safe_filename, safe_join
from app.core.uploads import UploadTooLargeError, read_upload_limited
from app.database import get_db
from app.models.ai import LLMConfig
from app.models.ai_testing import AITestCaseCredential, AITestCaseDraft, AITestCredential, AITestJob, AITestRequirement, AITestSource
from app.models.project import Project
from app.models.system import User
from app.models.execution import ExecutionRecord
from app.models.testdesign import Suite, SuiteItem, TestCase
from app.services.ai_test_smoke import suite_name_for_module
from app.services.ai_test_factory import job_to_dict, normalize_case
from app.services.docparser import extract_text
from app.services.case_folders import assign_folder
from app.services.ui_case_safety import has_executable_assertion, has_login_placeholder, has_screenshot


from . import ai_testing_execution
from .ai_testing_execution import (
    _owned_job,
    continue_after_smoke,
    run_smoke,
    run_workshop_cases,
    run_workshop_precheck,
)


router = APIRouter(prefix="/ai-testing", tags=["AI 测试工坊"])
_FETCH_LIMIT = 5 * 1024 * 1024
_HTML_SCRIPT = re.compile(r"<(script|style|noscript)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG = re.compile(r"<[^>]+>")


class CredentialIn(BaseModel):
    label: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1000)


def _clean_credentials(items: list[CredentialIn]) -> list[tuple[str, str, str]]:
    seen: set[str] = set()
    rows: list[tuple[str, str, str]] = []
    for item in items:
        label, username = item.label.strip(), item.username.strip()
        if not label or not username or any(c in label for c in "\r\n"):
            raise BadRequestError("角色标识和账号不能为空或包含换行")
        if label.casefold() in seen:
            raise BadRequestError("角色标识不能重复")
        seen.add(label.casefold())
        rows.append((label, username, item.password))
    return rows


class JobCreate(BaseModel):
    project_id: int
    name: str = Field(min_length=1, max_length=255)
    llm_config_id: int | None = None
    scope: str = "all"
    coverage: str = "core"
    workflow_mode: str = "staged"
    project_url: str | None = Field(default=None, max_length=2048)
    test_context: str | None = Field(default=None, max_length=8000)
    login_username: str | None = Field(default=None, max_length=255)
    login_password: str | None = Field(default=None, max_length=1000)
    credentials: list[CredentialIn] = Field(default_factory=list, max_length=16)
    skill_names: list[str] = Field(default_factory=list, max_length=8)
    max_cases: int = Field(default=20, ge=1, le=100)


class JobInputUpdate(BaseModel):
    project_url: str | None = Field(default=None, max_length=2048)
    test_context: str | None = Field(default=None, max_length=8000)
    login_username: str | None = Field(default=None, max_length=255)
    login_password: str | None = Field(default=None, max_length=1000)
    credentials: list[CredentialIn] | None = Field(default=None, max_length=16)


class SourceUrlIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=512)
    source_type: str = "url"


class DraftUpdate(BaseModel):
    review_status: str | None = None
    name: str | None = Field(default=None, max_length=255)
    payload: dict | None = None
    role_label: str | None = Field(default=None, max_length=64)
    module_name: str | None = Field(default=None, max_length=128)


class PublishIn(BaseModel):
    draft_ids: list[int] = Field(default_factory=list, max_length=100)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _editable(job: AITestJob) -> None:
    if job.status in {"queued", "processing"}:
        raise ConflictError("任务正在运行，不能修改资料")


def _source_dict(source: AITestSource) -> dict:
    return {
        "id": source.id,
        "source_type": source.source_type,
        "name": source.name,
        "url": source.url,
        "parser": source.parser,
        "notes": source.notes,
        "char_count": len(source.content or ""),
        "created_at": source.created_at.isoformat() if source.created_at else None,
    }


def _requirement_dict(row: AITestRequirement) -> dict:
    return {
        "id": row.id,
        "requirement_key": row.requirement_key,
        "title": row.title,
        "description": row.description,
        "priority": row.priority,
        "source_ref": row.source_ref,
        "rules": json.loads(row.rules_json or "[]"),
    }


def _draft_dict(row: AITestCaseDraft) -> dict:
    try:
        payload = json.loads(row.payload_json)
    except (TypeError, ValueError):
        payload = {}
    return {
        "id": row.id,
        "job_id": row.job_id,
        "name": row.name,
        "case_type": row.case_type,
        "phase": row.phase,
        "role_label": row.role_label,
        "module_name": row.module_name,
        "review_status": row.review_status,
        "confidence": row.confidence,
        "requirement_keys": json.loads(row.requirement_keys or "[]"),
        "rationale": row.rationale,
        "payload": payload,
        "source_refs": json.loads(row.source_refs or "[]"),
        "validation_error": row.validation_error,
        "published_case_id": row.published_case_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def _job_counts(db: AsyncSession, job_ids: list[int]) -> dict[int, dict[str, int]]:
    result = {job_id: {"sources": 0, "requirements": 0, "cases": 0, "published": 0} for job_id in job_ids}
    if not job_ids:
        return result
    specs = [
        (AITestSource, "sources", None),
        (AITestRequirement, "requirements", None),
        (AITestCaseDraft, "cases", None),
        (AITestCaseDraft, "published", AITestCaseDraft.published_case_id.is_not(None)),
    ]
    for model, key, extra in specs:
        stmt = select(model.job_id, func.count(model.id)).where(model.job_id.in_(job_ids))
        if extra is not None:
            stmt = stmt.where(extra)
        rows = await db.execute(stmt.group_by(model.job_id))
        for job_id, count in rows.all():
            result[job_id][key] = int(count)
    return result


def _plain_html(text: str) -> str:
    text = _HTML_SCRIPT.sub(" ", text)
    text = _HTML_TAG.sub("\n", text)
    lines = [html.unescape(line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


async def _fetch_url(url: str) -> tuple[str, str | None]:
    def validate(target: str) -> str:
        parsed = urlparse(target.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise BadRequestError("资料地址只支持 http/https")
        host = host_of(target)
        if is_metadata_host(host):
            raise BadRequestError("禁止访问云实例元数据地址")
        return host

    validate(url)
    timeout = httpx.Timeout(connect=10, read=30, write=10, pool=5)
    try:
        transport = httpx.AsyncHTTPTransport(trust_env=False)
        transport._pool._network_backend = _PinnedNetworkBackend()
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": "Prism-AITest/1.0"},
            transport=transport,
        ) as client:
            current = url
            for _ in range(6):
                host = validate(current)
                parsed = urlparse(current)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                transport._pool._network_backend.addresses[host] = await _resolve_public_ip(host, port)
                async with client.stream("GET", current) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise BadRequestError("资料地址重定向缺少 Location")
                        current = urljoin(current, location)
                        continue
                    response.raise_for_status()
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _FETCH_LIMIT:
                            raise BadRequestError("远程资料超过 5MB 限制")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    content_type = response.headers.get("content-type", "")
                    break
            else:
                raise BadRequestError("资料地址重定向次数过多")
    except BadRequestError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(f"读取资料地址失败：{exc}") from exc
    charset = "utf-8"
    match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
    if match:
        charset = match.group(1)
    text = raw.decode(charset, errors="replace")
    if "text/html" in content_type.lower() or "<html" in text[:500].lower():
        text = _plain_html(text)
    return text, content_type


async def _resolve_public_ip(host: str, port: int) -> str:
    try:
        records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError("资料地址域名解析失败") from exc
    return _select_public_ip(records)


def _select_public_ip(records: list[tuple]) -> str:
    try:
        addresses = {ipaddress.ip_address(record[4][0].split("%", 1)[0]) for record in records}
    except (IndexError, ValueError) as exc:
        raise BadRequestError("资料地址 DNS 结果无效") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise BadRequestError("资料地址解析到非公网 IP，已拒绝访问")
    return str(sorted(addresses, key=lambda address: (address.version, int(address)))[0])


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connect using validated IPs while preserving the URL host for TLS."""

    def __init__(self):
        self.addresses: dict[str, str] = {}
        self.backend = AutoBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return await self.backend.connect_tcp(
            self.addresses.get(host, host), port, timeout, local_address, socket_options
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self.backend.connect_unix_socket(path, timeout, socket_options)

    async def sleep(self, seconds):
        await self.backend.sleep(seconds)


@router.get("/jobs")
async def list_jobs(
    project_id: int | None = None,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(AITestJob)
    if not current.is_superuser:
        stmt = stmt.where(AITestJob.created_by == current.id)
    if project_id is not None:
        stmt = stmt.where(AITestJob.project_id == project_id)
    jobs = list((await db.execute(stmt.order_by(AITestJob.id.desc()))).scalars().all())
    counts = await _job_counts(db, [job.id for job in jobs])
    credential_labels: dict[int, list[str]] = {}
    if jobs:
        rows = await db.execute(select(AITestCredential.job_id, AITestCredential.label).where(
            AITestCredential.job_id.in_([job.id for job in jobs])).order_by(AITestCredential.id))
        for credential_job_id, label in rows.all():
            credential_labels.setdefault(credential_job_id, []).append(label)
    return {
        "code": 200,
        "message": "success",
        "data": [
            job_to_dict(
                job,
                source_count=counts[job.id]["sources"],
                requirement_count=counts[job.id]["requirements"],
                case_count=counts[job.id]["cases"],
                published_count=counts[job.id]["published"],
                has_credentials=job.id in credential_labels,
                credential_labels=credential_labels.get(job.id, []),
            )
            for job in jobs
        ],
    }


@router.post("/jobs")
async def create_job(
    payload: JobCreate,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    if payload.scope not in {"api", "ui", "all"}:
        raise BadRequestError("生成范围只支持 api/ui/all")
    if payload.coverage not in {"smoke", "core", "full"}:
        raise BadRequestError("覆盖等级只支持 smoke/core/full")
    if payload.workflow_mode not in {"staged", "legacy"}:
        raise BadRequestError("工作流只支持 staged/legacy")
    if not await db.get(Project, payload.project_id):
        raise NotFoundError("项目不存在")
    username = (payload.login_username or "").strip()
    password = payload.login_password or ""
    if bool(username) != bool(password):
        raise BadRequestError("请同时填写测试账号和密码")
    if payload.credentials and (username or password):
        raise BadRequestError("多角色凭据不能与旧版单账号输入混用")
    roles = _clean_credentials(payload.credentials)
    if username:
        roles.append(("default", username, password))
    if roles and (payload.scope == "api" or not (payload.project_url or "").strip()):
        raise BadRequestError("UI 登录冒烟需要项目地址和 UI 测试范围")
    if payload.llm_config_id is not None:
        cfg = await db.get(LLMConfig, payload.llm_config_id)
        if not cfg or not cfg.enabled or (not current.is_superuser and cfg.created_by not in (None, current.id)):
            raise BadRequestError("首选模型不可用或无权使用")
    job = AITestJob(
        project_id=payload.project_id,
        created_by=current.id,
        llm_config_id=payload.llm_config_id,
        name=payload.name.strip(),
        scope=payload.scope,
        coverage=payload.coverage,
        status="draft",
        stage="draft",
        progress=0,
        project_url=(payload.project_url or "").strip() or None,
        test_context=(payload.test_context or "").strip() or None,
        workflow_mode=payload.workflow_mode,
        phase="smoke" if payload.workflow_mode == "staged" else "legacy",
        skill_names=_json([x.strip() for x in payload.skill_names if x.strip()][:8]),
        options_json=_json({"max_cases": payload.max_cases}),
    )
    db.add(job)
    await db.flush()
    if roles:
        db.add_all([AITestCredential(
            project_id=job.project_id, job_id=job.id, label=label,
            username_encrypted=encrypt(account), password_encrypted=encrypt(secret),
        ) for label, account, secret in roles])
        await db.flush()
    await db.refresh(job)
    return {"code": 200, "message": "已创建", "data": job_to_dict(job, has_credentials=bool(roles), credential_labels=[label for label, _, _ in roles])}


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    sources = list((await db.execute(select(AITestSource).where(AITestSource.job_id == job_id).order_by(AITestSource.id))).scalars().all())
    requirements = list((await db.execute(select(AITestRequirement).where(AITestRequirement.job_id == job_id).order_by(AITestRequirement.sort_order, AITestRequirement.id))).scalars().all())
    drafts = list((await db.execute(select(AITestCaseDraft).where(AITestCaseDraft.job_id == job_id).order_by(AITestCaseDraft.id))).scalars().all())
    labels = list((await db.execute(select(AITestCredential.label).where(
        AITestCredential.job_id == job_id).order_by(AITestCredential.id))).scalars().all())
    data = job_to_dict(
        job,
        source_count=len(sources),
        requirement_count=len(requirements),
        case_count=len(drafts),
        published_count=sum(1 for row in drafts if row.published_case_id),
        has_credentials=bool(labels),
        credential_labels=labels,
    )
    data.update(
        sources=[_source_dict(row) for row in sources],
        requirements=[_requirement_dict(row) for row in requirements],
        cases=[_draft_dict(row) for row in drafts],
    )
    if job.smoke_record_id:
        record = await db.get(ExecutionRecord, job.smoke_record_id)
        data["smoke_result"] = (
            {"record_id": record.id, "status": record.status, "total": record.total,
             "passed": record.passed, "failed": record.failed, "skipped": record.skipped,
             "error": record.error}
            if record else None
        )
        if (record and job.status != "smoke_running" and record.status == "passed"
                and record.total > 0 and record.passed == record.total
                and record.failed == 0 and record.skipped == 0):
            names = {suite_name_for_module(draft.module_name)
                     for draft in drafts if draft.phase == "smoke" and draft.published_case_id}
            suites = list((await db.execute(select(Suite).where(
                Suite.project_id == job.project_id, Suite.name.in_(names)).order_by(Suite.id))).scalars().all()) if names else []
            data["smoke_suites"] = [{"id": suite.id, "name": suite.name,
                                     "case_count": int(await db.scalar(select(func.count(SuiteItem.id)).where(
                                         SuiteItem.suite_id == suite.id)) or 0)} for suite in suites]
        else:
            data["smoke_suites"] = []
    records = list((await db.execute(select(ExecutionRecord).where(
        ExecutionRecord.project_id == job.project_id,
        ExecutionRecord.triggered_by.in_(["ai-workshop", "ai-precheck"]),
        ExecutionRecord.name.like(f"AI 工坊 [{job.id}]%"),
    ).order_by(ExecutionRecord.id.desc()).limit(100))).scalars().all())
    data["execution_records"] = []
    for record in records:
        data["execution_records"].append({
            "record_id": record.id, "mode": "precheck" if record.triggered_by == "ai-precheck" else "run",
            "status": record.status, "total": record.total, "passed": record.passed,
            "failed": record.failed, "skipped": record.skipped,
        })
    return {"code": 200, "message": "success", "data": data}


@router.patch("/jobs/{job_id}")
async def update_job_input(
    job_id: int,
    payload: JobInputUpdate,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.status in {"queued", "processing", "smoke_running"}:
        raise ConflictError("任务正在运行，不能修改测试输入")
    existing_roles = list((await db.execute(select(AITestCredential).where(
        AITestCredential.job_id == job_id).order_by(AITestCredential.id))).scalars().all())
    if (existing_roles and "project_url" in payload.model_fields_set
            and not (payload.project_url or "").strip()):
        raise BadRequestError("已配置登录凭据时不能清空项目地址")
    if "project_url" in payload.model_fields_set:
        job.project_url = (payload.project_url or "").strip() or None
    if "test_context" in payload.model_fields_set:
        job.test_context = (payload.test_context or "").strip() or None
    if payload.credentials is not None and ("login_username" in payload.model_fields_set or "login_password" in payload.model_fields_set):
        raise BadRequestError("多角色凭据不能与旧版单账号输入混用")
    if payload.credentials is not None:
        if job.scope == "api" or not job.project_url:
            raise BadRequestError("UI 登录冒烟需要项目地址和 UI 测试范围")
        existing_by_label = {row.label.casefold(): row for row in existing_roles}
        incoming = _clean_credentials(payload.credentials)
        if len(existing_by_label | {label.casefold(): None for label, _, _ in incoming}) > 16:
            raise BadRequestError("每个任务最多配置 16 个测试角色")
        for label, username, password in incoming:
            credential = existing_by_label.get(label.casefold())
            if credential is None:
                credential = AITestCredential(project_id=job.project_id, job_id=job.id, label=label,
                                              username_encrypted=encrypt(username), password_encrypted=encrypt(password))
                db.add(credential)
                existing_roles.append(credential)
            else:
                credential.username_encrypted = encrypt(username)
                credential.password_encrypted = encrypt(password)
    if "login_username" in payload.model_fields_set or "login_password" in payload.model_fields_set:
        username = (payload.login_username or "").strip()
        password = payload.login_password or ""
        if not username or not password:
            raise BadRequestError("更新登录凭据时，请同时填写账号和密码")
        if job.scope == "api" or not job.project_url:
            raise BadRequestError("UI 登录冒烟需要项目地址和 UI 测试范围")
        credential = next((row for row in existing_roles if row.label == "default"), None)
        if credential is None:
            credential = AITestCredential(project_id=job.project_id, job_id=job.id, label="default",
                                           username_encrypted=encrypt(username), password_encrypted=encrypt(password))
            db.add(credential)
            existing_roles.append(credential)
        else:
            credential.username_encrypted = encrypt(username)
            credential.password_encrypted = encrypt(password)
    await db.flush()
    labels = [row.label for row in existing_roles]
    return {"code": 200, "message": "测试输入已更新", "data": job_to_dict(job, has_credentials=bool(labels), credential_labels=labels)}


@router.delete("/jobs/{job_id}")
async def delete_job(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.status in {"queued", "processing", "smoke_running"}:
        raise ConflictError("任务运行中，请先取消")
    credential_rows = (await db.execute(select(AITestCredential).where(AITestCredential.job_id == job_id))).scalars().all()
    for credential in credential_rows:
        linked = await db.scalar(select(AITestCaseCredential.id).where(AITestCaseCredential.credential_id == credential.id))
        if linked:
            credential.job_id = None
        else:
            await db.delete(credential)
    await db.delete(job)
    return {"code": 200, "message": "已删除", "data": {"id": job_id}}


@router.delete("/jobs/{job_id}/credentials/{label}")
async def remove_job_credential(
    job_id: int,
    label: str,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.status in {"queued", "processing", "smoke_running"}:
        raise ConflictError("任务运行中，不能移除测试角色")
    credential = await db.scalar(select(AITestCredential).where(
        AITestCredential.job_id == job_id, AITestCredential.label == label))
    if credential is None:
        raise NotFoundError("测试角色不存在")
    if await db.scalar(select(AITestCaseCredential.id).where(AITestCaseCredential.credential_id == credential.id)):
        raise ConflictError("角色已绑定正式用例，请先处理已发布用例")
    await db.delete(credential)
    await db.flush()
    labels = list((await db.execute(select(AITestCredential.label).where(
        AITestCredential.job_id == job_id).order_by(AITestCredential.id))).scalars().all())
    return {"code": 200, "message": "测试角色已移除", "data": job_to_dict(
        job, has_credentials=bool(labels), credential_labels=labels)}


@router.post("/jobs/{job_id}/sources/file")
async def upload_source(
    job_id: int,
    file: UploadFile = File(...),
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    _editable(job)
    try:
        raw = await read_upload_limited(file, settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024)
    except UploadTooLargeError as exc:
        raise BadRequestError(f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）") from exc
    name = safe_filename(file.filename, fallback="document")
    text, info = extract_text(raw, name, file.content_type)
    if not text.strip():
        raise BadRequestError("文件没有解析出可用文本")
    upload_dir = os.path.join(settings.UPLOAD_DIR, "ai-testing", str(job_id))
    os.makedirs(upload_dir, exist_ok=True)
    path = safe_join(upload_dir, f"src_{secrets.token_hex(4)}_{name}")
    with open(path, "wb") as handle:
        handle.write(raw)
    row = AITestSource(
        job_id=job_id,
        source_type="file",
        name=name,
        file_path=path,
        content=text,
        content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        parser=info.get("used_parser"),
        notes=info.get("notes"),
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return {"code": 200, "message": "资料已上传", "data": _source_dict(row)}


@router.post("/jobs/{job_id}/sources/url")
async def add_url_source(
    job_id: int,
    payload: SourceUrlIn,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    _editable(job)
    text, content_type = await _fetch_url(payload.url)
    if not text.strip():
        raise BadRequestError("资料地址没有返回可用文本")
    row = AITestSource(
        job_id=job_id,
        source_type=payload.source_type[:24],
        name=(payload.name or payload.url)[:512],
        url=payload.url,
        content=text,
        content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        parser="html" if content_type and "html" in content_type.lower() else "http-text",
        notes=content_type,
    )
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return {"code": 200, "message": "资料地址已读取", "data": _source_dict(row)}


@router.delete("/jobs/{job_id}/sources/{source_id}")
async def delete_source(
    job_id: int,
    source_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    _editable(job)
    source = await db.get(AITestSource, source_id)
    if not source or source.job_id != job_id:
        raise NotFoundError("资料不存在")
    await db.delete(source)
    return {"code": 200, "message": "已删除", "data": {"id": source_id}}


@router.post("/jobs/{job_id}/start")
async def start_job(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.status in {"queued", "processing"}:
        raise ConflictError("任务已经在运行")
    if job.workflow_mode == "staged" and job.status not in {"draft", "failed", "cancelled"}:
        raise ConflictError("当前阶段请先审核冒烟、执行测试或选择继续生成")
    if job.workflow_mode != "staged" and job.status not in {"draft", "failed", "cancelled", "review_required"}:
        raise ConflictError("已发布任务不能重新生成，请创建新任务以保留执行记录")
    source_count = await db.scalar(select(func.count(AITestSource.id)).where(AITestSource.job_id == job_id))
    if not source_count and not job.project_url and not job.test_context:
        raise BadRequestError("请先上传资料、添加资料地址或填写项目地址或测试背景")
    job.status = "queued"
    job.stage = "queued"
    job.progress = 0
    job.error = None
    job.cancel_requested = 0
    job.completed_at = None
    await db.flush()
    return {"code": 200, "message": "已进入生成队列", "data": job_to_dict(job, source_count=int(source_count or 0))}


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.status == "queued":
        job.status, job.stage, job.progress = "cancelled", "cancelled", 100
    elif job.status == "processing":
        job.cancel_requested = 1
        job.stage = "cancelling"
    else:
        raise ConflictError("当前状态不能取消")
    return {"code": 200, "message": "已请求取消", "data": job_to_dict(job)}


@router.post("/jobs/{job_id}/cases/approve-all")
async def approve_all_drafts(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.workflow_mode == "staged":
        if not ((job.phase == "smoke" and job.status == "smoke_review")
                or (job.phase == "remaining" and job.status == "review_required")):
            raise ConflictError("当前阶段不能审核草稿")
    elif job.status not in {"review_required", "published"}:
        raise ConflictError("当前状态不能审核草稿")

    stmt = select(AITestCaseDraft).where(AITestCaseDraft.job_id == job_id)
    if job.workflow_mode == "staged":
        stmt = stmt.where(AITestCaseDraft.phase == job.phase)
    drafts = list((await db.execute(stmt.order_by(AITestCaseDraft.id))).scalars().all())
    roles = list((await db.execute(select(AITestCredential.label).where(
        AITestCredential.job_id == job_id))).scalars().all())
    ids: list[int] = []
    reviewed = 0
    for draft in drafts:
        if draft.validation_error or draft.published_case_id or draft.review_status == "rejected":
            continue
        try:
            draft_case = json.loads(draft.payload_json)
        except (TypeError, ValueError):
            continue
        if not has_executable_assertion(draft.case_type, draft_case):
            continue
        requirement_keys = set(json.loads(draft.requirement_keys or "[]"))
        valid_keys = set((await db.execute(select(AITestRequirement.requirement_key).where(
            AITestRequirement.job_id == job_id,
            AITestRequirement.requirement_key.in_(requirement_keys or {""}),
        ))).scalars().all())
        if not requirement_keys or requirement_keys != valid_keys:
            continue
        if draft.case_type == "ui" and roles:
            label = draft.role_label or (roles[0] if len(roles) == 1 else None)
            if label not in roles:
                continue
        if draft.review_status == "draft":
            draft.review_status = "approved"
            reviewed += 1
        if draft.review_status == "approved":
            ids.append(draft.id)
    await db.flush()
    return {"code": 200, "message": f"已审核通过 {reviewed} 条用例", "data": {
        "ids": ids, "reviewed": reviewed, "skipped": len(drafts) - len(ids),
    }}


@router.patch("/jobs/{job_id}/cases/{draft_id}")
async def update_draft(
    job_id: int,
    draft_id: int,
    payload: DraftUpdate,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    draft = await db.get(AITestCaseDraft, draft_id)
    if not draft or draft.job_id != job.id:
        raise NotFoundError("用例草稿不存在")
    if draft.published_case_id:
        raise ConflictError("已发布草稿不能再修改")
    if payload.review_status is not None:
        if payload.review_status not in {"draft", "approved", "rejected"}:
            raise BadRequestError("审核状态不合法")
        if payload.review_status == "approved":
            try:
                draft_case = json.loads(draft.payload_json)
            except (TypeError, ValueError):
                draft_case = {}
            if draft.validation_error or not has_executable_assertion(draft.case_type, draft_case):
                raise BadRequestError("用例缺少可判定断言或存在结构问题，不能审核通过")
            requirement_keys = set(json.loads(draft.requirement_keys or "[]"))
            valid_keys = set((await db.execute(select(AITestRequirement.requirement_key).where(
                AITestRequirement.job_id == job_id,
                AITestRequirement.requirement_key.in_(requirement_keys or {""}),
            ))).scalars().all())
            if not requirement_keys or requirement_keys != valid_keys:
                raise BadRequestError("用例未关联当前任务的有效需求点，不能审核通过")
        draft.review_status = payload.review_status
    if payload.role_label is not None:
        label = payload.role_label.strip()
        if label and not await db.scalar(select(AITestCredential.id).where(
            AITestCredential.job_id == job_id, AITestCredential.label == label)):
            raise BadRequestError("测试角色不存在")
        draft.role_label = label or None
        if draft.validation_error == "请选择有效的测试角色" and label:
            draft.validation_error = None
    if payload.module_name is not None:
        module = payload.module_name.strip() or "通用"
        if "\r" in module or "\n" in module:
            raise BadRequestError("模块名称不能包含换行")
        draft.module_name = module
    if payload.name is not None:
        if not payload.name.strip():
            raise BadRequestError("用例名称不能为空")
        current_payload = json.loads(draft.payload_json)
        current_payload["name"] = payload.name.strip()
        draft.name = payload.name.strip()
        draft.payload_json = _json(current_payload)
    if payload.payload is not None:
        normalized, error = normalize_case(payload.payload, project_url=job.project_url)
        if not normalized.get("name"):
            raise BadRequestError(error or "用例结构无效")
        draft.name = normalized["name"]
        draft.case_type = normalized["case_type"]
        draft.payload_json = _json(normalized)
        draft.validation_error = error
    await db.flush()
    await db.refresh(draft)
    return {"code": 200, "message": "已保存", "data": _draft_dict(draft)}


@router.post("/jobs/{job_id}/publish")
async def publish_cases(
    job_id: int,
    payload: PublishIn,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    staged = job.workflow_mode == "staged"
    if staged and ((job.phase == "smoke" and job.status not in {"smoke_review", "smoke_ready"})
                   or (job.phase == "remaining" and job.status not in {"review_required", "published"})):
        raise ConflictError("当前阶段不能发布用例")
    if not staged and job.status not in {"review_required", "published"}:
        raise ConflictError("当前状态不能发布用例")
    stmt = select(AITestCaseDraft).where(AITestCaseDraft.job_id == job_id)
    if staged:
        stmt = stmt.where(AITestCaseDraft.phase == job.phase)
    if payload.draft_ids:
        stmt = stmt.where(AITestCaseDraft.id.in_(payload.draft_ids))
    else:
        stmt = stmt.where(AITestCaseDraft.review_status == "approved")
    drafts = list((await db.execute(stmt.order_by(AITestCaseDraft.id))).scalars().all())
    if not drafts:
        raise BadRequestError("没有选中可发布的用例")
    if any(draft.review_status not in {"approved", "published"} for draft in drafts):
        raise ConflictError("请先审核通过所有选中的用例")
    if payload.draft_ids and set(payload.draft_ids) != {draft.id for draft in drafts}:
        raise ConflictError("所选用例不属于当前任务")
    role_rows = list((await db.execute(select(AITestCredential).where(
        AITestCredential.job_id == job_id))).scalars().all())
    credentials_by_label = {row.label: row for row in role_rows}
    created: list[dict] = []
    for draft in drafts:
        if draft.published_case_id:
            created.append({"draft_id": draft.id, "case_id": draft.published_case_id, "name": draft.name})
            continue
        if draft.validation_error:
            raise BadRequestError(f"用例「{draft.name}」未通过结构校验：{draft.validation_error}")
        try:
            case_data = json.loads(draft.payload_json)
        except (TypeError, ValueError) as exc:
            raise BadRequestError(f"用例「{draft.name}」内容损坏") from exc
        if not has_executable_assertion(draft.case_type, case_data):
            raise BadRequestError(f"用例「{draft.name}」缺少可判定断言，不能发布")
        requirement_keys = set(json.loads(draft.requirement_keys or "[]"))
        valid_keys = set((await db.execute(select(AITestRequirement.requirement_key).where(
            AITestRequirement.job_id == job_id,
            AITestRequirement.requirement_key.in_(requirement_keys or {""}),
        ))).scalars().all())
        if not requirement_keys or requirement_keys != valid_keys:
            raise BadRequestError(f"用例「{draft.name}」未关联当前任务的有效需求点")
        allowed = {
            "name", "case_type", "method", "url", "api_id", "request", "assertions", "ui_steps",
            "script_source", "api_steps", "pre_language", "pre_script", "pre_ref_case_id",
            "pre_dependencies", "post_language", "post_script", "post_dependencies",
            "post_db_conn_id", "db_conn_id", "param_dataset_id", "param_row_ids",
        }
        clean = {key: value for key, value in case_data.items() if key in allowed}
        credential = None
        if clean.get("case_type") == "ui" and role_rows:
            label = draft.role_label or (role_rows[0].label if len(role_rows) == 1 else None)
            credential = credentials_by_label.get(label) if label else None
            if credential is None:
                raise BadRequestError(f"用例「{draft.name}」未绑定有效的测试角色")
            draft.role_label = label
        if credential and has_screenshot(clean.get("ui_steps")) and not has_login_placeholder(clean.get("ui_steps")):
            raise BadRequestError(f"用例「{draft.name}」的截图步骤无法确认凭据字段，不能发布")
        case = TestCase(
            project_id=job.project_id,
            folder_id=await assign_folder(db, job.project_id, clean["name"], hint=draft.module_name),
            source="ai",
            source_ref=f"ai-job:{job.id}/draft:{draft.id}",
            **clean,
        )
        db.add(case)
        await db.flush()
        if credential and case.case_type == "ui":
            db.add(AITestCaseCredential(case_id=case.id, credential_id=credential.id))
        draft.review_status = "published"
        draft.published_case_id = case.id
        created.append({"draft_id": draft.id, "case_id": case.id, "name": case.name})
    if not created:
        raise ConflictError("选中的用例均已发布")
    job.status = "smoke_ready" if staged and job.phase == "smoke" else "published"
    job.stage = job.status
    await db.flush()
    return {"code": 200, "message": f"已发布 {len(created)} 条用例", "data": created}


router.include_router(ai_testing_execution.router)
