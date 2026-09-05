"""测试设计 API 路由：接口模块树(ApiModule) + 接口(Api) + 用例(TestCase) 的 CRUD、接口导入。"""
import asyncio
import json
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    UnauthorizedError,
)
from app.core.body import parse_body_payload
from app.core.kv import parse_kv_map
from app.database import get_db
from app.models.mixins import utcnow
from app.models.system import User
from app.models.project import DBConnection, Environment, ParamDataset, Project
from app.models.testdesign import (
    Api,
    ApiFixture,
    ApiModule,
    Element,
    ElementPage,
    RecordingSession,
    Suite,
    TestCase,
    TestScript,
)
from app.runner.api_runner import ApiCaseRunner
from app.runner.builtins import catalog as builtins_catalog
from app.runner.precondition import run_pre_js, run_pre_python
from app.services.debug_refcase import run_ref_case_for_debug
from app.runner.varsub import (
    find_unresolved,
    render_deep,
    render_vars,
    unresolved_error,
    unroutable_url_error,
)
from app.schemas.testdesign import (
    ApiCreate,
    ApiFixtureCreate,
    ApiFixtureOut,
    ApiFixtureUpdate,
    ApiOut,
    ApiUpdate,
    CaseCreate,
    CaseOut,
    CaseUpdate,
)
from app.services.importer import detect_and_parse
from app.services.codegen_parser import parse_codegen_script
from app.services.browser_recorder import (
    RecorderStartError,
    get_recording,
    recording_info,
    start_recording,
    stop_recording,
)
from app.services import local_recording
from app.services.recorder_import import RecorderImportError, convert_recorder_json
from app.services.variables import load_project_variables

router = APIRouter(prefix="/design", tags=["测试设计"])


def _json_api_ids(raw: str | None) -> set[int]:
    if not raw:
        return set()
    try:
        steps = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise BadRequestError("接口步骤不是有效的 JSON") from exc
    if not isinstance(steps, list):
        raise BadRequestError("接口步骤必须是数组")
    ids: set[int] = set()
    for step in steps:
        if not isinstance(step, dict):
            raise BadRequestError("接口步骤中的每一项必须是对象")
        api_id = step.get("api_id")
        if api_id is not None:
            if not isinstance(api_id, int):
                raise BadRequestError("接口步骤的 api_id 必须是整数")
            ids.add(api_id)
        legacy_ids = step.get("api_ids")
        if legacy_ids is not None and not isinstance(legacy_ids, list):
            raise BadRequestError("接口步骤的 api_ids 必须是整数数组")
        for legacy_id in legacy_ids or []:
            if not isinstance(legacy_id, int):
                raise BadRequestError("接口步骤的 api_ids 必须是整数数组")
            ids.add(legacy_id)
    return ids


async def _validate_case_links(
    db: AsyncSession,
    *,
    project_id: int,
    api_id: int | None,
    api_steps: str | None,
    pre_ref_case_id: int | None,
    db_conn_id: int | None,
    post_db_conn_id: int | None,
    param_dataset_id: int | None,
    current_case_id: int | None = None,
) -> None:
    api_ids = _json_api_ids(api_steps)
    if api_id is not None:
        api_ids.add(api_id)
    if api_ids:
        rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
        apis = list(rows.scalars().all())
        missing = sorted(api_ids - {api.id for api in apis})
        if missing:
            raise NotFoundError(f"引用的接口不存在：{missing}")
        if any(api.project_id != project_id for api in apis):
            raise BadRequestError("用例引用的接口必须属于当前项目")

    if pre_ref_case_id is not None:
        if pre_ref_case_id == current_case_id:
            raise BadRequestError("用例不能把自己设为前置引用")
        ref_case = await db.get(TestCase, pre_ref_case_id)
        if ref_case is None:
            raise NotFoundError("前置引用用例不存在")
        if ref_case.project_id != project_id:
            raise BadRequestError("前置引用用例必须属于当前项目")

    conn_ids = {value for value in (db_conn_id, post_db_conn_id) if value is not None}
    if conn_ids:
        rows = await db.execute(select(DBConnection).where(DBConnection.id.in_(conn_ids)))
        connections = list(rows.scalars().all())
        missing = sorted(conn_ids - {conn.id for conn in connections})
        if missing:
            raise NotFoundError(f"数据库连接不存在：{missing}")
        if any(conn.project_id not in (None, project_id) for conn in connections):
            raise BadRequestError("数据库连接必须属于当前项目或为全局连接")

    if param_dataset_id is not None:
        dataset = await db.get(ParamDataset, param_dataset_id)
        if dataset is None:
            raise NotFoundError("参数化数据集不存在")
        if dataset.project_id != project_id:
            raise BadRequestError("参数化数据集必须属于当前项目")


async def _validate_module_project(
    db: AsyncSession, module_id: int | None, project_id: int
) -> None:
    if module_id is None:
        return
    module = await db.get(ApiModule, module_id)
    if module is None:
        raise NotFoundError("接口模块不存在")
    if module.project_id != project_id:
        raise BadRequestError("接口模块必须属于当前项目")


