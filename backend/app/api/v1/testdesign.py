"""测试设计 API 路由：接口模块树(ApiModule) + 接口(Api) + 用例(TestCase) 的 CRUD、接口导入。"""
import asyncio
import json
import time
from datetime import datetime
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.core.kv import parse_kv_map
from app.database import get_db
from app.models.system import User
from app.models.project import Environment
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
from app.services.browser_recorder import (
    RecorderStartError,
    get_recording,
    recording_info,
    start_recording,
    stop_recording,
)

router = APIRouter(prefix="/design", tags=["测试设计"])


class RecordingStartIn(BaseModel):
    project_id: int
    name: str
    url: str


@router.post("/recordings/start")
async def start_browser_recording(
    data: RecordingStartIn,
    _: User = Depends(get_current_user_dep),
):
    """启动本机 Playwright codegen，用户可在弹出的浏览器中完成操作。"""
    parsed = urlparse(data.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"code": 400, "message": "请输入完整的 http/https 地址", "data": None}
    try:
        # start_recording 里有 2 秒探活（确认 codegen 没有起来就退），
        # 放到线程里跑，别把单 worker 的事件循环堵住。
        recording = await asyncio.to_thread(
            start_recording, data.project_id, data.name.strip() or "录制 UI 用例", data.url.strip()
        )
    except RecorderStartError as exc:
        return {
            "code": 500,
            "message": (
                f"Playwright 录制进程启动后立即退出（退出码 {exc.exit_code}）："
                f"{exc.detail or '子进程没有任何输出'}"
            ),
            "data": None,
        }
    except OSError as exc:
        return {
            "code": 500,
            "message": f"无法启动 Playwright 录制：{type(exc).__name__}: {exc}。请先安装 playwright 并执行 playwright install chromium",
            "data": None,
        }
    return {"code": 200, "message": "浏览器已打开，请开始操作", "data": recording_info(recording)}


@router.get("/recordings/{recording_id}")
async def get_browser_recording(
    recording_id: str,
    _: User = Depends(get_current_user_dep),
):
    recording = get_recording(recording_id)
    if not recording:
        raise NotFoundError("录制会话不存在或服务已重启")
    return {"code": 200, "message": "success", "data": recording_info(recording)}


