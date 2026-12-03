"""浏览器录制：起停、实时画面与输入转发、步骤物化。

录制只有**一条路**：bridge 子进程在后端所在机器上开一个 headless chromium
（见 `services/browser_recorder.py`），画面经 CDP 出帧、前端轮询取帧回显、输入反向转发。
并存的「本机 helper 回传脚本」与「浏览器自带录制器导入 JSON」两条路已删除：三者产物
完全相同，差别只在各自的环境要求，用户要记的是「哪种环境该走哪条」——收益是零，成本是
三套端点、三套前端分支与三套排障口径。
"""
import asyncio
import json
from datetime import timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.mixins import utcnow
from app.models.system import User
from app.models.project import Project
from app.models.testdesign import Element, ElementPage, RecordingSession, TestCase, TestScript
from app.services.codegen_parser import parse_codegen_script
from app.services import browser_recorder
from app.services.browser_recorder import RecorderStartError

router = APIRouter()

# ── 输入事件的边界 ──────────────────────────────────────────────────────
# 事件形状与 bridge 的 stdin 协议逐字一致（`app/runner/recorder_bridge.py` 的 `dispatch`）：
#   {"type":"mouse","action":"move|down|up|wheel","x","y","button","clickCount","mods","dx","dy"}
#   {"type":"key","action":"down|up|char","key","code","vk","mods","text"}
#   {"type":"text","text"}
# 这里是唯一一次校验：越界一律 400。转发字段由本层按白名单重新拼装（非透传），故「客户端指定任意 CDP 方法」结构上不可能
_MAX_EVENTS = 64
_MAX_BATCH_BYTES = 16 * 1024
_MAX_COORD = 4096.0
_MAX_KEY_CHARS = 64
_MAX_TEXT_CHARS = 4096
_MOUSE_ACTIONS = {"move", "down", "up", "wheel"}
_KEY_ACTIONS = {"down", "up", "char"}
_BUTTONS = {"left", "middle", "right"}
_MODS = {"alt", "ctrl", "meta", "shift"}
# 帧响应一律不缓存：少了它浏览器会把 204/200 缓存起来，画面停在某一帧不动。
_NO_STORE = {"Cache-Control": "no-store"}


class RecordingStartIn(BaseModel):
    project_id: int
    name: str
    url: str
    # headless=False：在后端所在机器上弹一个可见浏览器窗口，用户直接操作那个窗口
    # （本地桌面部署 = 用户自己的屏幕）。缺省 None → 取全局 settings.RECORDER_HEADLESS。
    headless: bool | None = None