# codegen 支持的本机发行版。空串 = Playwright 自带 Chromium（默认，与改动前一致）。
RECORD_CHANNELS = {"", "chrome", "msedge"}


class RecordingStartIn(BaseModel):
    project_id: int
    name: str
    url: str
    # 前端那个「用本机 Chrome 录制」勾选框。给默认值是硬要求：
    # 旧前端（浏览器里缓存的旧 JS）不会带这个字段，不给默认会直接 422。
    browser_channel: str = ""


@router.get("/recordings/capabilities")
async def recorder_capabilities(user: User = Depends(get_current_user_dep)) -> dict:
    """录制位置的默认值该给哪个 —— 由服务端环境决定，不让前端猜。

    注册顺序必须在 `GET /recordings/{recording_id}` **之前**：FastAPI 按声明顺序
    匹配，反过来的话 "capabilities" 会被当成 recording_id 吃掉，永远返回 404。

    前端拿到 server_recording=true 就默认「服务器浏览器」（点一下直接弹窗，最省事），
    false 就默认「我的电脑」并把 reason 显示出来（用户才知道不是坏了）。
    """
    ready, reason = local_recording.server_recording_ready()
    return {
        "code": 200,
        "message": "ok",
        "data": {"server_recording": ready, "reason": reason},
    }


