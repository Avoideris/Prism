"""测试设计 API 路由：接口模块树(ApiModule) + 接口(Api) + 用例(TestCase) 的 CRUD、接口导入。"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.system import User
from app.models.testdesign import Api, ApiModule, TestCase, TestScript
from app.schemas.testdesign import (
    ApiCreate,
    ApiOut,
    ApiUpdate,
    CaseCreate,
    CaseOut,
    CaseUpdate,
)
from app.services.importer import detect_and_parse

router = APIRouter(prefix="/design", tags=["测试设计"])


# ==================== 接口模块树 ApiModule ====================
class ModuleCreate(BaseModel):
    project_id: int
    parent_id: int | None = None
    name: str


class ModuleUpdate(BaseModel):
    name: str | None = None
    parent_id: int | None = None


@router.get("/modules")
async def list_modules(
    project_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """接口模块树：返回项目下全部模块（扁平），前端按 parent_id 自行组装树。"""
    result = await db.execute(
        select(ApiModule)
        .where(ApiModule.project_id == project_id)
        .order_by(ApiModule.id)
    )
    modules = result.scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": m.id,
                "project_id": m.project_id,
                "parent_id": m.parent_id,
                "name": m.name,
                "source": m.source,
            }
            for m in modules
        ],
    }


@router.post("/modules")
async def create_module(
    data: ModuleCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    m = ApiModule(
        project_id=data.project_id,
        parent_id=data.parent_id,
        name=data.name,
        source="manual",
    )
    db.add(m)
    await db.flush()
    await db.refresh(m)
    return {"code": 200, "message": "已创建", "data": {"id": m.id, "name": m.name}}


@router.put("/modules/{module_id}")
async def update_module(
    module_id: int,
    data: ModuleUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    m = await db.get(ApiModule, module_id)
    if not m:
        raise NotFoundError("模块不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(m, k, v)
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": m.id}}


@router.delete("/modules/{module_id}")
async def delete_module(
    module_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除模块。其下接口的 module_id 置空（接口本身不删）。"""
    m = await db.get(ApiModule, module_id)
    if not m:
        raise NotFoundError("模块不存在")
    # 解绑挂在该模块下的接口
    rows = await db.execute(select(Api).where(Api.module_id == module_id))
    for a in rows.scalars().all():
        a.module_id = None
    await db.delete(m)
    return {"code": 200, "message": "已删除", "data": {"id": module_id}}


# ==================== 接口导入 ====================
class ImportIn(BaseModel):
    project_id: int
    source: str = "auto"  # auto / curl / openapi / postman / yapi / apifox
    content: str  # cURL 命令 / OpenAPI / Postman / YApi / ApiFox JSON(or YAML for OpenAPI)文本


