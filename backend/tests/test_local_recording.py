"""本机录制主链路单测：发作业单 → 客户端回传 → 生成用例。

**为什么这条链能纯文本测**：录制这件事里唯一需要浏览器的是"用户点页面"，而那一步
被搬到用户自己机器上了。服务端只剩两件事——发一次性 token、把回传的 pytest 文本交给
`codegen_parser` 静态解析。所以整条链在内存 SQLite 上跑得完，不需要 Playwright、
不需要 X server，CI 里也不会因为缺浏览器而红。

锁定的语义（每条都对应一个"错了不会立刻报错"的坑）：

1. token 明文只在建会话的响应里出现一次，库里只存 sha256 —— 库被读到也不能顶替用户回传。
2. 客户端脚本里的回传地址来自**页面 Origin**，不是后端自己看到的地址。容器里后端只绑
   回环、对外只有前端 3066，用 `request.url` 拼出来的地址在用户机器上连不上。
3. 回传只认对的 token；错的、过期的都是 401，且过期会话会被就地标成 expired。
4. 同一个会话不能被回传两次（第二次 409），但**信息要准**：重传最常见的原因是网络抖动
   而不是攻击，所以第二次必须是「已经收到过脚本」而不是「Token 无效」。
5. `stop` 在 `origin=local` 时不碰任何子进程，直接拿库里的脚本走**和服务端录制完全同一份**
   落库实现，产出 TestCase + TestScript + Element + ui_steps。
6. 脚本体积上限拦在解析之前 —— 上传的脚本在执行侧可能被当 pytest 跑，不能来多少收多少。
7. URL 里的单引号必须在生成的客户端脚本里被转义：那段脚本要在用户机器上执行，
   引号闭合掉就是命令注入。
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

from app.api.v1.testdesign import (
    LocalRecordingStartIn,
    get_browser_recording,
    start_local_recording,
    stop_browser_recording,
    upload_recorded_script,
)
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError, UnauthorizedError
from app.database import Base
from app.models.mixins import utcnow
from app.models.project import Project
from app.models.system import User
from app.models.testdesign import Element, RecordingSession, TestCase, TestScript
from app.services import local_recording

# 真实的 codegen 产物形态（`--target=python-pytest`）。故意包含重复定位器，
# 用来确认元素去重在这条路上同样生效。
RECORDED = '''from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.goto("https://demo.local/")
    page.get_by_role("textbox", name="用户名").click()
    page.get_by_role("textbox", name="用户名").fill("admin")
    page.get_by_role("button", name="登录").click()
'''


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


def _request(body: bytes = b"", headers: dict[str, str] | None = None) -> Request:
    """最小可用的 Starlette Request：只需要 headers 与 body。"""
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/design/recordings/x/upload",
            "raw_path": b"/api/v1/design/recordings/x/upload",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (k.lower().encode(), v.encode())
                for k, v in (headers or {"host": "backend:3088"}).items()
            ],
            "server": ("backend", 3088),
            "client": ("127.0.0.1", 51000),
        },
        receive=_receiver(body),
    )


def _receiver(body: bytes):
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


async def _start(session, user, url: str = "https://demo.local/login") -> dict:
    resp = await start_local_recording(
        LocalRecordingStartIn(project_id=1, name="录制 UI 用例", url=url),
        _request(headers={"origin": "http://localhost:3066", "host": "backend:3088"}),
        user=user,
        db=session,
    )
    assert resp["code"] == 200, resp["message"]
    return resp["data"]


def _token_of(data: dict) -> str:
    """把 token 从客户端脚本里抠回来 —— 它只在这里出现，接口不单独回明文字段。"""
    marker = "'X-Record-Token' = '"
    start = data["powershell"].index(marker) + len(marker)
    return data["powershell"][start : data["powershell"].index("'", start)]


@pytest.mark.asyncio
async def test_start_issues_token_and_client_scripts(session, user):
    """建会话 = 发作业单：库里只有 hash，明文只在客户端脚本里。"""
    data = await _start(session, user)

    row = await session.scalar(select(RecordingSession))
    assert (row.origin, row.status, row.project_id, row.user_id) == ("local", "pending", 1, 7)

    token = _token_of(data)
    assert token and token not in (row.token_hash or "")
    assert row.token_hash == local_recording.hash_token(token)
    # 明文 token 绝不能落库，否则「读到库」就等于「能顶替用户回传」
    assert token not in json.dumps(
        {c.name: getattr(row, c.name) for c in RecordingSession.__table__.columns}, default=str
    )

    # 回传地址跟着页面 Origin 走：后端自己看到的 backend:3088 在用户机器上连不上
    assert data["upload_url"] == f"http://localhost:3066/api/v1/design/recordings/{row.id}/upload"
    assert data["upload_url"] in data["powershell"] and data["upload_url"] in data["shell"]
    # 客户端与服务端的 playwright 必须同版本，否则 codegen 产物可能是 parser 不认的形态
    assert data["playwright_version"] == local_recording.playwright_pin()
    assert f"playwright=={data['playwright_version']}" in data["powershell"]
    # Windows 上优先用系统自带 Edge，省掉约 150MB 的内核下载
    assert "msedge" in data["powershell"]


@pytest.mark.asyncio
async def test_upload_then_stop_creates_case_steps_and_elements(session, user):
    """主链路：回传脚本 → stop 生成用例、脚本模板、元素、可编辑步骤。"""
    data = await _start(session, user)
    token = _token_of(data)
    rid = data["id"]

    up = await upload_recorded_script(
        rid,
        _request(RECORDED.encode("utf-8")),
        x_record_token=token,
        client_version="1.42.0",
        db=session,
    )
    assert up["code"] == 200
    row = await session.scalar(select(RecordingSession))
    assert (row.status, row.client_version) == ("uploaded", "1.42.0")
    assert row.script == RECORDED.strip()

    # 轮询接口在本机会话上也要能回状态（前端靠 script_ready 点亮「生成用例」）
    got = await get_browser_recording(rid, db=session)
    assert got["data"]["script_ready"] is True
    assert got["data"]["status"] == "stopped"

    stopped = await stop_browser_recording(rid, db=session)
    assert stopped["code"] == 200, stopped["message"]
    assert stopped["data"]["step_count"] == 4

    case = await session.scalar(select(TestCase))
    assert (case.case_type, case.url, case.name) == ("ui", "https://demo.local/login", "录制 UI 用例")
    steps = json.loads(case.ui_steps)
    assert [s["action"] for s in steps] == ["goto", "click", "fill", "click"]
    assert steps[2]["value"] == "admin"
    # 同一个 textbox 的 click 与 fill 复用同一个元素
    assert steps[1]["element_id"] == steps[2]["element_id"]
    # 原始脚本照旧留档，用户要能对着原文核步骤
    assert case.script_source == RECORDED.strip()

    template = await session.scalar(select(TestScript))
    assert template.name == "录制 UI 用例（录制脚本）" and template.content == RECORDED.strip()
    elements = (await session.execute(select(Element))).scalars().all()
    assert {(e.locator_type, e.locator_value) for e in elements} == {
        ("role", 'textbox[name="用户名"i]'),
        ("role", 'button[name="登录"i]'),
    }
    assert (await session.scalar(select(RecordingSession))).status == "materialized"


@pytest.mark.asyncio
async def test_upload_rejects_wrong_token(session, user):
    """错 token 一律 401，且不能留下任何痕迹。"""
    data = await _start(session, user)

    with pytest.raises(UnauthorizedError):
        await upload_recorded_script(
            data["id"], _request(RECORDED.encode()), x_record_token="wrong-token", db=session
        )

    row = await session.scalar(select(RecordingSession))
    assert (row.status, row.script) == ("pending", None)


@pytest.mark.asyncio
async def test_upload_rejects_expired_session(session, user):
    """过期会话回 401 并就地标成 expired —— 别让它继续挂在「正在录制」上。"""
    data = await _start(session, user)
    token = _token_of(data)
    row = await session.scalar(select(RecordingSession))
    row.expires_at = utcnow() - timedelta(minutes=1)
    await session.flush()

    with pytest.raises(UnauthorizedError):
        await upload_recorded_script(
            data["id"], _request(RECORDED.encode()), x_record_token=token, db=session
        )
    assert (await session.scalar(select(RecordingSession))).status == "expired"


@pytest.mark.asyncio
async def test_upload_is_single_use_with_accurate_message(session, user):
    """重传 409「已经收到过脚本」，不是 401。

    单次使用由 status 守着而不是靠清掉 token_hash：真实场景里的第二次回传，绝大多数是
    「服务器收到了、客户端没看到 200」的网络抖动，用户此时该看到的是"已经收到了"，
    而不是一句把人引向错误方向的"Token 无效"。第一次的脚本也不能被第二次覆盖。
    """
    data = await _start(session, user)
    token = _token_of(data)
    await upload_recorded_script(
        data["id"], _request(RECORDED.encode()), x_record_token=token, db=session
    )

    with pytest.raises(ConflictError):
        await upload_recorded_script(
            data["id"],
            _request(b"def test_other(page):\n    page.goto('https://evil.local/')\n"),
            x_record_token=token,
            db=session,
        )
    assert (await session.scalar(select(RecordingSession))).script == RECORDED.strip()


@pytest.mark.asyncio
async def test_upload_rejects_oversized_script(session, user):
    """体积上限拦在解析前：上传内容在执行侧可能被当 pytest 跑，不能来多少收多少。"""
    data = await _start(session, user)
    token = _token_of(data)

    with pytest.raises(BadRequestError):
        await upload_recorded_script(
            data["id"],
            _request(b"x" * (local_recording.MAX_SCRIPT_BYTES + 1)),
            x_record_token=token,
            db=session,
        )
    assert (await session.scalar(select(RecordingSession))).status == "pending"


@pytest.mark.asyncio
async def test_upload_empty_body_keeps_session_retryable(session, user):
    """客户端环境失败时回传空内容：记下错因，但会话仍可重试（token 不失效）。"""
    data = await _start(session, user)
    token = _token_of(data)

    with pytest.raises(BadRequestError):
        await upload_recorded_script(
            data["id"], _request(b"   "), x_record_token=token, error="playwright 未安装", db=session
        )
    row = await session.scalar(select(RecordingSession))
    assert row.status == "pending" and "playwright 未安装" in row.error

    # 修好环境后同一条命令还能用
    ok = await upload_recorded_script(
        data["id"], _request(RECORDED.encode()), x_record_token=token, db=session
    )
    assert ok["code"] == 200


@pytest.mark.asyncio
async def test_stop_before_upload_is_a_clear_400(session, user):
    """脚本还没回来就点「生成用例」：回 400 说清在等什么，不是 500。"""
    data = await _start(session, user)

    resp = await stop_browser_recording(data["id"], db=session)

    assert resp["code"] == 400 and "还没有收到录制脚本" in resp["message"]
    assert await session.scalar(select(TestCase)) is None


@pytest.mark.asyncio
async def test_local_stop_never_touches_subprocesses(session, user, monkeypatch):
    """`origin=local` 的 stop 不许去杀进程 —— 本机录制在服务端没有进程可杀。"""
    def boom(*_a, **_k):
        raise AssertionError("本机录制的 stop 不该调用服务端 stop_recording")

    # 打在 testdesign 的名字上，不是 browser_recorder 的：端点是
    # `from ... import stop_recording` 直接绑进来的，改源模块属性对它没有影响，
    # 那样的 monkeypatch 看着像在测东西，其实什么都没锁住。
    monkeypatch.setattr("app.api.v1.testdesign.recording.stop_recording", boom)
    data = await _start(session, user)
    await upload_recorded_script(
        data["id"], _request(RECORDED.encode()), x_record_token=_token_of(data), db=session
    )

    resp = await stop_browser_recording(data["id"], db=session)
    assert resp["code"] == 200


@pytest.mark.asyncio
async def test_unknown_session_is_not_found(session, user):
    """不存在的会话：404，而不是把 None 一路带下去炸在别处。"""
    with pytest.raises(NotFoundError):
        await get_browser_recording("deadbeef" * 4, db=session)
    with pytest.raises(NotFoundError):
        await upload_recorded_script(
            "deadbeef" * 4, _request(RECORDED.encode()), x_record_token="t", db=session
        )


@pytest.mark.asyncio
async def test_start_rejects_bad_url_and_unknown_project(session, user):
    """URL 与项目在建会话时就校验：作业单发出去了才发现填错，用户得白跑一趟本机录制。"""
    resp = await start_local_recording(
        LocalRecordingStartIn(project_id=1, url="demo.local"),
        _request(),
        user=user,
        db=session,
    )
    assert resp["code"] == 400

    with pytest.raises(NotFoundError):
        await start_local_recording(
            LocalRecordingStartIn(project_id=999, url="https://demo.local/"),
            _request(),
            user=user,
            db=session,
        )
    assert await session.scalar(select(RecordingSession)) is None


@pytest.mark.asyncio
async def test_client_scripts_escape_quotes_in_url(session, user):
    """URL 里的单引号必须转义 —— 那段脚本要在用户自己的机器上执行。"""
    data = await _start(session, user, url="https://demo.local/?q='+whoami+'")

    assert "''+whoami+''" in data["powershell"]
    assert "'\\''+whoami+'\\''" in data["shell"]


@pytest.mark.asyncio
async def test_expired_pending_sessions_are_swept_lazily(session, user):
    """过期的老会话在下一次建会话时被顺手清掉，不需要常驻清扫任务。"""
    session.add(
        RecordingSession(
            id="a" * 32,
            project_id=1,
            user_id=7,
            name="旧的",
            url="https://demo.local/",
            origin="local",
            status="pending",
            token_hash="x",
            expires_at=utcnow() - timedelta(hours=3),
        )
    )
    await session.flush()

    await _start(session, user)

    assert (await session.get(RecordingSession, "a" * 32)).status == "expired"
