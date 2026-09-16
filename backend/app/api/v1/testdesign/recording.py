"""浏览器/本地录制：起停、脚本上传、步骤物化、录制 JSON 导入。"""
import asyncio
import json
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError, UnauthorizedError
from app.database import get_db
from app.models.mixins import utcnow
from app.models.system import User
from app.models.project import Project
from app.models.testdesign import Element, ElementPage, RecordingSession, TestCase, TestScript
from app.services.codegen_parser import parse_codegen_script
from app.services.browser_recorder import RecorderStartError, get_recording, recording_info, start_recording, stop_recording
from app.services import local_recording
from app.services.recorder_import import RecorderImportError, convert_recorder_json
router = APIRouter()

RECORD_CHANNELS = {"", "chrome", "msedge"}
class RecordingStartIn(BaseModel):
    project_id: int
    name: str
    url: str
    # 前端那个「用本机 Chrome 录制」勾选框。给默认值是硬要求：
    # 旧前端（浏览器里缓存的旧 JS）不会带这个字段，不给默认会直接 422。
    browser_channel: str = ""


@router.get("/recordings/capabilities")
async def recorder_capabilities(user: User = Depends(require_permission("case:manage"))) -> dict:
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
    user: User = Depends(require_permission("case:manage")),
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
    user: User = Depends(require_permission("case:manage")),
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
    _: User = Depends(require_permission("case:manage")),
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
        # 录制产物：存档可查，但不该混进前置条件的可引用脚本库
        source="recording",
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
    _: User = Depends(require_permission("case:manage")),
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
    _: User = Depends(require_permission("case:manage")),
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