@router.post("/recordings/{recording_id}/stop")
async def stop_browser_recording(
    recording_id: str,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """停止录制，保存 pytest 脚本并创建可执行的 UI 测试用例。"""
    try:
        recording, script = await asyncio.to_thread(stop_recording, recording_id)
    except KeyError:
        raise NotFoundError("录制会话不存在或服务已重启")
    if not script:
        info = recording_info(recording)
        # 分清两种「没脚本」：进程自己死了（环境问题，要给日志）vs 用户没操作（提示重来）
        reason = (
            f"录制进程已退出（退出码 {info['exit_code']}）：{info['error'] or '子进程没有任何输出'}"
            if info["error"]
            else "请至少在浏览器中完成一次操作后再停止录制"
        )
        return {
            "code": 400,
            "message": f"没有生成脚本：{reason}",
            "data": info,
        }
    template = TestScript(
        project_id=recording.project_id,
        name=f"{recording.name}（录制脚本）",
        language="python",
        content=script,
        dependencies=json.dumps(["pytest", "pytest-playwright", "playwright"], ensure_ascii=False),
    )
    case = TestCase(
        project_id=recording.project_id,
        name=recording.name,
        case_type="ui",
        url=recording.url,
        ui_steps="[]",
        script_source=script,
    )
    db.add_all([template, case])
    await db.flush()
    await db.refresh(case)
    return {
        "code": 200,
        "message": "录制脚本和 UI 测试用例已生成",
        "data": {"case_id": case.id, "script_id": template.id, "script": script},
    }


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


# ==================== 单接口调试（Apifox 式「发送」） ====================
class ApiDebugReq(BaseModel):
    """单接口调试请求。

    :param method: HTTP 方法。
    :param path: 接口路径。无 env_id 时需为完整 URL（含 scheme），有 env_id 时拼到环境 base_url 后。
    :param headers: KV 行数组 JSON 文本 [{key,value,comment}]，或旧 Record 形态。
    :param params: query KV 行数组 JSON 文本。
    :param body: body 模型 JSON 文本 {_t:"json|form|raw",content,form}，或裸 JSON。
    :param env_id: 可选环境；提供则用其 base_url 做前缀 + 注入环境级 headers。
    """
    method: str = "GET"
    path: str
    headers: str | None = None
    params: str | None = None
    body: str | None = None
    env_id: int | None = None


# KV 解析统一走 app.core.kv：调试端点与执行引擎共用一份，避免解析口径分叉
_kv_rows_to_dict = parse_kv_map


def _body_payload(body_raw: str | None):
    """把 body 模型文本解析为 (json/content/params_for_form, content_str) 供 httpx。
    返回 (kind, data)：kind=none→(None,None)；json→('json', obj)；form→('data', dict)；raw→('content', str)。"""
    if not body_raw or not body_raw.strip():
        return ("none", None)
    try:
        data = json.loads(body_raw)
    except Exception:  # noqa: BLE001
        return ("content", body_raw)  # 非 JSON → raw 文本
    if isinstance(data, dict) and "_t" in data:
        t = data.get("_t")
        if t == "json":
            try:
                return ("json", json.loads(data.get("content", "") or "{}"))
            except Exception:  # noqa: BLE001
                return ("content", data.get("content", ""))
        if t == "form":
            rows = data.get("form", []) or []
            d = {str(r.get("key", "")).strip(): str(r.get("value", "")) for r in rows if isinstance(r, dict) and str(r.get("key", "")).strip()}
            return ("data", d)
        if t == "raw":
            return ("content", data.get("content", ""))
        return ("content", json.dumps(data, ensure_ascii=False))
    if isinstance(data, (dict, list)):
        return ("json", data)
    return ("content", body_raw)


@router.post("/apis/debug")
async def debug_api(
    payload: ApiDebugReq,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """单接口调试：按 method/path/headers/params/body 发一次真实请求，返回响应与耗时。

    选了 env_id 时用环境 base_url 拼前缀，并叠加环境级 headers（接口 headers 优先）。
    无 env_id 时 path 需含完整 scheme；返回 {ok, status, headers, body, elapsed_ms, error}。
    此端点不发起到被测系统的断言/提取，不做用例资产，仅供接口页"发一次看看"。
    """
    # base_url 与环境 headers
    base_url = ""
    env_headers: dict[str, str] = {}
    if payload.env_id is not None:
        env = await db.get(Environment, payload.env_id)
        if env:
            base_url = (env.base_url or "").rstrip("/")
            env_headers = _kv_rows_to_dict(env.headers)
    url = payload.path if (payload.path.startswith("http://") or payload.path.startswith("https://")) else f"{base_url}{payload.path}"

    headers = {**env_headers, **_kv_rows_to_dict(payload.headers)}
    params = _kv_rows_to_dict(payload.params)
    bkind, bdata = _body_payload(payload.body)

    start = time.time()
    try:
        kw: dict = {"headers": headers, "params": params}
        if bkind == "json":
            kw["json"] = bdata
        elif bkind == "data":
            kw["data"] = bdata
        elif bkind == "content":
            kw["content"] = bdata.encode() if isinstance(bdata, str) else bdata
        # none: 不带 body
        # AsyncClient：避免同步 httpx.Client 在 async 端点里阻塞事件循环（自连更会死锁）。
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            resp = await client.request(payload.method.upper(), url, **kw)
        try:
            body: object = resp.json()
        except Exception:  # noqa: BLE001
            body = resp.text
        return {
            "ok": True,
            "status": resp.status_code,
            "headers": {k: v for k, v in dict(resp.headers).items()},
            "body": body,
            "elapsed_ms": int((time.time() - start) * 1000),
        }
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "status": None,
            "headers": {},
            "body": None,
            "elapsed_ms": int((time.time() - start) * 1000),
            "error": str(e),
        }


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
