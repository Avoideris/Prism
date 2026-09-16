"""接口管理：五格式导入、CRUD、单接口调试（Apifox 式「发送」）、内置函数目录。"""
import asyncio
import json
import time
from typing import Any
import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import ConflictError, NotFoundError
from app.core.body import parse_body_payload
from app.core.kv import parse_kv_map
from app.database import get_db
from app.models.system import User
from app.models.project import Environment
from app.models.testdesign import Api, ApiFixture, ApiModule
from app.runner.api_runner import ApiCaseRunner
from app.runner.builtins import catalog as builtins_catalog
from app.runner.precondition import is_js, run_pre_js, run_pre_python, unknown_language_note
from app.services.debug_refcase import run_ref_case_for_debug
from app.runner.varsub import find_unresolved, render_deep, render_vars, unresolved_error, unroutable_url_error
from app.schemas.testdesign import ApiCreate, ApiOut, ApiUpdate
from app.services.importer import detect_and_parse
from app.services.variables import load_project_variables
from ._shared import _validate_module_project
router = APIRouter()
# ==================== 接口导入 ====================
class ImportIn(BaseModel):
    project_id: int
    source: str = "auto"  # auto / curl / openapi / postman / yapi / apifox
    content: str  # cURL 命令 / OpenAPI / Postman / YApi / ApiFox JSON(or YAML for OpenAPI)文本


@router.post("/apis/import")
async def import_apis(
    payload: ImportIn,
    _: User = Depends(require_permission("api:manage")),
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
    _: User = Depends(require_permission("api:manage")),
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
    _: User = Depends(require_permission("api:manage")),
    db: AsyncSession = Depends(get_db),
):
    """新建接口。"""
    await _validate_module_project(db, data.module_id, data.project_id)
    api = Api(**data.model_dump())
    db.add(api)
    await db.flush()
    await db.refresh(api)
    return api


@router.put("/apis/{api_id}", response_model=ApiOut)
async def update_api(
    api_id: int,
    data: ApiUpdate,
    _: User = Depends(require_permission("api:manage")),
    db: AsyncSession = Depends(get_db),
):
    """更新接口。"""
    api = await db.get(Api, api_id)
    if not api:
        raise NotFoundError("接口不存在")
    payload = data.model_dump(exclude_unset=True)
    if "module_id" in payload:
        await _validate_module_project(db, payload["module_id"], api.project_id)
    for k, v in payload.items():
        setattr(api, k, v)
    await db.flush()
    await db.refresh(api)
    return api


