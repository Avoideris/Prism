"""AI case generation routes; transient drafts are only published on explicit confirmation."""
from __future__ import annotations
import hashlib, json
from typing import Any, Literal
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.database import get_db
from app.models.project import Project
from app.models.system import User
from app.models.testdesign import Api, Element, ElementPage, TestCase
from app.models.ai_case_traceability import AiCaseRequirement
from app.models.test_credentials import TestCredential, TestCaseCredential
from app.api.v1.projects import _load_project
from app.services.ai_case_generation import analyze_source, generate_cases, validate_cases
from app.services.case_folders import assign_folder
from app.services.docparser import extract_text
from ._shared import _validate_case_links

router = APIRouter(prefix="/ai-case-generator")
MAX_FILE_BYTES = 20 * 1024 * 1024
ALLOWED_SUFFIXES = {".pdf", ".docx", ".xlsx", ".txt", ".md", ".html", ".htm"}

class GenerateIn(BaseModel):
    project_id: int
    source_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    requirements: list[dict[str, Any]] = Field(min_length=1, max_length=40)

class PublishCase(BaseModel):
    requirement_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    module: str = Field(default="通用", max_length=128)
    case_type: Literal["api", "ui"]
    api_steps: list[dict[str, Any]] | None = None
    ui_steps: list[dict[str, Any]] | None = None
    credential_id: int | None = None

class PublishIn(BaseModel):
    project_id: int
    source_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    requirements: list[dict[str, Any]] = Field(min_length=1, max_length=40)
    cases: list[PublishCase] = Field(min_length=1, max_length=80)

@router.post("/analyze")
async def analyze(project_id: int = Form(...), source_text: str = Form(""), file: UploadFile | None = File(None),
                  _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    if await db.get(Project, project_id) is None:
        raise HTTPException(404, "项目不存在")
    text, parser, source_name = source_text.strip(), {"used_parser":"text"}, "粘贴文本"
    if file is not None:
        name = (file.filename or "upload").replace("\\","/").rsplit("/",1)[-1]
        suffix = "." + name.rsplit(".",1)[-1].lower() if "." in name else ""
        if suffix not in ALLOWED_SUFFIXES:
            raise HTTPException(415, "仅支持 PDF、DOCX、XLSX、TXT、MD、HTML")
        raw = await file.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise HTTPException(413, "文件不能超过 20MB")
        try:
            text, parser = extract_text(raw,name,file.content_type)
        except Exception as exc:
            raise HTTPException(400,f"文档解析失败：{exc}") from exc
        source_name = name
    if not text.strip():
        raise HTTPException(400,"请上传可读取的文件或粘贴文档内容")
    text = text[:60000]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:
        requirements, model = await analyze_source(db,text)
    except (ValueError,RuntimeError) as exc:
        raise HTTPException(422,str(exc)) from exc
    return {"source_digest":digest,"source_name":source_name,"parser":parser,"requirements":requirements,"model":model}

@router.post("/generate")
async def generate(data: GenerateIn, _: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    if await db.get(Project,data.project_id) is None:
        raise HTTPException(404,"项目不存在")
    try:
        cases, model = await generate_cases(db,data.project_id,data.requirements)
    except (ValueError,RuntimeError) as exc:
        raise HTTPException(422,str(exc)) from exc
    return {"cases":cases,"model":model}

@router.post("/publish")
async def publish(data: PublishIn, user: User = Depends(require_permission("case:manage")), db: AsyncSession = Depends(get_db)):
    await _load_project(db, data.project_id, user, write=True)
    requirement_map = {}
    used_requirement_ids = {case.requirement_id for case in data.cases}
    for item in data.requirements:
        req_id = str(item.get("id", "")).strip()
        title, description, evidence = (str(item.get(k, "")).strip() for k in ("title", "description", "evidence"))
        acceptance = item.get("acceptance")
        if (not req_id or req_id in requirement_map or not title or not description or not evidence
                or not isinstance(acceptance, list) or not acceptance
                or any(not isinstance(value, str) or not value.strip() for value in acceptance)):
            raise HTTPException(422, "发布需求元数据无效")
        requirement_map[req_id] = {"id": req_id, "title": title[:255],
            "module": str(item.get("module") or "通用")[:128], "description": description,
            "acceptance": acceptance[:12], "evidence": evidence}
    if not used_requirement_ids.issubset(requirement_map):
        raise HTTPException(422, "发布用例引用了未提交的需求点")
    credential_ids = {case.credential_id for case in data.cases if case.credential_id is not None}
    if credential_ids:
        valid_credentials = set((await db.execute(select(TestCredential.id).where(
            TestCredential.project_id == data.project_id, TestCredential.id.in_(credential_ids)
        ))).scalars())
        if credential_ids != valid_credentials:
            raise HTTPException(422, "登录角色必须属于当前项目")
    apis = set((await db.execute(select(Api.id).where(Api.project_id==data.project_id))).scalars())
    rows = (await db.execute(select(Element.id,Element.page_id).join(ElementPage,Element.page_id==ElementPage.id)
                             .where(ElementPage.project_id==data.project_id,Element.element_kind=="element"))).all()
    element_pages = {row.id:row.page_id for row in rows}
    page_ids = set((await db.execute(select(ElementPage.id).where(ElementPage.project_id==data.project_id))).scalars())
    submitted = [c.model_dump() for c in data.cases]
    reqs = [{"id":c.requirement_id,"module":c.module} for c in data.cases]
    try:
        valid = validate_cases({"cases":submitted},reqs,apis,element_pages,page_ids)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    requirement_rows = {}
    for req_id in used_requirement_ids:
        info = requirement_map[req_id]
        row = await db.scalar(select(AiCaseRequirement).where(
            AiCaseRequirement.project_id == data.project_id,
            AiCaseRequirement.source_digest == data.source_digest,
            AiCaseRequirement.requirement_key == req_id,
        ))
        if row is None:
            row = AiCaseRequirement(project_id=data.project_id, source_digest=data.source_digest,
                requirement_key=req_id, module=info["module"], title=info["title"],
                description=info["description"], acceptance_json=json.dumps(info["acceptance"], ensure_ascii=False),
                evidence=info["evidence"])
            db.add(row)
            await db.flush()
        requirement_rows[req_id] = row
    created=[]
    for index, case in enumerate(valid):
        api_steps=json.dumps(case.get("api_steps") or [],ensure_ascii=False)
        await _validate_case_links(db,project_id=data.project_id,api_id=None,
            api_steps=api_steps if case["case_type"]=="api" else None,
            pre_ref_case_id=None,db_conn_id=None,post_db_conn_id=None,param_dataset_id=None)
        folder=await assign_folder(db,data.project_id,case["title"],hint=case["module"])
        source_ref=f"ai-case:{data.source_digest[:12]}:{case['requirement_id']}"[:128]
        row=TestCase(project_id=data.project_id,folder_id=folder,name=case["title"],case_type=case["case_type"],
            api_steps=api_steps if case["case_type"]=="api" else None,
            ui_steps=json.dumps(case.get("ui_steps") or [],ensure_ascii=False) if case["case_type"]=="ui" else None,
            source="ai",source_ref=source_ref, ai_requirement_id=requirement_rows[case["requirement_id"]].id)
        db.add(row); await db.flush()
        credential_id = data.cases[index].credential_id
        if credential_id is not None:
            db.add(TestCaseCredential(case_id=row.id, credential_id=credential_id))
        created.append({"id":row.id,"name":row.name,"case_type":row.case_type,"requirement_id":case["requirement_id"],"source_ref":source_ref})
    return {"created":created,"count":len(created)}