@router.post("/recordings/start")
async def start_browser_recording(
    data: RecordingStartIn,
    user: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """起一场录制：在后端所在机器上开一个 headless chromium（见 services/browser_recorder.py）。

    启动失败必须把 bridge 的**日志尾巴**带回给前端：两种失败（没装内核、缺动态库）在
    用户眼里长得一样，只回一句「启动失败」时唯一能自救的线索就丢了。绝不允许出现
    「接口说已打开、而进程两秒前就退了」——前端会一直转「正在录制」到超时。
    """
    parsed = urlparse(data.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return {"code": 400, "message": "请输入完整的 http/https 地址", "data": None}
    if await db.get(Project, data.project_id) is None:
        raise NotFoundError("项目不存在")

    try:
        # `start` 要等 bridge 报 ready（浏览器真的开好了）才算成功，最长几秒，
        # 放到线程里跑，别把单 worker 的事件循环堵住。
        recording = await asyncio.to_thread(
            browser_recorder.start,
            data.project_id,
            data.name.strip() or "录制 UI 用例",
            data.url.strip(),
            headless=data.headless,
        )
    except browser_recorder.RecorderLimitError as exc:
        return {"code": 400, "message": str(exc), "data": None}
    except RecorderStartError as exc:
        return {
            "code": 500,
            "message": (
                f"Playwright 录制进程启动失败（退出码 {exc.exit_code}）："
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

    # 会话登记进库（进程句柄仍只在内存）：为了后端重启后能说清「录制进程丢了」而非「会话不存在」
    db.add(
        RecordingSession(
            id=recording.id,
            project_id=recording.project_id,
            user_id=user.id,
            name=recording.name,
            url=recording.url,
            origin="server",
            status="pending",
            # 内存态过了保留期就被 sweep 掉了，库里这行也就只用来解释「进程丢了」。
            expires_at=utcnow() + timedelta(seconds=max(60, int(settings.RECORDER_SESSION_TTL))),
        )
    )
    await db.flush()
    return {
        "code": 200,
        "message": (
            "已在本机打开录制浏览器窗口，请在该窗口中操作"
            if not recording.headless
            else "浏览器已打开，请开始操作"
        ),
        "data": {
            "id": recording.id,
            "status": recording.status,
            "viewport": dict(recording.viewport),
            "started_at": recording.started_at,
            # headless=False 时前端不渲染可交互画布，改为提示用户去操作那个真实窗口。
            "headless": recording.headless,
        },
    }


@router.get("/recordings/{recording_id}/frame")
async def get_recording_frame(
    recording_id: str,
    since: int = 0,
    _: User = Depends(require_permission("case:manage")),
):
    """取一帧画面。没有更新的帧回 **204**（零字节），前端那一拍直接省掉一次传输。

    `since` 是前端手上那帧的 `X-Frame-Seq`；`latest_frame` 只回更新的帧，所以同一帧
    不会被重复拉走。这个端点同时是「有客户端在看」的唯一信号：bridge 在没人取帧时
    会停掉 CDP 出帧（省编码与带宽），下一次取帧把它唤醒。
    """
    frame = await asyncio.to_thread(browser_recorder.latest_frame, recording_id, since)
    if frame is None:
        # 两种「没帧」必须分开：会话不在（404，前端该收工）vs 帧还没变（204，继续轮询）。
        if browser_recorder.get(recording_id) is None:
            raise NotFoundError("录制会话不存在或已结束")
        return Response(status_code=204, headers=_NO_STORE)
    seq, data = frame
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={**_NO_STORE, "X-Frame-Seq": str(seq)},
    )




def _reject(reason: str) -> None:
    raise BadRequestError(f"输入事件不合法：{reason}")


def _bounded(event: dict, key: str, low: float, high: float) -> float:
    """取一个范围内的小数。`NaN`/`inf` 会被范围比较自然挡掉，不用单独判。"""
    value = event.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        _reject(f"{key} 必须是 {low}~{high} 之间的数字")
    return float(value)


def _mods(event: dict) -> list[str]:
    raw = event.get("mods") or []
    if not isinstance(raw, list):
        _reject("mods 必须是数组")
    mods: list[str] = []
    for name in raw:
        text = str(name).lower()
        if text not in _MODS:
            _reject(f"mods 只支持 {sorted(_MODS)}，收到「{name}」")
        if text not in mods:
            mods.append(text)
    return mods


def _text_field(event: dict, key: str, limit: int) -> str:
    value = event.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        _reject(f"{key} 必须是字符串")
    if len(value) > limit:
        _reject(f"{key} 过长（{len(value)} 字符，上限 {limit}）")
    return value


def _mouse_event(event: dict) -> dict:
    action = str(event.get("action") or "move")
    if action not in _MOUSE_ACTIONS:
        _reject(f"mouse 的 action 只支持 {sorted(_MOUSE_ACTIONS)}，收到「{action}」")
    button = str(event.get("button") or "left").lower()
    if button not in _BUTTONS:
        _reject(f"button 只支持 {sorted(_BUTTONS)}，收到「{button}」")
    out = {
        "type": "mouse",
        "action": action,
        "x": _bounded(event, "x", 0.0, _MAX_COORD),
        "y": _bounded(event, "y", 0.0, _MAX_COORD),
        "button": button,
        "mods": _mods(event),
    }
    if action in {"down", "up"}:
        clicks = event.get("clickCount", 1)
        if isinstance(clicks, bool) or not isinstance(clicks, int) or not 1 <= clicks <= 3:
            _reject("clickCount 只支持 1~3")
        out["clickCount"] = clicks
    if action == "wheel":
        out["dx"] = _bounded(event, "dx", -_MAX_COORD, _MAX_COORD)
        out["dy"] = _bounded(event, "dy", -_MAX_COORD, _MAX_COORD)
    return out


def _key_event(event: dict) -> dict:
    action = str(event.get("action") or "down")
    if action not in _KEY_ACTIONS:
        _reject(f"key 的 action 只支持 {sorted(_KEY_ACTIONS)}，收到「{action}」")
    out = {"type": "key", "action": action, "mods": _mods(event)}
    for key in ("key", "code"):
        text = _text_field(event, key, _MAX_KEY_CHARS)
        if text:
            out[key] = text
    vk = event.get("vk")
    if vk is not None:
        if isinstance(vk, bool) or not isinstance(vk, int) or not 0 <= vk <= 0xFFFF:
            _reject("vk 必须是 0~65535 的整数")
        out["vk"] = vk
    text = _text_field(event, "text", _MAX_TEXT_CHARS)
    if text and action != "up":
        out["text"] = text
    return out


def _text_event(event: dict) -> dict:
    text = _text_field(event, "text", _MAX_TEXT_CHARS)
    if not text:
        _reject("text 事件必须带非空 text")
    return {"type": "text", "text": text}


def _validated_events(raw: list[dict]) -> list[dict]:
    """一批原始事件 → 一批可直接下发给 bridge 的事件（越界抛 400）。"""
    if len(raw) > _MAX_EVENTS:
        _reject(f"单批最多 {_MAX_EVENTS} 条，收到 {len(raw)} 条")
    # 按**原样**体积算，比转发出去的那一行只大不小：夹带未知字段占的体积也算在里面。
    size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    if size > _MAX_BATCH_BYTES:
        _reject(f"单批最大 {_MAX_BATCH_BYTES} 字节，收到 {size} 字节")

    events: list[dict] = []
    for index, event in enumerate(raw):
        kind = str(event.get("type") or "")
        if kind == "mouse":
            events.append(_mouse_event(event))
        elif kind == "key":
            events.append(_key_event(event))
        elif kind == "text":
            events.append(_text_event(event))
        else:
            _reject(f"第 {index + 1} 条的类型「{kind}」不在白名单（mouse/key/text）")
    return events


class RecordingInputIn(BaseModel):
    events: list[dict]


@router.post("/recordings/{recording_id}/input")
async def send_recording_input(
    recording_id: str,
    data: RecordingInputIn,
    _: User = Depends(require_permission("case:manage")),
):
    """把一批输入事件转给录制进程，回 `{accepted:n}`。

    `accepted` 可能小于送来的条数（会话刚结束、写队列被挤爆），前端不必重试：输入是
    实时信号，补发一批过期坐标只会把点击打到别的元素上。
    """
    if browser_recorder.get(recording_id) is None:
        raise NotFoundError("录制会话不存在或已结束")
    events = _validated_events(data.events)
    accepted = await asyncio.to_thread(browser_recorder.submit_input, recording_id, events)
    return {"code": 200, "message": "success", "data": {"accepted": accepted}}


# 静态路径必须声明在 GET /recordings/{recording_id} 之前：FastAPI 按声明顺序匹配，否则 "start" 会被当成 recording_id 吃掉
@router.get("/recordings")
async def list_active_recordings(
    _: User = Depends(require_permission("case:manage")),
):
    """当前仍在进行（starting/ready）的录制清单。

    用在起录弹窗：撞到并发上限（RECORDER_MAX_SESSIONS）时，用户要能看见「谁在占着」
    并逐条停掉，而不是只收到一句「先停一场」却无从下手。只回内存里活着的会话，
    已停/孤儿不在此列。
    """
    data = await asyncio.to_thread(browser_recorder.list_active)
    return {"code": 200, "message": "success", "data": {"items": data, "limit": max(1, int(settings.RECORDER_MAX_SESSIONS))}}


@router.delete("/recordings/{recording_id}")
async def abort_browser_recording(
    recording_id: str,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """丢弃一场录制：杀进程、释放 chromium，**不生成用例**。

    与 stop 的区别是「不派生脚本/用例」——用户主动关闭当前这场，或在起录弹窗里清一个
    并发名额时用。库里那行推进到 aborted 留档。幂等：进程已不在也回成功（名额已空）。
    """
    await asyncio.to_thread(browser_recorder.abort, recording_id)
    session = await db.get(RecordingSession, recording_id)
    if session is not None and session.status in {"pending"}:
        session.status = "aborted"
        await db.flush()
    return {"code": 200, "message": "已关闭录制", "data": {"id": recording_id}}


@router.get("/recordings/capabilities")
async def get_recorder_capabilities(
    _: User = Depends(require_permission("case:manage")),
):
    """录制环境能力：前端拿它决定「在本机弹出真实浏览器窗口」的默认勾选状态。

    容器/无桌面服务器上开不出可见窗口（没有 X 显示）。把这个选项默认勾上，用户点一次
    「开始录制」就必然撞一次 chromium 崩溃横幅，所以默认值得由后端说了算（见
    `browser_recorder.can_open_visible_window`）。即便前端漏判，start 那边也会兜底降级。
    """
    return {
        "code": 200,
        "message": "success",
        "data": {"visible_window": browser_recorder.can_open_visible_window()},
    }


@router.get("/recordings/{recording_id}")
async def get_browser_recording(
    recording_id: str,
    since: int = 0,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """录制状态轮询。两种来源共用：先看服务端进程，再看库里的会话行。

    顺序不能反：**实时**状态（进程是不是已经自己退了、收到了哪些动作）只有内存里那份
    知道，库里的行只记「开始过」。

    `since` 是前端已经拿到的步骤数，只回增量（游标只增不减）。
    """
    info = await asyncio.to_thread(browser_recorder.info, recording_id, since)
    if info is not None:
        return {"code": 200, "message": "success", "data": _wire_info(info)}
    session = await db.get(RecordingSession, recording_id)
    if session is None:
        raise NotFoundError("录制会话不存在或已过期")
    return {"code": 200, "message": "success", "data": _orphan_info(session)}


# 库里有行、内存无进程：多因后端在录制期间重启过。说清成因并让前端能引导重开，别让用户对着"正在录制"转圈到超时
_ORPHAN_REASONS = {
    "pending": "后端在录制期间重启过，服务端录制进程已丢失，请重新开始录制",
    "expired": "录制会话已过期，请重新开始录制",
}


def _orphan_info(session: RecordingSession) -> dict:
    """只剩库行的会话：状态取「已停止」，字段与实时快照同形，前端一套渲染。"""
    started_at = session.created_at.timestamp() if session.created_at else None
    return {
        "id": session.id,
        "project_id": session.project_id,
        "name": session.name,
        "url": session.url,
        "current_url": session.url,
        "status": "stopped",
        "error": _ORPHAN_REASONS.get(session.status, ""),
        "started_at": started_at,
        "duration_seconds": (
            max(0, round((utcnow() - session.created_at).total_seconds()))
            if session.created_at
            else 0
        ),
        "frame_seq": 0,
        "viewport": {},
        "capture_version": "",
        "actions_total": 0,
        "step_count": 0,
        "step_cursor": 0,
        "steps": [],
        "warnings": [],
        "script_ready": bool((session.script or "").strip()),
    }


def _wire_info(info: dict) -> dict:
    """内存快照 → 接口面。只做两件事：`element` 改名 `locator_label`（`element` 在本仓
    是领域实体 Element，步骤里那个字段其实是定位器的展示名，同名会读错），以及补上
    `step_cursor` = 这一轮之后前端手上的步骤数（也就是下一轮该传的 `since`）。"""
    steps = [
        {
            "action": step["action"],
            "title": step["title"],
            "value": step["value"],
            "locator_label": step.get("element", ""),
        }
        for step in info["steps"]
    ]
    payload = {key: value for key, value in info.items() if key != "steps"}
    payload["steps"] = steps
    payload["step_cursor"] = info["step_count"]
    return payload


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
    """把一段录制脚本变成「脚本模板 + 可执行 UI 用例 + 元素」。

    录制只有一条路，所以这里没有分支：产物就是一段 `--target=python-pytest` 文本，
    生成脚本的那一端（bridge / 会话管理器的纯函数）换过几轮，这一段一直是同一份实现。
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


@router.post("/recordings/{recording_id}/stop")
async def stop_browser_recording(
    recording_id: str,
    _: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    """结束录制并生成用例：杀掉 bridge 进程树，脚本就地从已收到的动作生成。

    脚本是动作的派生物，所以 bridge 死了也照样能出脚本；出不来只有一种情况 —— 用户一次
    操作都没做，那要照实说清是哪一种（进程自己退了 vs 没操作），否则用户会以为功能坏了。
    """
    try:
        recording, script = await asyncio.to_thread(browser_recorder.stop, recording_id)
    except KeyError:
        raise NotFoundError("录制会话不存在或服务已重启")
    if not script:
        # info() 拿锁并对已收动作重跑脚本解析，是同步阻塞活，丢到线程里别在事件循环上阻塞
        info = await asyncio.to_thread(browser_recorder.info, recording.id)
        # 分清两种「没脚本」：进程自己死了（环境问题，要给日志）vs 用户没操作（提示重来）
        reason = (
            f"录制进程已退出：{info['error'] or '子进程没有任何输出'}"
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
    # 库里那行是本场录制的留档：推进到 materialized 并存脚本，免得重启后只看到一行 pending 幽灵录制
    session = await db.get(RecordingSession, recording_id)
    if session is not None:
        session.status = "materialized"
        session.script = script
        await db.flush()
    return result