@router.post("/apis/import")
async def import_apis(
    payload: ImportIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """接口导入：cURL / OpenAPI(JSON+YAML) / Postman / YApi / ApiFox。

    - cURL：解析为单条接口，挂"默认分组"模块。
    - OpenAPI：按 tag 分组建立/复用模块，把每个 path-method 落为接口挂到对应模块。
    - Postman Collection(v2.x)：按文件夹分组；递归处理子目录。
    - YApi：按 catid/分类名分组。
    - ApiFox：私有 JSON(apiDetail[]) 与 OpenAPI 导出均支持，按 folder 分组。
    无法解析时返回明确错误。
    """
    parsed = detect_and_parse(payload.content, content_type=payload.source)
    if not parsed:
        return {
            "code": 400,
            "message": "无法解析：请确认 source 与内容匹配（支持 cURL / OpenAPI(JSON+YAML) / Postman / YApi / ApiFox）。",
            "data": {"imported": 0},
        }

    project_id = payload.project_id

    # 模块缓存：(项目, 模块名) → module_id，避免重复建
    module_cache: dict[str, int] = {}
    # 一次查询项目已有模块名，便于复用
    existing = await db.execute(
        select(ApiModule).where(ApiModule.project_id == project_id)
    )
    for m in existing.scalars().all():
        module_cache[m.name] = m.id

    async def _ensure_module(name: str, src: str) -> int:
        if name in module_cache:
            return module_cache[name]
        m = ApiModule(project_id=project_id, parent_id=None, name=name, source=src)
        db.add(m)
        await db.flush()
        await db.refresh(m)
        module_cache[name] = m.id
        return m.id

    created: list[dict] = []
    for item in parsed:
        src = item.get("source", "openapi")
        if src == "curl":
            mod_name = "默认分组"
            mod_id = await _ensure_module(mod_name, "curl")
        else:
            mod_name = item.get("module") or "默认分组"
            # 模块来源随导入来源：postman / yapi / apifox / openapi
            mod_id = await _ensure_module(mod_name, src if src in {"openapi", "postman", "yapi", "apifox"} else "openapi")

        headers = item.get("headers")
        params = item.get("params")
        body = None
        if "body" in item and item.get("body") is not None:
            body = json.dumps(item["body"], ensure_ascii=False)
        api = Api(
            project_id=project_id,
            module_id=mod_id,
            name=item.get("name") or item.get("path") or "接口",
            method=item.get("method", "GET").upper(),
            path=item.get("path") or "",
            headers=json.dumps(headers, ensure_ascii=False) if headers else None,
            params=json.dumps(params, ensure_ascii=False) if params else None,
            body=body,
        )
        db.add(api)
        await db.flush()
        await db.refresh(api)
        created.append({"id": api.id, "name": api.name, "method": api.method, "path": api.path})

    return {
        "code": 200,
        "message": f"已导入 {len(created)} 个接口",
        "data": {"imported": len(created), "apis": created},
    }


# ==================== 接口 Api ====================
@router.get("/apis", response_model=list[ApiOut])
async def list_apis(
    project_id: int | None = None,
    module_id: int | None = None,
    keyword: str | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """接口列表，支持按项目、模块、关键字过滤。

    module_id：按接口所属模块筛选（需求"按接口模块搜索"）；传 0 表示未分组（module_id is null）。
    """
    stmt = select(Api)
    if project_id is not None:
        stmt = stmt.where(Api.project_id == project_id)
    if module_id is not None:
        if module_id == 0:
            stmt = stmt.where(Api.module_id.is_(None))
        else:
            stmt = stmt.where(Api.module_id == module_id)
    if keyword:
        stmt = stmt.where(Api.name.contains(keyword))
    stmt = stmt.order_by(Api.id.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/apis", response_model=ApiOut)
async def create_api(
    data: ApiCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建接口。"""
    api = Api(**data.model_dump())
    db.add(api)
    await db.flush()
    await db.refresh(api)
    return api


@router.put("/apis/{api_id}", response_model=ApiOut)
async def update_api(
    api_id: int,
    data: ApiUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新接口。"""
    api = await db.get(Api, api_id)
    if not api:
        raise NotFoundError("接口不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(api, k, v)
    await db.flush()
    await db.refresh(api)
    return api


@router.delete("/apis/{api_id}")
async def delete_api(
    api_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除接口。"""
    api = await db.get(Api, api_id)
    if not api:
        raise NotFoundError("接口不存在")
    await db.delete(api)
    return {"code": 200, "message": "已删除", "data": {"id": api_id}}


# ==================== 用例 TestCase ====================
@router.get("/cases", response_model=list[CaseOut])
async def list_cases(
    project_id: int | None = None,
    keyword: str | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用例列表。"""
    stmt = select(TestCase)
    if project_id is not None:
        stmt = stmt.where(TestCase.project_id == project_id)
    if keyword:
        stmt = stmt.where(TestCase.name.contains(keyword))
    stmt = stmt.order_by(TestCase.id.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用例详情（供详情页加载）。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    return case


@router.post("/cases", response_model=CaseOut)
async def create_case(
    data: CaseCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建用例。"""
    case = TestCase(**data.model_dump())
    db.add(case)
    await db.flush()
    await db.refresh(case)
    return case


@router.put("/cases/{case_id}", response_model=CaseOut)
async def update_case(
    case_id: int,
    data: CaseUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新用例。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(case, k, v)
    await db.flush()
    await db.refresh(case)
    return case


@router.delete("/cases/{case_id}")
async def delete_case(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除用例。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    await db.delete(case)
    return {"code": 200, "message": "已删除", "data": {"id": case_id}}


# ==================== 前置脚本模板 TestScript ====================
# 用例可"引用"脚本模板：引用时把 content 复制进 TestCase.pre_script，
# 之后编辑该用例的 pre_script 不影响原始模板（即需求"编辑不影响原脚本"）。
class ScriptCreate(BaseModel):
    project_id: int
    name: str
    language: str = "python"  # python / js
    content: str = ""
    dependencies: str | None = None  # JSON 数组字符串


class ScriptUpdate(BaseModel):
    name: str | None = None
    language: str | None = None
    content: str | None = None
    dependencies: str | None = None


class ScriptOut(BaseModel):
    id: int
    project_id: int
    name: str
    language: str
    content: str
    dependencies: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True


@router.get("/scripts", response_model=list[ScriptOut])
async def list_scripts(
    project_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """前置脚本模板列表。"""
    stmt = select(TestScript)
    if project_id is not None:
        stmt = stmt.where(TestScript.project_id == project_id)
    stmt = stmt.order_by(TestScript.id.desc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/scripts", response_model=ScriptOut)
async def create_script(
    data: ScriptCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    s = TestScript(**data.model_dump())
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return s


@router.put("/scripts/{script_id}", response_model=ScriptOut)
async def update_script(
    script_id: int,
    data: ScriptUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    s = await db.get(TestScript, script_id)
    if not s:
        raise NotFoundError("脚本不存在")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(s, k, v)
    await db.flush()
    await db.refresh(s)
    return s


@router.delete("/scripts/{script_id}")
async def delete_script(
    script_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    s = await db.get(TestScript, script_id)
    if not s:
        raise NotFoundError("脚本不存在")
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": script_id}}
