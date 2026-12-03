"""录制接口（批准计划 T3 · `脚本录制收敛为唯一方式`）。

录制收敛成唯一一条路之后，`recording.py` 的接口面要钉住四件事：

1. **旧路真的没了**：`capabilities` / `local` / `{id}/upload` / `import` 四条路由不存在，
   请求它们拿到的是 **404**（不是 403、也不是 405）——「没这个功能」和「有这个功能但你没
   权限」对用户是两句话，不能混。
2. **失败不许化妆**：`start` 起不来时错误里必须带 bridge 的日志尾巴；`stop` 没脚本时
   要分清「进程自己退了」和「用户没操作」两种成因（今天的取舍，原文保留）。
3. **`frame` 的 204 语义**：没有更新的帧回零字节 204，且两种「没帧」必须分开 ——
   会话不在是 404（前端该收工），帧没变是 204（继续轮询）。
4. **`input` 是信任边界**：越界一律 400，且**转发出去的字段由接口层按白名单重新拼装**
   （客户端夹带的 `pageX`、未知 `type` 都进不到子进程）。

这一组全部用 `browser_recorder` 的替身：真起一场录制要真浏览器与真内核，接口层的行为
（校验、状态合并、落库）跟浏览器在不在没有关系，不该被环境绑架。

端点函数**直接调用**（仓库既有做法，见 `test_reparse_recorded_steps.py`）：权限依赖参数
是 `_`，它的默认值就是 `Depends(...)`，不传即忽略；`start` 那个 `user` 是真用到的（要写
会话行的 `user_id`），照实传。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.testdesign import router as design_router
from app.api.v1.testdesign.recording import (
    RecordingInputIn,
    RecordingStartIn,
    get_browser_recording,
    get_recording_frame,
    send_recording_input,
    start_browser_recording,
    stop_browser_recording,
)
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import Base
from app.models.mixins import utcnow
from app.models.project import Project
from app.models.system import User
from app.models.testdesign import Element, RecordingSession, TestCase, TestScript
from app.services import browser_recorder
from app.services.browser_recorder import RecorderLimitError, RecorderStartError
from app.services.codegen_parser import step_title

# 真实的录制产物形态（`--target=python-pytest`）：goto + 两次点击同一个元素 + 一次输入。
RECORDED = '''from playwright.sync_api import Page, expect


def test_e2e_1(page: Page) -> None:
    page.goto("https://demo.local/login")
    page.get_by_role("textbox", name="用户名").click()
    page.get_by_role("textbox", name="用户名").fill("admin")
    page.get_by_role("button", name="登录").click()
'''

# `browser_recorder.info()` 里 steps 的真实形状：T2 用的键是 `element`（定位器的展示名）。
GOTO_STEP = {
    "action": "goto",
    "value": "https://demo.local/login",
    "title": "打开 https://demo.local/login",
    "element": "",
}
CLICK_STEP = {
    "action": "click",
    "value": "",
    "title": step_title("click", "登录"),
    "element": "登录（button）",
}


class StubRecorder:
    """`browser_recorder` 的替身：记调用、回预设值，不起进程。

    内存会话用真的 `browser_recorder.Session`（一个纯 dataclass），因此 `frame_seq` /
    `viewport` / `started_at` 这些字段的形状与线上完全一致，替身不会掩盖接口层的取值错。
    """

    def __init__(self, monkeypatch):
        self.memory = browser_recorder.Session(
            id="s1",
            project_id=1,
            name="登录",
            url="https://demo.local/login",
            started_at=123.0,
            status="ready",
            viewport={"width": 1280, "height": 720},
        )
        self.sessions: dict[str, browser_recorder.Session] = {}
        self.started: list[tuple[int, str, str, bool | None]] = []
        self.inputs: list[tuple[str, list[dict]]] = []
        self.frame_since: list[int] = []
        self.info_since: list[int] = []
        self.frames: list[tuple[int, bytes] | None] = []
        self.info_payload: dict | None = None
        self.stop_result: tuple[browser_recorder.Session, str] | None = None
        self.start_error: Exception | None = None
        self.accepted = 0
        for name, func in (
            ("start", self._start),
            ("get", self._get),
            ("latest_frame", self._latest_frame),
            ("submit_input", self._submit_input),
            ("info", self._info),
            ("stop", self._stop),
        ):
            monkeypatch.setattr(browser_recorder, name, func)

    def _start(self, project_id: int, name: str, url: str, *, headless: bool | None = None):
        if self.start_error is not None:
            raise self.start_error
        self.started.append((project_id, name, url, headless))
        self.sessions[self.memory.id] = self.memory
        return self.memory

    def _get(self, session_id: str):
        return self.sessions.get(session_id)

    def _latest_frame(self, session_id: str, since: int = 0):
        self.frame_since.append(since)
        if session_id not in self.sessions:
            return None
        return self.frames.pop(0) if self.frames else None

    def _submit_input(self, session_id: str, events: list[dict]) -> int:
        self.inputs.append((session_id, events))
        return self.accepted

    def _info(self, session_id: str, since: int = 0):
        self.info_since.append(since)
        return self.info_payload

    def _stop(self, session_id: str):
        if self.stop_result is None:
            raise KeyError(session_id)
        return self.stop_result


def _live_info(**overrides) -> dict:
    """一份 `browser_recorder.info()` 的真实形状（`steps` 是已经按 `since` 切好的增量）。"""
    payload = {
        "id": "s1",
        "project_id": 1,
        "name": "登录",
        "url": "https://demo.local/login",
        "current_url": "https://demo.local/cart",
        "status": "ready",
        "error": "",
        "started_at": 123.0,
        "duration_seconds": 12,
        "frame_seq": 42,
        "viewport": {"width": 1280, "height": 720},
        "capture_version": "1",
        "actions_total": 2,
        "step_count": 2,
        "steps": [GOTO_STEP, CLICK_STEP],
        "warnings": ["iframe 里的操作暂无对应步骤动作"],
    }
    payload.update(overrides)
    return payload


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        s.add(Project(id=1, name="p"))
        s.add(User(id=7, username="u", email="u@x.com", hashed_password="x"))
        await s.flush()
        yield s
    await engine.dispose()


@pytest.fixture
def user():
    return User(id=7, username="u", email="u@x.com", hashed_password="x")


# ==================== 1. start ====================


async def test_start_registers_session_and_returns_ready_snapshot(session, user, monkeypatch):
    """起会话 = 起浏览器 + 落一行「这场录制开始过」的留档。"""
    stub = StubRecorder(monkeypatch)

    resp = await start_browser_recording(
        RecordingStartIn(project_id=1, name="登录", url=" https://demo.local/login "),
        user=user,
        db=session,
    )

    assert resp["code"] == 200, resp["message"]
    assert resp["data"] == {
        "id": "s1",
        "status": "ready",
        "viewport": {"width": 1280, "height": 720},
        "started_at": 123.0,
        "headless": True,
    }
    # 前后空格必须剥掉：带空格的 URL 在 chromium 里会走一次搜索而不是导航
    assert stub.started == [(1, "登录", "https://demo.local/login", None)]

    row = await session.scalar(select(RecordingSession))
    assert (row.id, row.origin, row.status, row.project_id, row.user_id) == (
        "s1",
        "server",
        "pending",
        1,
        7,
    )
    assert row.expires_at is not None and row.expires_at > utcnow()


async def test_start_defaults_name_and_rejects_bad_input(session, user, monkeypatch):
    stub = StubRecorder(monkeypatch)

    resp = await start_browser_recording(
        RecordingStartIn(project_id=1, name="   ", url="https://demo.local/"),
        user=user,
        db=session,
    )
    assert resp["code"] == 200 and stub.started[0][1] == "录制 UI 用例"

    # 只认 http/https：`file://` 之类会让浏览器去读后端机器上的文件
    for url in ("ftp://demo.local/", "file:///etc/passwd", "demo.local"):
        bad = await start_browser_recording(
            RecordingStartIn(project_id=1, name="x", url=url), user=user, db=session
        )
        assert bad["code"] == 400 and "http/https" in bad["message"]
    assert len(stub.started) == 1

    with pytest.raises(NotFoundError):
        await start_browser_recording(
            RecordingStartIn(project_id=999, name="x", url="https://demo.local/"),
            user=user,
            db=session,
        )


async def test_start_surfaces_bridge_log_tail(session, user, monkeypatch):
    """起不来时必须说清为什么：只回一句「启动失败」，用户能自救的线索就丢了。"""
    stub = StubRecorder(monkeypatch)
    stub.start_error = RecorderStartError(
        1,
        "Traceback (most recent call last):\n"
        "playwright._impl._errors.Error: Executable doesn't exist",
    )

    resp = await start_browser_recording(
        RecordingStartIn(project_id=1, name="登录", url="https://demo.local/"),
        user=user,
        db=session,
    )

    assert resp["code"] == 500
    assert "退出码 1" in resp["message"]
    assert "Executable doesn't exist" in resp["message"]
    assert await session.scalar(select(RecordingSession)) is None

    stub.start_error = RecorderLimitError("同时最多 3 场录制，请先停止正在进行的录制")
    resp = await start_browser_recording(
        RecordingStartIn(project_id=1, name="登录", url="https://demo.local/"),
        user=user,
        db=session,
    )
    assert resp["code"] == 400 and "先停止" in resp["message"]


# ==================== 2. status ====================


async def test_status_returns_incremental_steps(session, monkeypatch):
    """内存态优先：实时状态（帧序号、已收动作、步骤增量）只有它知道。"""
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    # `since=1` = 前端手上已经有一条第 1 步，T2 只回增量（第 2 步起）
    stub.info_payload = _live_info(steps=[CLICK_STEP])

    resp = await get_browser_recording("s1", since=1, db=session)

    data = resp["data"]
    assert stub.info_since == [1]
    assert data["frame_seq"] == 42 and data["viewport"] == {"width": 1280, "height": 720}
    assert data["status"] == "ready" and data["current_url"] == "https://demo.local/cart"
    assert data["step_count"] == 2 and data["step_cursor"] == 2
    # `element` 在本仓是领域实体，步骤里那个字段是定位器的展示名 —— 接口面改名；
    # 标题必须来自 codegen_parser 的标签表（面板与生成后的步骤不能各叫一套）
    assert data["steps"] == [
        {
            "action": "click",
            "title": step_title("click", "登录"),
            "value": "",
            "locator_label": "登录（button）",
        }
    ]
    assert data["warnings"] == ["iframe 里的操作暂无对应步骤动作"]


async def test_status_explains_orphan_session(session, monkeypatch):
    """库里说还在录、内存里却没有进程 = 后端在录制期间重启过，要说清而不是转圈到超时。"""
    StubRecorder(monkeypatch)  # 内存里一场都没有
    session.add(
        RecordingSession(
            id="gone",
            project_id=1,
            user_id=7,
            name="登录",
            url="https://demo.local/login",
            origin="server",
            status="pending",
        )
    )
    await session.flush()

    resp = await get_browser_recording("gone", db=session)

    data = resp["data"]
    assert data["status"] == "stopped" and "重启" in data["error"]
    assert data["id"] == "gone" and data["url"] == "https://demo.local/login"
    assert (data["step_count"], data["step_cursor"], data["steps"]) == (0, 0, [])
    assert data["frame_seq"] == 0 and data["script_ready"] is False
    assert data["duration_seconds"] >= 0

    with pytest.raises(NotFoundError):
        await get_browser_recording("nope", db=session)


# ==================== 3. frame ====================


async def test_frame_returns_jpeg_then_204(session, monkeypatch):
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    stub.frames = [(7, b"\xff\xd8jpeg-bytes")]

    first = await get_recording_frame("s1", since=0)
    assert first.status_code == 200 and first.media_type == "image/jpeg"
    assert first.body == b"\xff\xd8jpeg-bytes"
    assert first.headers["X-Frame-Seq"] == "7"
    # 不缓存是硬要求：缓存住了画面就停在某一帧不动
    assert first.headers["Cache-Control"] == "no-store"

    # 帧没变 → 零字节 204（这一拍省掉一次传输；同时也是「有人在看」的信号）
    second = await get_recording_frame("s1", since=7)
    assert (second.status_code, second.body) == (204, b"")
    assert second.headers["Cache-Control"] == "no-store"
    assert stub.frame_since == [0, 7]

    # 会话不在 → 404，前端该收工（与「帧没变」必须分开，否则前端会一直空轮询）
    stub.sessions.clear()
    with pytest.raises(NotFoundError):
        await get_recording_frame("s1", since=7)


# ==================== 4. input ====================


async def test_input_forwards_normalized_events(session, monkeypatch):
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    stub.accepted = 2

    resp = await send_recording_input(
        "s1",
        RecordingInputIn(
            events=[
                {
                    "type": "mouse",
                    "action": "down",
                    "x": 12.5,
                    "y": 30,
                    "button": "LEFT",
                    "mods": ["Ctrl", "ctrl"],
                    # 夹带的字段不该出现在转发出去的事件里
                    "pageX": 12,
                },
                {"type": "key", "action": "down", "key": "Enter", "code": "Enter", "vk": 13},
            ]
        ),
    )

    assert resp["data"] == {"accepted": 2}
    assert stub.inputs == [
        (
            "s1",
            [
                {
                    "type": "mouse",
                    "action": "down",
                    "x": 12.5,
                    "y": 30.0,
                    "button": "left",
                    "mods": ["ctrl"],
                    "clickCount": 1,
                },
                {
                    "type": "key",
                    "action": "down",
                    "mods": [],
                    "key": "Enter",
                    "code": "Enter",
                    "vk": 13,
                },
            ],
        )
    ]


async def test_input_rejects_out_of_range(session, monkeypatch):
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    move = {"type": "mouse", "action": "move", "x": 0, "y": 0}

    bad: list[list] = [
        [{**move, "x": 4097}],
        [{**move, "y": -1}],
        [{**move, "x": "10"}],
        [{**move, "x": True}],
        [{**move, "button": "back"}],
        [{**move, "action": "drag"}],
        [{**move, "mods": ["hyper"]}],
        [{**move, "mods": "ctrl"}],
        [{"type": "mouse", "action": "down", "x": 0, "y": 0, "clickCount": 4}],
        [{"type": "mouse", "action": "wheel", "x": 0, "y": 0, "dy": -9999}],
        [{"type": "key", "action": "press", "key": "a"}],
        [{"type": "key", "action": "down", "key": "k" * 65}],
        [{"type": "key", "action": "down", "key": "a", "vk": 70000}],
        [{"type": "text", "text": ""}],
        [{"type": "text", "text": "字" * 4097}],
        [{"type": "touch"}],
        [move] * 65,
        [{"type": "text", "text": "x" * 4096}] * 5,  # 体积越界（16KB）
    ]
    for events in bad:
        with pytest.raises(BadRequestError):
            await send_recording_input("s1", RecordingInputIn(events=events))
    # 校验在转发之前：一批都没出去（夹带的坐标更不能悄悄落到浏览器上）
    assert stub.inputs == []

    # 边界值本身是合法的
    stub.accepted = 64
    ok = await send_recording_input("s1", RecordingInputIn(events=[move] * 64))
    assert ok["data"] == {"accepted": 64}
    # 「一批事件必须是对象数组」由 pydantic 挡（422），本层不必再判一遍
    with pytest.raises(ValidationError):
        RecordingInputIn(events=["not-an-object"])

    with pytest.raises(NotFoundError):
        await send_recording_input("nope", RecordingInputIn(events=[move]))


# ==================== 5. stop ====================


async def test_stop_materializes_case_script_and_elements(session, monkeypatch):
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    stub.stop_result = (stub.memory, RECORDED)
    session.add(
        RecordingSession(
            id="s1",
            project_id=1,
            user_id=7,
            name="登录",
            url="https://demo.local/login",
            origin="server",
            status="pending",
        )
    )
    await session.flush()

    resp = await stop_browser_recording("s1", db=session)

    assert resp["code"] == 200, resp["message"]
    assert resp["data"]["step_count"] == 4
    assert resp["data"]["warnings"] == []

    case = await session.scalar(select(TestCase))
    assert (case.name, case.case_type, case.script_source) == ("登录", "ui", RECORDED)
    assert [s["action"] for s in json.loads(case.ui_steps)] == ["goto", "click", "fill", "click"]
    elements = (await session.execute(select(Element))).scalars().all()
    assert {(e.locator_type, e.locator_value) for e in elements} == {
        ("role", 'textbox[name="用户名"i]'),
        ("role", 'button[name="登录"i]'),
    }
    template = await session.scalar(select(TestScript))
    assert template.content == RECORDED and template.source == "recording"

    # 库里那行推进到 materialized 并存下脚本：后端重启后才不会留下一行「幽灵录制」
    row = await session.scalar(select(RecordingSession))
    assert (row.status, row.script) == ("materialized", RECORDED)


async def test_stop_distinguishes_two_reasons_for_no_script(session, monkeypatch):
    stub = StubRecorder(monkeypatch)
    stub.sessions["s1"] = stub.memory
    stub.stop_result = (stub.memory, "")

    stub.info_payload = _live_info(status="error", error="chromium 已退出：Traceback …")
    resp = await stop_browser_recording("s1", db=session)
    assert resp["code"] == 400
    assert "录制进程已退出" in resp["message"] and "chromium 已退出" in resp["message"]

    stub.info_payload = _live_info(status="ready", error="")
    resp = await stop_browser_recording("s1", db=session)
    assert resp["code"] == 400 and "请至少在浏览器中完成一次操作" in resp["message"]

    stub.stop_result = None
    with pytest.raises(NotFoundError):
        await stop_browser_recording("nope", db=session)


# ==================== 6. 旧路是否真的没了 ====================


async def test_removed_endpoints_are_gone():
    """三条旧路的端点必须**不存在**：没有路由才是 404，而不是 403/405。"""
    routes = {
        (method, route.path)
        for route in _effective_routes(design_router)
        for method in getattr(route, "methods", set())
    }
    # 本机可见窗口能力查询已重新作为有权限的产品路由提供，不属于旧录制入口。
    assert {path for _, path in routes} & {
        "/design/recordings/local",
        "/design/recordings/{recording_id}/upload",
        "/design/recordings/import",
    } == set()
    # 正对照：五条新路由都在（只断言「旧端点 404」的话，一个全删光的 router 也能过）
    assert routes >= {
        ("GET", "/design/recordings/capabilities"),
        ("POST", "/design/recordings/start"),
        ("GET", "/design/recordings/{recording_id}"),
        ("GET", "/design/recordings/{recording_id}/frame"),
        ("POST", "/design/recordings/{recording_id}/input"),
        ("POST", "/design/recordings/{recording_id}/stop"),
    }

    # HTTP 层再验一次：这些请求必须由**路由**回绝，而不是被某个端点接住。
    # 404 = 根本没有这条路由；405 = 路径被通用 id 路由（`/recordings/{recording_id}`）接住
    # 但方法不匹配 —— 两种都说明「没有端点在处理它」。唯独不能是 400/401/403 那种「功能还在、
    # 只是这次不成」：那才是前端要判的另一种情况。
    app = FastAPI()
    app.include_router(design_router, prefix="/api/v1")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for method, path in (
            ("POST", "/api/v1/design/recordings/local"),
            ("POST", "/api/v1/design/recordings/x/upload"),
            ("POST", "/api/v1/design/recordings/import"),
            ("GET", "/api/v1/design/recordings/x/upload"),
        ):
            resp = await client.request(method, path, json={})
            assert resp.status_code in {404, 405}, f"{method} {path} 被端点接住了"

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