@router.delete("/apis/{api_id}")
async def delete_api(
    api_id: int,
    _: User = Depends(require_permission("api:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除接口。

    被接口夹具引用时拒绝删除（409）并列出夹具名。SQLite 上外键 ondelete 默认不生效
    （PRAGMA foreign_keys 关着），指望数据库拦会静默放过、留下指向空气的
    setup_api_id，执行期才炸在线程池里。守卫必须在应用层。
    """
    api = await db.get(Api, api_id)
    if not api:
        raise NotFoundError("接口不存在")
    rows = await db.execute(
        select(ApiFixture.name).where(
            (ApiFixture.setup_api_id == api_id) | (ApiFixture.teardown_api_id == api_id)
        )
    )
    used_by = sorted(set(rows.scalars().all()))
    if used_by:
        raise ConflictError(
            f"接口「{api.name}」仍被 {len(used_by)} 个接口夹具引用"
            f"（{'、'.join(used_by)}），请先在「接口管理 → 夹具」里改掉或删除这些夹具"
        )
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
    :param project_id: 可选项目；提供则加载该项目变量，url/headers/params/body 里的
        ``${字段名}`` 会被替换。不给就只有内置函数生效，``${字段名}`` 一律算未命中 → 拒发。
    :param extractors: 可选，提取器 JSON 数组 [{name,source,expr,scope}]（§5.35）。
        给了就在拿到响应后当场跑一遍，结果放 ``extractions`` 回给界面——**只验不写**，
        调试不会往项目变量里落值（那是执行期的事，调试改库会让"跑一次看看"有副作用）。
    :param pre_script: 可选，前置脚本原文（编辑器里当下的内容，不是库里的，与 headers/body
        同口径）。给了就**先跑它再发请求**，它 ``set_var`` 的变量参与后续渲染——
        否则 ``${captcha_code}`` 这类“跑起来才有”的变量在调试里永远未命中，
        调试与执行又各说一套。仍然**不往变量表写值**（同提取器，只验不写）。
    :param pre_language: ``python`` / ``js``，缺省 python。
    """
    method: str = "GET"
    path: str
    headers: str | None = None
    params: str | None = None
    body: str | None = None
    env_id: int | None = None
    project_id: int | None = None
    extractors: str | None = None
    pre_script: str | None = None
    pre_language: str | None = None
    ref_case_id: int | None = None


# KV / body 解析统一走 app.core：调试端点与执行引擎共用一份，避免解析口径分叉
_kv_rows_to_dict = parse_kv_map
_body_payload = parse_body_payload


def _debug_extractors(raw: str | None) -> list[dict]:
    """调试请求里的提取器文本 → 列表。解析不了当没配（调试不该因为这个不发请求）。"""
    if not raw or not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


@router.get("/builtins")
async def list_builtins(_: User = Depends(require_permission("api:manage"))):
    """内置函数清单（分组 + 调用写法 + 说明 + 现场求值的示例输出）。

    直接吐 ``runner/builtins.catalog()``，界面上那份清单因此不可能与真实现漂开：
    加一个函数只改注册表，清单自动多一条；删了函数清单自动少一条。
    前端自己维护一份常量的做法本仓栽过（登录页那六面刻着平台没有的用法），不重演。
    """
    return {"code": 200, "message": "ok", "data": builtins_catalog()}


@router.post("/apis/debug")
async def debug_api(
    payload: ApiDebugReq,
    _: User = Depends(require_permission("api:manage")),
    db: AsyncSession = Depends(get_db),
):
    """单接口调试：按 method/path/headers/params/body 发一次真实请求，返回响应与耗时。

    选了 env_id 时用环境 base_url 拼前缀，并叠加环境级 headers（接口 headers 优先）。
    无 env_id 时 path 需含完整 scheme。
    此端点不跑断言、不落任何用例资产，仅供接口页"发一次看看"；带了 ``extractors`` 时会把
    提取器**当场验一遍**（只回结果，不往变量表写值）。

    给了 project_id 就加载项目变量，url / headers 值 / params 值 / body 一律过
    ``render_vars``（``${字段名}`` 与内置函数），口径与执行引擎完全一致——变量表都取自
    ``services/variables.load_project_variables``，两边不许各查一次库。

    返回 ``{ok, status, headers, body, elapsed_ms, request, extractions, error, unresolved}``。
    ``request`` 是
    **渲染后**的真实请求回声，界面上「请求地址 / 请求参数」就显示它：替换成了什么，只有这里
    能证明，前端不重算。占位符有未命中的（变量名/内置函数名写错）**一律拒发**，
    回 ``ok=false`` + ``unresolved`` 列出是哪些——见 `runner/varsub.unresolved_error`。
    """
    variables: dict[str, str] = {}
    if payload.project_id is not None:
        variables, _sets, _notes = await load_project_variables(db, payload.project_id)

    # 引用用例（调试期参数，不入资产）：先真跑那条用例，把它提取的变量（token 最
    # 典型）并进来。跑的是执行期同一条路，递归与防环一致；超时和失败阻断是调试特有。
    # 顺序：引用用例 → 本接口前置脚本 → 渲染 → 发请求（反了前置就拿不到 token）。
    ref_info: dict[str, Any] | None = None
    if payload.ref_case_id is not None:
        ref_res = await run_ref_case_for_debug(
            db, ref_case_id=payload.ref_case_id, env_id=payload.env_id
        )
        ref_info = ref_res["ref_case"]
        variables.update(ref_res["variables"])
        if not ref_res["ok"]:
            return {
                "ok": False,
                "error": f"引用用例执行失败: {ref_info.get('error') or ref_info.get('status')}",
                "request": None,
                "ref_case": ref_info,
                "pre": None,
            }

    # 前置脚本：调试也跑一遍，跑的是**执行期同一个沙箱函数**（`run_pre_python` /
    # `run_pre_js`，与 `api_runner._exec_pre_script` 同一份），否则“调试通了”证明不了
    # “执行也能通”——本仓在替换口径上栽过这条。它 set_var 的变量参与下面的渲染。
    pre_info: dict[str, Any] | None = None
    pre_src = (payload.pre_script or "").strip()
    if pre_src:
        pre_lang = (payload.pre_language or "python").lower()
        pre_started = time.time()
        if pre_lang == "python":
            # 沙箱是阻塞的（subprocess.run + 30s 超时），直接在 async 端点里调会把
            # 整个事件循环卡住——放到线程里跑（同 `debug_script`）。
            pre_res = await asyncio.to_thread(run_pre_python, pre_src, dict(variables))
        elif is_js(pre_lang):
            pre_res = await asyncio.to_thread(run_pre_js, pre_src, dict(variables))
        else:
            # 与执行期共用同一份话术（§1.5）。执行期三条路现在都留痕了，调试端点
            # 若还自己拼一句，语言表一改就会两边不一致。
            pre_res = {
                "ok": False,
                "skipped": True,
                "error": unknown_language_note(pre_lang),
            }
        pre_info = {
            "ok": bool(pre_res.get("ok")),
            "skipped": bool(pre_res.get("skipped")),
            "error": pre_res.get("error"),
            "output": pre_res.get("output") or "",
            "set_vars": pre_res.get("set_keys") or [],
            "elapsed_ms": int((time.time() - pre_started) * 1000),
        }
        if pre_res.get("ok"):
            # 并回的口径与执行侧一字不差（`_exec_pre_script` 也是直接 update）：
            # 这里多做一道类型规整的话，两边又会在“数字变量怎么替”上分叉。
            new_vars = pre_res.get("variables")
            if isinstance(new_vars, dict):
                variables.update(new_vars)
        elif not pre_res.get("skipped"):
            # 前置真失败就不发了（执行期这时是该步 error，§5.39）；
            # skipped（如 JS 未装 quickjs）不阻断，与执行期一致。
            return {
                "ok": False,
                "status": None,
                "headers": {},
                "body": None,
                "elapsed_ms": 0,
                "request": None,
                "error": f"前置条件执行失败: {pre_res.get('error')}",
                "unresolved": [],
                "pre": pre_info,
            }

    # base_url 与环境 headers
    base_url = ""
    env_headers: dict[str, str] = {}
    if payload.env_id is not None:
        env = await db.get(Environment, payload.env_id)
        if env:
            base_url = (env.base_url or "").rstrip("/")
            env_headers = _kv_rows_to_dict(env.headers)
    # 点一次「发送」= 一个内置函数求值作用域（§5.34）：path / headers / params / body
    # 共用这一份，${$uuid} 在 captcha 与 uuid 两个字段里于是同值。与执行侧同口径
    # （`api_runner._do_request` 每个请求清一次），否则调试与执行又会各说一套。
    eval_cache: dict[str, str] = {}
    path = render_vars(payload.path, variables, eval_cache) or ""
    url = path if (path.startswith("http://") or path.startswith("https://")) else f"{base_url}{path}"

    raw_headers = {**env_headers, **_kv_rows_to_dict(payload.headers)}
    raw_params = _kv_rows_to_dict(payload.params)
    bkind, raw_body = _body_payload(payload.body)

    headers = render_deep(raw_headers, variables, eval_cache)
    params = render_deep(raw_params, variables, eval_cache)
    bdata = render_deep(raw_body, variables, eval_cache)

    request_echo = {
        "method": payload.method.upper(),
        "url": url,
        "headers": headers,
        "params": params,
        "body_kind": bkind,
        "body": bdata,
    }

    # 拒发闸门与执行引擎同一个函数（`api_runner._do_request` 也调它）：调试放过、执行拦下
    # 的话，"调试通了"就又一次证明不了"执行能通"。传的是渲染前的原文。
    gate_fields = {
        "请求地址": payload.path,
        "请求头": raw_headers,
        "查询参数": raw_params,
        "请求体": raw_body,
    }
    gate = unresolved_error(gate_fields, variables, aborted="未发送请求")
    if gate:
        unresolved: list[str] = []
        for value in gate_fields.values():
            for token in find_unresolved(value, variables):
                if token not in unresolved:
                    unresolved.append(token)
        return {
            "ok": False,
            "status": None,
            "headers": {},
            "body": None,
            "elapsed_ms": 0,
            "request": request_echo,
            "error": gate,
            "unresolved": unresolved,
            "pre": pre_info,
        }

    # 上面那句"无 env_id 时 path 需含完整 scheme"是个前提，不是护栏：没满足时原来直接发，
    # httpx 回一句英文的 missing protocol。这里跟执行侧共用同一个闸门，报出到底是
    # 没选环境、还是环境的 base_url 漏了协议头。
    gate = unroutable_url_error(url, base_url=base_url, path=payload.path, aborted="未发送请求")
    if gate:
        return {
            "ok": False,
            "status": None,
            "headers": {},
            "body": None,
            "elapsed_ms": 0,
            "request": request_echo,
            "error": gate,
            "unresolved": [],
            "pre": pre_info,
        }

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
        elapsed_ms = int((time.time() - start) * 1000)
        return {
            "ok": True,
            "status": resp.status_code,
            "headers": {k: v for k, v in dict(resp.headers).items()},
            "body": body,
            "elapsed_ms": elapsed_ms,
            "request": request_echo,
            # 提取器当场验一遍（§5.35）。复用执行器那份 `_extract`，不在这里重写一套——
            # 否则"调试说取到了"就又一次证明不了"执行也取得到"。
            "extractions": ApiCaseRunner._extract(
                {"extractors": _debug_extractors(payload.extractors)},
                {
                    "status_code": resp.status_code,
                    "headers": dict(resp.headers),
                    # dict(resp.headers) 会把多条 Set-Cookie 压成一条，cookie 来源必须走这里
                    "cookies": dict(resp.cookies),
                    "body": body,
                },
                elapsed_ms,
            ),
            "pre": pre_info,
        }
    except Exception as e:  # noqa: BLE001
        return {
            "ok": False,
            "status": None,
            "headers": {},
            "body": None,
            "elapsed_ms": int((time.time() - start) * 1000),
            "error": str(e),
            # 请求回声在失败分支也要给：地址拼错/变量没替换上正是最常见的失败原因，
            # 这时候"发出去的到底是什么"比错误文本本身更能定位问题。
            "request": request_echo,
            "pre": pre_info,
        }