@router.post("/recordings/start")
async def start_browser_recording(
    data: RecordingStartIn,
    user: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """**服务端录制**：在后端所在机器上起 Playwright codegen。

    容器部署下这条路需要镜像里有 Xvfb + x11vnc + noVNC（构建开关
    `WITH_RECORDER_VNC`）并且 `ENABLE_RECORDER_VNC=true`，用户隔着 noVNC 网页操作。
    不想在服务器上驮这套依赖的，用 `/recordings/local`（本机录制）。
    """
    parsed = urlparse(data.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"code": 400, "message": "请输入完整的 http/https 地址", "data": None}
    channel = (data.browser_channel or "").strip()
    if channel not in RECORD_CHANNELS:
        return {
            "code": 400,
            "message": f"不支持的录制浏览器 {channel!r}，只能是 chrome / msedge 或留空（自带内核）",
            "data": None,
        }
    try:
        # start_recording 里有 2 秒探活（确认 codegen 没有起来就退），
        # 放到线程里跑，别把单 worker 的事件循环堵住。
        recording = await asyncio.to_thread(
            start_recording,
            data.project_id,
            data.name.strip() or "录制 UI 用例",
            data.url.strip(),
            channel,
        )
    except RecorderStartError as exc:
        # 本机发行版缺失是勾了「本机 Chrome」之后最常见的失败，而 codegen 只会丢
        # 一堆英文 node 栈。把可操作的那句话排在前面，别让用户去读栈。
        hint = ""
        low = (exc.detail or "").lower()
        if channel and ("executable doesn't exist" in low or "channel" in low):
            label = "Chrome" if channel == "chrome" else "Edge"
            hint = (
                f"本机没找到 {label}（或它不在默认安装位置）。"
                f"取消勾选「用本机 {label} 录制」即可改用 Playwright 自带内核。原始报错："
            )
        elif "$display" in low or "x server" in low or "xvfb" in low:
            # 容器里默认不带虚拟屏幕（WITH_RECORDER_VNC=false）。codegen 是有头浏览器，
            # 没有 X server 就起不来，原始报错是一句英文 node 栈，用户看不出该改哪里。
            hint = (
                "服务器上没有可用的图形环境：codegen 是有头浏览器，需要镜像带虚拟屏幕"
                "（构建参数 WITH_RECORDER_VNC=true）并设置 ENABLE_RECORDER_VNC=true。"
                "更省事的做法是改用「我的电脑」录制，服务器一侧不需要任何浏览器依赖。原始报错："
            )
        return {
            "code": 500,
            "message": (
                hint
                + f"Playwright 录制进程启动后立即退出（退出码 {exc.exit_code}）："
                + f"{exc.detail or '子进程没有任何输出'}"
            ),
            "data": None,
        }
    except OSError as exc:
        return {
            "code": 500,
            "message": f"无法启动 Playwright 录制：{type(exc).__name__}: {exc}。请先安装 playwright 并执行 playwright install chromium",
            "data": None,
        }
    # 会话登记进库：进程句柄仍然只在内存里（实时状态靠它），库里这行是为了在后端
    # 重启后还能说清「录制进程丢了」而不是「会话不存在」。
    db.add(
        RecordingSession(
            id=recording.id,
            project_id=recording.project_id,
            user_id=user.id,
            name=recording.name,
            url=recording.url,
            origin="server",
            status="pending",
            expires_at=utcnow() + local_recording.SESSION_TTL,
        )
    )
    await db.flush()
    return {"code": 200, "message": "浏览器已打开，请开始操作", "data": recording_info(recording)}


class LocalRecordingStartIn(BaseModel):
    project_id: int
    name: str = "录制 UI 用例"
    url: str


def _client_base_url(request: Request) -> str:
    """客户端脚本该往哪个地址回传。

    优先用浏览器页面的 Origin：**用户的机器就是开着这个页面的那台机器**，页面能访问到
    的地址，客户端脚本一定也能访问到。反过来，后端自己看到的地址（`request.url`）在
    容器里是 `backend:3088` 这种内网名，或者只绑回环的 `127.0.0.1:3088`——写进脚本
    用户机器上根本连不上。

    容器部署下浏览器打的是前端 3066，`/api/v1` 由前端的 Next.js rewrites 转发到内网
    后端（见 `frontend/next.config.js`），所以 Origin 这条路对本机和服务器部署都成立。
    """
    origin = (request.headers.get("origin") or "").strip()
    if origin.startswith("http"):
        return origin.rstrip("/")
    referer = (request.headers.get("referer") or "").strip()
    if referer.startswith("http"):
        ref = urlparse(referer)
        if ref.scheme and ref.netloc:
            return f"{ref.scheme}://{ref.netloc}"
    # 兜底：反代给的转发头，最后才是后端自己看到的地址。
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


@router.post("/recordings/local")
async def start_local_recording(
    data: LocalRecordingStartIn,
    request: Request,
    user: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """开一个**本机录制**会话：浏览器在用户自己电脑上开，服务器只等脚本回传。

    与 `/recordings/start`（服务端录制）的分工：
      - 服务端录制：浏览器跑在后端容器里，要 Xvfb + noVNC 才看得见、点得动；
      - 本机录制：浏览器跑在用户机器上，服务器一个浏览器依赖都不需要。
    两条路的产物完全一样（一段 `--target=python-pytest` 脚本），因此 `stop` 之后
    建用例、建元素、解析步骤全部共用同一套实现。

    本端点只发"作业单"：会话行 + 一次性回传 token + 两个平台的客户端脚本原文。
    """
    parsed = urlparse(data.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"code": 400, "message": "请输入完整的 http/https 地址", "data": None}
    if await db.get(Project, data.project_id) is None:
        raise NotFoundError("项目不存在")

    await local_recording.sweep_expired_sessions(db)

    session_id = local_recording.new_session_id()
    token = local_recording.issue_token()
    session = RecordingSession(
        id=session_id,
        project_id=data.project_id,
        user_id=user.id,
        name=data.name.strip() or "录制 UI 用例",
        url=data.url.strip(),
        origin="local",
        status="pending",
        token_hash=local_recording.hash_token(token),
        expires_at=utcnow() + local_recording.SESSION_TTL,
    )
    db.add(session)
    await db.flush()

    pin = local_recording.playwright_pin()
    target = local_recording.upload_url(
        _client_base_url(request), settings.API_V1_PREFIX, session_id
    )
    info = local_recording.session_info(session)
    info.update(
        {
            "upload_url": target,
            "playwright_version": pin,
            "expires_at": session.expires_at.isoformat() if session.expires_at else None,
            # token 明文只在这里出现一次：库里只有 sha256。
            "powershell": local_recording.render_powershell(session.url, target, token, pin),
            "shell": local_recording.render_shell(session.url, target, token, pin),
        }
    )
    return {"code": 200, "message": "已创建本机录制会话", "data": info}


@router.post("/recordings/{recording_id}/upload")
async def upload_recorded_script(
    recording_id: str,
    request: Request,
    x_record_token: str = Header(..., alias="X-Record-Token"),
    client_version: str = "",
    error: str = "",
    db: AsyncSession = Depends(get_db),
):
    """客户端把录制好的 codegen 脚本回传到这里。

    **无登录态、只认一次性 token**——调用方是用户机器上的 PowerShell / curl，没有
    浏览器会话；把长期 JWT 写进一个会落在 `%TEMP%`、还可能被贴进聊天的脚本里更危险。
    同 `api/v1/ci.py` 的 Webhook 端点（`X-CI-Token`）一个口径，但权限收得更紧：
    一次性、2 小时、绑定单个会话、只能写这一个字段、用完即烧。

    回传内容不在这里执行、也不在这里解析：解析发生在 `stop`（`ast` 静态分析）。
    """
    session = await local_recording.get_session(db, recording_id)
    if session is None:
        raise NotFoundError("录制会话不存在")
    if session.origin != "local":
        raise BadRequestError("该会话是服务端录制，不接受脚本回传")
    if not local_recording.token_matches(x_record_token, session.token_hash):
        # 定长比较（见 local_recording.token_matches）：token 是可以反复试的输入。
        raise UnauthorizedError("无效或已失效的录制回传 Token")
    if session.expires_at and session.expires_at < utcnow():
        session.status = "expired"
        raise UnauthorizedError("录制会话已过期，请在页面上重新开始录制")
    if session.status != "pending":
        raise ConflictError("该会话已经收到过脚本，请在页面上点「生成用例」")

    session.client_version = (client_version or "").strip()[:32] or None

    body = await request.body()
    if len(body) > local_recording.MAX_SCRIPT_BYTES:
        raise BadRequestError(
            f"脚本太大（{len(body)} 字节）：正常录制产物只有几 KB，"
            f"上限 {local_recording.MAX_SCRIPT_BYTES} 字节"
        )
    script = body.decode("utf-8", errors="replace").strip()
    if not script:
        # 客户端脚本失败时也会回传（带 error），此时不烧 token：用户修好环境后
        # 可以拿同一条命令重试，不用回页面重开会话。
        session.error = (error or "").strip()[:2000] or "回传内容为空"
        await db.flush()
        raise BadRequestError(f"没有收到脚本内容：{session.error}")

    session.script = script
    session.status = "uploaded"
    session.error = (error or "").strip()[:2000] or None
    # 单次使用由 status 守着（上面的 `status != "pending"` 分支），不清掉 token_hash：
    # 清了以后重传就撞在"token 无效"上，而真实场景里最常见的重传是"服务器收到了、
    # 客户端没看到 200 的网络抖动"，用户看到的应该是「已经收到过脚本」而不是「Token 无效」。
    # 留着 hash 也没放宽权限：status 已经不是 pending，这个 token 再也写不进任何东西。
    await db.flush()
    return {
        "code": 200,
        "message": "已收到录制脚本，请回到平台页面点「生成用例」",
        "data": local_recording.session_info(session),
    }


@router.get("/recordings/{recording_id}")
async def get_browser_recording(
    recording_id: str,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """录制状态轮询。两种来源共用：先看服务端进程，再看库里的会话行。

    顺序不能反：服务端录制的**实时**状态（进程是不是已经自己退了）只有内存里那份
    知道，库里的行只记「开始过」。
    """
    recording = get_recording(recording_id)
    if recording:
        return {"code": 200, "message": "success", "data": recording_info(recording)}
    session = await local_recording.get_session(db, recording_id)
    if session is None:
        raise NotFoundError("录制会话不存在或已过期")
    info = local_recording.session_info(session)
    if session.origin == "server" and session.status == "pending":
        # 库里说还在录，内存里却查不到进程 —— 后端在录制期间重启过（dev 的 --reload
        # 或生产滚更）。以前这里只会回一句「会话不存在或服务已重启」，用户看着
        # 「正在录制」转圈到超时；现在说清楚，并让前端能直接引导重开。
        info["status"] = "stopped"
        info["error"] = "后端在录制期间重启过，服务端录制进程已丢失，请重新开始录制"
    return {"code": 200, "message": "success", "data": info}


async def _materialize_recorded_steps(
    db: AsyncSession, project_id: int, page_name: str, script: str
) -> tuple[str, list[str]]:
    """把录制脚本翻成 ui_steps JSON，并把用到的定位器落成 Element 行。

    返回 `(ui_steps_json, warnings)`。这一步是「录制完在步骤里看得见」的关键：
    在此之前 ui_steps 恒为 `"[]"`，用户只能看到一整块 pytest 源码。

    元素在**项目内**按 (locator_type, locator_value) 去重复用：同一个按钮录两次
    不该攒出两个元素，而且复用后用户改一次定位器，两条用例一起生效（这正是
    Element 表存在的意义）。复用到的元素属于哪个页面，步骤的 page_id 就跟着它走。
    """
    parsed = parse_codegen_script(script)
    if not parsed.steps:
        return "[]", parsed.warnings

    needed = parsed.locators()
    element_ids: dict[tuple[str, str], int] = {}
    page_ids: dict[tuple[str, str], int] = {}
    if needed:
        existing = await db.execute(
            select(Element, ElementPage.id)
            .join(ElementPage, Element.page_id == ElementPage.id)
            .where(ElementPage.project_id == project_id)
        )
        for element, owner_page_id in existing.all():
            key = (element.locator_type, element.locator_value)
            element_ids.setdefault(key, element.id)
            page_ids.setdefault(key, owner_page_id)

        fresh = [loc for loc in needed if loc.key not in element_ids]
        if fresh:
            # 新元素统一挂在一个以录制名命名的页面下；同名页面已存在就接着用，
            # 免得每次录制都多出一个同名节点。
            page = (
                await db.execute(
                    select(ElementPage)
                    .where(ElementPage.project_id == project_id, ElementPage.name == page_name)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if page is None:
                page = ElementPage(project_id=project_id, name=page_name)
                db.add(page)
                await db.flush()
            for loc in fresh:
                element = Element(
                    page_id=page.id,
                    name=loc.name,
                    locator_type=loc.locator_type,
                    locator_value=loc.locator_value,
                    description="浏览器录制自动生成",
                )
                db.add(element)
                await db.flush()
                element_ids[loc.key] = element.id
                page_ids[loc.key] = page.id

    steps = []
    for step in parsed.steps:
        item: dict[str, object] = {"title": step.title, "action": step.action, "value": step.value}
        if step.locator is not None:
            item["element_id"] = element_ids[step.locator.key]
            # page_id 一并写死：编辑器的页面下拉靠它回显，否则打开步骤时下拉是空的
            item["page_id"] = page_ids[step.locator.key]
        else:
            item["element_id"] = None
        steps.append(item)
    return json.dumps(steps, ensure_ascii=False), parsed.warnings


async def _materialize_recording(
    db: AsyncSession,
    *,
    project_id: int,
    name: str,
    url: str,
    script: str,
) -> dict:
    """把一段 codegen 脚本变成「脚本模板 + 可执行 UI 用例 + 元素」。

    本机录制与服务端录制共用这一份实现：两者的产物就是同一段
    `--target=python-pytest` 文本，差别只在浏览器开在谁的机器上。
    """
    template = TestScript(
        project_id=project_id,
        name=f"{name}（录制脚本）",
        language="python",
        content=script,
        dependencies=json.dumps(["pytest", "pytest-playwright", "playwright"], ensure_ascii=False),
    )
    ui_steps, warnings = await _materialize_recorded_steps(
        db, project_id, f"{name}（录制）", script
    )
    step_count = len(json.loads(ui_steps))
    case = TestCase(
        project_id=project_id,
        name=name,
        case_type="ui",
        url=url,
        ui_steps=ui_steps,
        # 原始脚本照旧留档：步骤是解析结果，出入时用户要能对着原文核。
        # 执行时以步骤为准（见 runner/ui_runner.py 的优先级注释）。
        script_source=script,
    )
    db.add_all([template, case])
    await db.flush()
    await db.refresh(case)
    message = (
        f"已生成 {step_count} 个步骤"
        if step_count
        else "录制脚本已保存，但没有解析出可编辑步骤（执行时将直接运行脚本）"
    )
    return {
        "code": 200,
        "message": message,
        "data": {
            "case_id": case.id,
            "script_id": template.id,
            "script": script,
            "step_count": step_count,
            "warnings": warnings,
        },
    }


class RecorderImportIn(BaseModel):
    project_id: int
    name: str = ""
    recorder_json: str


@router.post("/recordings/import")
async def import_recorder_json(
    data: RecorderImportIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """导入浏览器自带录制器（DevTools → 录制器/Recorder）导出的 JSON，直接生成 UI 用例。

    这是三条录制路里唯一**本机零安装**且浏览器开在用户自己电脑上的：
      - 服务端录制：浏览器在后端机器上，远程部署时要 Xvfb + noVNC 才看得见；
      - 本机录制：浏览器在用户机器上，但要本机装 Python + playwright + 内核；
      - 本端点：Chrome/Edge 自带录制器录完导出 JSON，用户机器上什么都不用装。

    产物仍是同一段 pytest 文本，所以建脚本模板、建用例、建元素、解析步骤全部复用
    `_materialize_recording`——多一种录制来源，不多一条解析链路。
    """
    if await db.get(Project, data.project_id) is None:
        raise NotFoundError("项目不存在")

    raw = data.recorder_json or ""
    size = len(raw.encode("utf-8"))
    if size > local_recording.MAX_SCRIPT_BYTES:
        # 与脚本回传同一个上限：导出的录制正常是几十 KB，来多少收多少会把库和解析都拖垮
        return {
            "code": 400,
            "message": (
                f"录制文件太大（{size} 字节）：正常导出只有几十 KB，"
                f"上限 {local_recording.MAX_SCRIPT_BYTES} 字节"
            ),
            "data": None,
        }

    try:
        converted = convert_recorder_json(raw)
    except RecorderImportError as exc:
        # 用户能自己修的输入问题（选错导出格式、录制为空），照实说清怎么改
        return {"code": 400, "message": str(exc), "data": None}

    name = ((data.name or "").strip() or converted.title)[:128]
    result = await _materialize_recording(
        db,
        project_id=data.project_id,
        name=name,
        url=converted.url,
        script=converted.script,
    )
    # 两段 warning 都要给：转换阶段的是「哪几步没导进来」，解析阶段的是「哪几行没成步骤」
    result["data"]["warnings"] = [*converted.warnings, *result["data"].get("warnings", [])]
    result["message"] = f"已导入 {converted.action_count} 个录制操作，{result['message']}"
    return result


@router.post("/recordings/{recording_id}/stop")
async def stop_browser_recording(
    recording_id: str,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """结束录制并生成用例。

    两种来源在这里合流：
      - 本机录制：脚本早就由客户端 POST 回来了，这里只是"确认生成"，不碰任何进程；
      - 服务端录制：先按进程树杀掉 codegen，再从产物文件里读脚本。
    """
    session = await local_recording.get_session(db, recording_id)
    if session is not None and session.origin == "local":
        script = (session.script or "").strip()
        if not script:
            return {
                "code": 400,
                "message": (
                    f"还没有收到录制脚本：{session.error}"
                    if session.error
                    else "还没有收到录制脚本：请先在本机跑完录制命令（浏览器关闭后会自动回传）"
                ),
                "data": local_recording.session_info(session),
            }
        result = await _materialize_recording(
            db,
            project_id=session.project_id,
            name=session.name,
            url=session.url,
            script=script,
        )
        session.status = "materialized"
        await db.flush()
        return result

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
    result = await _materialize_recording(
        db,
        project_id=recording.project_id,
        name=recording.name,
        url=recording.url,
        script=script,
    )
    if session is not None:
        session.status = "materialized"
        session.script = script
        await db.flush()
    return result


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
    await _validate_module_project(db, data.parent_id, data.project_id)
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
    payload = data.model_dump(exclude_unset=True)
    if "parent_id" in payload:
        if payload["parent_id"] == module_id:
            raise BadRequestError("接口模块不能把自己设为父模块")
        await _validate_module_project(db, payload["parent_id"], m.project_id)
    for k, v in payload.items():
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
    _: User = Depends(get_current_user_dep),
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
    _: User = Depends(get_current_user_dep),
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
async def list_builtins(_: User = Depends(get_current_user_dep)):
    """内置函数清单（分组 + 调用写法 + 说明 + 现场求值的示例输出）。

    直接吐 ``runner/builtins.catalog()``，界面上那份清单因此不可能与真实现漂开：
    加一个函数只改注册表，清单自动多一条；删了函数清单自动少一条。
    前端自己维护一份常量的做法本仓栽过（登录页那六面刻着平台没有的用法），不重演。
    """
    return {"code": 200, "message": "ok", "data": builtins_catalog()}


@router.post("/apis/debug")
async def debug_api(
    payload: ApiDebugReq,
    _: User = Depends(get_current_user_dep),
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
        elif pre_lang in ("js", "javascript"):
            pre_res = await asyncio.to_thread(run_pre_js, pre_src, dict(variables))
        else:
            pre_res = {
                "ok": False,
                "skipped": True,
                "error": f"未知语言「{payload.pre_language}」，执行引擎会直接跳过这段脚本（不报错也不执行）",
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
    await _validate_case_links(
        db,
        project_id=data.project_id,
        api_id=data.api_id,
        api_steps=data.api_steps,
        pre_ref_case_id=data.pre_ref_case_id,
        db_conn_id=data.db_conn_id,
        post_db_conn_id=data.post_db_conn_id,
        param_dataset_id=data.param_dataset_id,
    )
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
    payload = data.model_dump(exclude_unset=True)
    await _validate_case_links(
        db,
        project_id=case.project_id,
        api_id=payload.get("api_id", case.api_id),
        api_steps=payload.get("api_steps", case.api_steps),
        pre_ref_case_id=payload.get("pre_ref_case_id", case.pre_ref_case_id),
        db_conn_id=payload.get("db_conn_id", case.db_conn_id),
        post_db_conn_id=payload.get("post_db_conn_id", case.post_db_conn_id),
        param_dataset_id=payload.get("param_dataset_id", case.param_dataset_id),
        current_case_id=case.id,
    )
    for k, v in payload.items():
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


@router.post("/cases/{case_id}/reparse-steps")
async def reparse_recorded_steps(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """按用例已存的录制脚本重新生成 UI 步骤（覆盖现有步骤）。

    两种情况下缺了这个入口就只能重录一遍：
    1. 解析器（`codegen_parser`）上线前录的用例 —— `script_source` 有内容，但 `ui_steps`
       当年是写死的 `"[]"`，「UI 步骤」页签一条都看不到。
    2. 用户在「录制脚本」页签手改了脚本 —— 步骤不会自己跟着变。

    解析不出任何步骤时**不清空**原有步骤：用户手写的步骤比一个空数组值钱得多，
    宁可回 400 让他看见 warnings。
    """
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    script = (case.script_source or "").strip()
    if not script:
        return {"code": 400, "message": "该用例没有录制脚本，无法生成步骤", "data": None}
    ui_steps, warnings = await _materialize_recorded_steps(
        db, case.project_id, f"{case.name}（录制）", script
    )
    step_count = len(json.loads(ui_steps))
    if step_count == 0:
        return {
            "code": 400,
            "message": "脚本里没有解析出可执行步骤，已保留原有步骤",
            "data": {"step_count": 0, "warnings": warnings, "ui_steps": case.ui_steps or "[]"},
        }
    case.ui_steps = ui_steps
    await db.flush()
    return {
        "code": 200,
        "message": f"已按脚本生成 {step_count} 个步骤",
        "data": {"step_count": step_count, "warnings": warnings, "ui_steps": ui_steps},
    }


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


# ==================== 脚本模板调试 ====================
class ScriptDebugReq(BaseModel):
    """脚本调试请求。

    ``content`` 是**编辑器里的当前内容**，不是库里已存的那份：不然"先保存再调试"
    就成了必经一步，改一版存一版，脚本库里全是调试残留。
    """
    language: str = "python"
    content: str = ""
    project_id: int | None = None


@router.post("/scripts/debug")
async def debug_script(
    payload: ScriptDebugReq,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """跑一遍前置脚本看结果：不落库、不写变量表、不产生执行记录。

    沙箱用的是**执行期同一个函数**（``runner/precondition.run_pre_python`` /
    ``run_pre_js``，与 ``api_runner._exec_pre_script`` 完全一致）——另起一套解释器的话，
    "调试通了"就证明不了"执行也能通"，本仓在替换口径、拒发闸门上都栽过这条。
    受限内置白名单、隔离方式、30 秒超时因此都是执行期的原样（Python 走受限子进程，
    JS 走 QuickJS 上下文——后者在本进程内，但那个上下文里没有 IO、没有 require）。

    变量表取自 ``services/variables.load_project_variables``（同样是执行侧那份），
    所以脚本里 ``variables['token']`` 在调试里能不能取到，与正式跑一致。

    返回 ``{ok, skipped, error, output, elapsed_ms, available, set_vars}``：

    - ``output``：脚本 ``print`` 的内容（沙箱已把它与 JSON 通道隔开）。
    - ``available``：喂进沙箱的变量**名**列表。**只回名字不回值**——项目变量里有令牌、
      密码这类东西，调试端点顺手回显一份就成了读密钥的 oracle（本仓 §5.15 栽过）。
      脚本自己 print 出来的算作者自己的输出，不在此列。
    - ``set_vars``：脚本赋过的变量，``kind`` 为 new（新增）/ changed（改了原值）/
      same（赋了个与原值相同的值）。same 单独标出来是因为纯做差看不出它，
      而"我明明 set_var 了却什么都没显示"只会让人怀疑沙箱。
    """
    script = payload.content or ""
    lang = (payload.language or "python").lower()
    base: dict[str, Any] = {}
    if payload.project_id is not None:
        base, _sets, _notes = await load_project_variables(db, payload.project_id)
    available = sorted(base.keys())

    if not script.strip():
        return {
            "ok": False,
            "skipped": False,
            "error": "脚本内容为空，没有可调试的内容",
            "output": "",
            "elapsed_ms": 0,
            "available": available,
            "set_vars": [],
        }

    started = time.time()
    # 沙箱是阻塞的（subprocess.run + 30s 超时）。直接在 async 端点里调会把整个事件循环
    # 摁住，一个 while True 的脚本能让所有人的页面一起转圈——挪到线程里跑。
    # 传副本：下面要拿 base 做差，沙箱失败分支会把收到的那个 dict 原样回传。
    if lang == "python":
        res = await asyncio.to_thread(run_pre_python, script, dict(base))
    elif lang in ("js", "javascript"):
        res = await asyncio.to_thread(run_pre_js, script, dict(base))
    else:
        # 执行期这里是 `return  # 未知语言，跳过`——**静默**跳过。
        # 调试至少得把这件事说出来，否则脚本一行没跑而界面显示"成功"。
        return {
            "ok": False,
            "skipped": True,
            "error": f"未知语言「{payload.language}」，执行引擎会直接跳过这段脚本（不报错也不执行）",
            "output": "",
            "elapsed_ms": 0,
            "available": available,
            "set_vars": [],
        }
    elapsed_ms = int((time.time() - started) * 1000)

    after = res.get("variables")
    after = after if isinstance(after, dict) else {}
    set_keys = res.get("set_keys")
    set_keys = [str(k) for k in set_keys] if isinstance(set_keys, list) else []

    set_vars: list[dict] = []
    for name, value in after.items():
        if name not in base:
            set_vars.append({"name": str(name), "value": value, "kind": "new"})
        elif base[name] != value:
            set_vars.append({"name": str(name), "value": value, "kind": "changed"})
    seen = {row["name"] for row in set_vars}
    for name in set_keys:
        if name not in seen:
            set_vars.append({"name": name, "value": after.get(name), "kind": "same"})

    return {
        "ok": bool(res.get("ok")),
        "skipped": bool(res.get("skipped")),
        "error": res.get("error"),
        "output": res.get("output") or "",
        "elapsed_ms": elapsed_ms,
        "available": available,
        "set_vars": set_vars,
    }


# ==================== 接口夹具 ApiFixture（§5.39） ====================
# conftest 式共享前后置：装载后对范围内所有用例隐式生效，按作用域只跑一次并自动倒序收尾。
# 执行侧见 services/exec_engine.py::load_fixtures + runner/fixtures.py。
FIXTURE_SCOPES = ("session", "case")
FIXTURE_SETUP_KINDS = ("api", "script")
FIXTURE_TEARDOWN_KINDS = ("none", "api", "script", "sql")
FIXTURE_APPLY_TO = ("project", "suite")


async def _validate_fixture(db: AsyncSession, *, project_id: int, merged: dict) -> None:
    """校验夹具的枚举取值、体是否配全、以及引用是否同项目。

    刻意在写入时全部拦住：夹具是**隐式生效**的，配错了不会像用例那样"点开就看见"，
    而是在下一次执行时让整个套件红掉。边界上拦住比留到线程池里报便宜得多。
    """
    if merged.get("scope") not in FIXTURE_SCOPES:
        raise BadRequestError(f"夹具作用域只能是 {'/'.join(FIXTURE_SCOPES)}")
    if merged.get("setup_kind") not in FIXTURE_SETUP_KINDS:
        raise BadRequestError(f"夹具 setup 类型只能是 {'/'.join(FIXTURE_SETUP_KINDS)}")
    if merged.get("teardown_kind") not in FIXTURE_TEARDOWN_KINDS:
        raise BadRequestError(f"夹具 teardown 类型只能是 {'/'.join(FIXTURE_TEARDOWN_KINDS)}")
    if merged.get("apply_to") not in FIXTURE_APPLY_TO:
        raise BadRequestError(f"夹具生效范围只能是 {'/'.join(FIXTURE_APPLY_TO)}")

    # 体必须配全，否则装载了却什么都不干（比不装载更难查）
    if merged.get("setup_kind") == "api" and not merged.get("setup_api_id"):
        raise BadRequestError("setup 选「接口」时必须指定接口")
    if merged.get("setup_kind") == "script" and not (merged.get("setup_script") or "").strip():
        raise BadRequestError("setup 选「脚本」时脚本内容不能为空")
    td_kind = merged.get("teardown_kind")
    if td_kind == "api" and not merged.get("teardown_api_id"):
        raise BadRequestError("teardown 选「接口」时必须指定接口")
    if td_kind in ("script", "sql") and not (merged.get("teardown_script") or "").strip():
        raise BadRequestError(
            "teardown 选「脚本」时脚本内容不能为空" if td_kind == "script" else "teardown 选「清理 SQL」时 SQL 不能为空"
        )
    if td_kind == "sql" and not merged.get("teardown_db_conn_id"):
        raise BadRequestError("teardown 选「清理 SQL」时必须指定目标库连接")

    api_ids = {
        value
        for value in (merged.get("setup_api_id"), merged.get("teardown_api_id"))
        if value is not None
    }
    if api_ids:
        rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
        apis = list(rows.scalars().all())
        missing = sorted(api_ids - {a.id for a in apis})
        if missing:
            raise NotFoundError(f"夹具引用的接口不存在：{missing}")
        if any(a.project_id != project_id for a in apis):
            raise BadRequestError("夹具引用的接口必须属于当前项目")

    conn_id = merged.get("teardown_db_conn_id")
    if conn_id is not None:
        conn = await db.get(DBConnection, conn_id)
        if conn is None:
            raise NotFoundError("夹具引用的数据库连接不存在")
        if conn.project_id not in (None, project_id):
            raise BadRequestError("夹具引用的数据库连接必须属于当前项目或为全局连接")

    suite_ids = merged.get("suite_ids") or []
    if merged.get("apply_to") == "suite":
        if not suite_ids:
            raise BadRequestError("生效范围选「指定套件」时必须至少勾选一个套件")
        rows = await db.execute(select(Suite).where(Suite.id.in_(suite_ids)))
        suites = list(rows.scalars().all())
        missing = sorted(set(suite_ids) - {s.id for s in suites})
        if missing:
            raise NotFoundError(f"夹具指定的套件不存在：{missing}")
        if any(s.project_id != project_id for s in suites):
            raise BadRequestError("夹具指定的套件必须属于当前项目")


def _fixture_payload(payload: dict) -> dict:
    """把 schema 的 `suite_ids: list[int]` 落成库里的 JSON 文本。"""
    out = dict(payload)
    if "suite_ids" in out:
        ids = out["suite_ids"]
        out["suite_ids"] = json.dumps(sorted({int(i) for i in ids})) if ids else None
    return out


@router.get("/api-fixtures", response_model=list[ApiFixtureOut])
async def list_api_fixtures(
    project_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """接口夹具列表。setup 顺序即 order_no 正序，列表按同一口径排，避免界面顺序与执行顺序不一致。"""
    stmt = select(ApiFixture)
    if project_id is not None:
        stmt = stmt.where(ApiFixture.project_id == project_id)
    stmt = stmt.order_by(ApiFixture.order_no.asc(), ApiFixture.id.asc())
    result = await db.execute(stmt)
    return result.scalars().all()


@router.post("/api-fixtures", response_model=ApiFixtureOut)
async def create_api_fixture(
    data: ApiFixtureCreate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    payload = data.model_dump()
    await _validate_fixture(db, project_id=data.project_id, merged=payload)
    obj = ApiFixture(**_fixture_payload(payload))
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.put("/api-fixtures/{fixture_id}", response_model=ApiFixtureOut)
async def update_api_fixture(
    fixture_id: int,
    data: ApiFixtureUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    obj = await db.get(ApiFixture, fixture_id)
    if not obj:
        raise NotFoundError("接口夹具不存在")
    payload = data.model_dump(exclude_unset=True)
    # 校验要对「改完之后的整体形态」做：只改 teardown_kind=sql 而不带库连接时，
    # 光看 payload 是看不出缺不缺的，得把库里现有值合进来一起判。
    merged = {
        "scope": obj.scope,
        "setup_kind": obj.setup_kind,
        "setup_api_id": obj.setup_api_id,
        "setup_script": obj.setup_script,
        "teardown_kind": obj.teardown_kind,
        "teardown_api_id": obj.teardown_api_id,
        "teardown_script": obj.teardown_script,
        "teardown_db_conn_id": obj.teardown_db_conn_id,
        "apply_to": obj.apply_to,
        "suite_ids": ApiFixtureOut.model_validate(obj).suite_ids,
        **payload,
    }
    await _validate_fixture(db, project_id=obj.project_id, merged=merged)
    for k, v in _fixture_payload(payload).items():
        setattr(obj, k, v)
    await db.flush()
    await db.refresh(obj)
    return obj


@router.delete("/api-fixtures/{fixture_id}")
async def delete_api_fixture(
    fixture_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    obj = await db.get(ApiFixture, fixture_id)
    if not obj:
        raise NotFoundError("接口夹具不存在")
    await db.delete(obj)
    return {"code": 200, "message": "已删除", "data": {"id": fixture_id}}
