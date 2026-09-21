"""`POST /skills/{id}/export-reply` 的返回契约：产物必须带得回 id。

用户报障的形态是"导出弹框里只能看到一段裸文本预览"。要换成真正的产物卡片
（点开走 PreviewModal 富预览），前端就必须拿到**产物 id**——`PreviewModal` 靠
`detail.id` 拉 blob，只回文件名的卡片是点不开的。

这里锁四件事：
1. `export_session_reply` 回的每个产物都带真实主键，且该 id 能被产物详情端点取到
   ——落库了但 id 没落定（忘了 flush）与没落库，对前端是同一种坏。
2. 端点响应 `data` **三键齐全**（files / artifacts / errors）。前端无条件读
   `data.errors`，缺键直接报错；"没勾格式"那条提前返回曾经只给 files。
3. `files` 仍是纯文件名数组——老调用方逐字节不变，这是向后兼容的硬要求。
4. 部分格式失败时 HTTP 仍是 200 且 `errors` 非空：勾 4 个只出 3 个文件时，
   用户必须能看到第 4 个为什么没出来（这段文案是"pdf 导出失败：未找到微软雅黑"
   这类信息在 UI 上的唯一去处）。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.skills.artifacts import get_artifact
from app.api.v1.skills.market import export_reply_endpoint
from app.api.v1.skills.market import export_preview_endpoint
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.ai import ChatMessage, ChatSession, Skill
from app.models.system import User
from app.services.skill_runtime import export_session_reply

pytestmark = pytest.mark.asyncio

REPLY_MD = """# 用例清单

| 用例 | 步骤 |
|---|---|
| 登录 | 1. 打开<br>2. 输入 |
"""

# 两条助手消息：旧的是续写拼进同一 ChatMessage 的全文，新的是之后又聊的一轮。
FULL_CONTINUATION_200 = "# 完整续写\n\n| 用例 | 步骤 |\n|---|---|\n| TC-旧 | 100+100=200 |"
LATEST_ONLY_100 = "# 最新短回复\n\n| 用例 | 步骤 |\n|---|---|\n| TC-新 | 只导最新会拿到这段 |"


@pytest_asyncio.fixture
async def maker():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session


@pytest_asyncio.fixture
async def env(db, tmp_path, monkeypatch):
    """一个只有 SKILL.md 的知识型技能 + 一个已有助手回复的会话。

    产物落在 tmp 下的 uploads/artifacts，UPLOAD_DIR 整体指到 tmp_path：
    `_contract_dir` 的安全检查要求技能装在 UPLOAD_DIR/skills 下面。
    """
    monkeypatch.setattr("app.services.skill_runtime.settings.UPLOAD_DIR", str(tmp_path))
    skills = tmp_path / "skills" / "cases"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("# 用例设计", encoding="utf-8")

    user = User(username="tester", email="t@example.com", hashed_password="x")
    db.add(user)
    await db.flush()
    skill = Skill(name="用例设计", install_path=str(skills), source="github")
    session = ChatSession(title="导出会话", user_id=user.id)
    db.add_all([skill, session])
    await db.flush()
    db.add_all(
        [
            ChatMessage(session_id=session.id, role="user", content="生成用例"),
            ChatMessage(session_id=session.id, role="assistant", content=REPLY_MD),
        ]
    )
    await db.flush()
    return {"user": user, "skill": skill, "session": session}

@pytest_asyncio.fixture
async def two_replies(env, db):
    """同一会话再落两条助手消息：旧全文 + 新短回复。"""
    older = ChatMessage(
        session_id=env["session"].id, role="assistant", content=FULL_CONTINUATION_200
    )
    newer = ChatMessage(
        session_id=env["session"].id, role="assistant", content=LATEST_ONLY_100
    )
    db.add_all([older, newer])
    await db.flush()
    return {"older": older, "newer": newer}


class _Payload:
    """端点形参是 pydantic 模型；可选 message_id 钉死要导出的那条助手回复。"""

    def __init__(self, session_id: int, formats: list[str], message_id: int | None = None):
        self.session_id = session_id
        self.formats = formats
        self.message_id = message_id

# --------------------------------------------------------------------------
# 服务层：id 必须落定
# --------------------------------------------------------------------------


async def test_saved_artifacts_carry_a_real_primary_key(db, env):
    saved, errors = await export_session_reply(
        db, env["skill"].id, REPLY_MD, env["session"].id, duration_ms=0, formats=["xlsx"]
    )
    assert errors == []
    assert len(saved) == 1
    art = saved[0]
    # id 是产物卡片能不能点开的全部前提
    assert isinstance(art["id"], int) and art["id"] > 0
    assert art["filename"].endswith(".xlsx")
    assert art["size_bytes"] > 0
    assert art["content_type"]


async def test_that_id_is_actually_fetchable_from_the_detail_endpoint(db, env):
    """落库了但 id 取不回来，与没落库对前端是同一种坏。"""
    saved, _ = await export_session_reply(
        db, env["skill"].id, REPLY_MD, env["session"].id, duration_ms=0, formats=["xlsx"]
    )
    await db.commit()
    detail = await get_artifact(saved[0]["id"], _=env["user"], db=db)
    assert detail["data"]["id"] == saved[0]["id"]
    assert detail["data"]["filename"] == saved[0]["filename"]


async def test_one_flush_assigns_ids_to_the_whole_batch(db, env):
    """多格式一次落库：无需逐条 flush，一次 flush 给本批全部行分配 id。"""
    saved, _ = await export_session_reply(
        db,
        env["skill"].id,
        REPLY_MD,
        env["session"].id,
        duration_ms=0,
        formats=["xlsx", "docx"],
    )
    ids = [a["id"] for a in saved]
    assert len(saved) == 2
    assert all(isinstance(i, int) and i > 0 for i in ids)
    assert len(set(ids)) == 2


# --------------------------------------------------------------------------
# 端点：三键齐全 + 向后兼容
# --------------------------------------------------------------------------


async def test_response_has_all_three_keys(db, env):
    res = await export_reply_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx"]),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    data = res["data"]
    assert set(data) >= {"files", "artifacts", "errors"}
    # files 仍是纯文件名数组：老调用方逐字节不变
    assert all(isinstance(f, str) for f in data["files"])
    assert data["files"] == [a["filename"] for a in data["artifacts"]]
    assert all("id" in a for a in data["artifacts"])


async def test_empty_format_selection_still_returns_all_three_keys(db, env):
    """这条提前返回曾经只给 files——前端 data.errors.map() 会直接炸。"""
    res = await export_reply_endpoint(
        env["skill"].id, _Payload(env["session"].id, []), current=env["user"], db=db
    )
    assert set(res["data"]) >= {"files", "artifacts", "errors"}
    assert res["data"] == {"files": [], "artifacts": [], "errors": []}


async def test_partial_failure_keeps_http_200_and_reports_why(db, env, monkeypatch):
    """勾 4 个只出 3 个时，第 4 个为什么没出来必须能传到 UI。"""
    import app.services.skill_export as se

    def _boom(md, title=""):
        raise RuntimeError("PDF 导出需要中文字体：未找到微软雅黑/黑体/宋体")

    # 必须换 EXPORTERS 里那份引用：该 dict 在**导入时**就抓住了函数对象，
    # patch 模块属性 se.to_pdf 会静默地什么都不发生（真的 pdf 照旧产出）。
    _, ext, mime = se.EXPORTERS["pdf"]
    monkeypatch.setitem(se.EXPORTERS, "pdf", (_boom, ext, mime))

    res = await export_reply_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx", "pdf"]),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    assert len(res["data"]["artifacts"]) == 1  # xlsx 照常产出
    assert res["data"]["errors"], "失败原因不能被吞掉"
    # 文案取后端原句，不在前端改写
    assert "未找到微软雅黑" in "；".join(res["data"]["errors"])


# --------------------------------------------------------------------------
# 端点：可选 message_id 钉死助手回复（无 id 仍走 latest）
# --------------------------------------------------------------------------


async def _capture_export_reply(monkeypatch):
    """拦截落库导出，只记下端点取出的回复正文。"""
    captured: dict[str, str] = {}

    async def _fake(db, skill_id, reply, session_id, duration_ms=0, formats=None):
        captured["reply"] = reply
        return [], []

    monkeypatch.setattr("app.api.v1.skills.market.export_session_reply", _fake)
    return captured


async def _capture_preview_reply(monkeypatch):
    """拦截试转换，只记下端点取出的回复正文。"""
    captured: dict[str, str] = {}

    def _fake(reply, formats, title="导出预览"):
        captured["reply"] = reply
        return [], []

    monkeypatch.setattr("app.services.skill_export.export_reply", _fake)
    return captured


async def test_message_id_pins_older_assistant_reply(db, env, two_replies, monkeypatch):
    """带 message_id 必须导那条旧的全文，不能滑到之后又聊的最新一条。"""
    captured = await _capture_export_reply(monkeypatch)
    res = await export_reply_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx"], message_id=two_replies["older"].id),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    assert captured["reply"] == FULL_CONTINUATION_200


async def test_omitted_message_id_uses_latest_assistant_reply(db, env, two_replies, monkeypatch):
    """老调用方不传 message_id：仍取最新一条助手回复。"""
    captured = await _capture_export_reply(monkeypatch)
    res = await export_reply_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx"]),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    assert captured["reply"] == LATEST_ONLY_100


async def test_preview_message_id_pins_older_assistant_reply(db, env, two_replies, monkeypatch):
    captured = await _capture_preview_reply(monkeypatch)
    res = await export_preview_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx"], message_id=two_replies["older"].id),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    assert captured["reply"] == FULL_CONTINUATION_200


async def test_preview_omitted_message_id_uses_latest(db, env, two_replies, monkeypatch):
    captured = await _capture_preview_reply(monkeypatch)
    res = await export_preview_endpoint(
        env["skill"].id,
        _Payload(env["session"].id, ["xlsx"]),
        current=env["user"],
        db=db,
    )
    assert res["code"] == 200
    assert captured["reply"] == LATEST_ONLY_100


async def test_message_id_foreign_or_non_assistant_is_404(db, env, two_replies):
    """钉死的消息必须属于该会话、role=assistant、会话归当前用户。"""
    user_msg = await db.scalar(
        select(ChatMessage).where(
            ChatMessage.session_id == env["session"].id, ChatMessage.role == "user"
        )
    )
    assert user_msg is not None

    with pytest.raises(NotFoundError):
        await export_reply_endpoint(
            env["skill"].id,
            _Payload(env["session"].id, ["xlsx"], message_id=user_msg.id),
            current=env["user"],
            db=db,
        )

    with pytest.raises(NotFoundError):
        await export_reply_endpoint(
            env["skill"].id,
            _Payload(env["session"].id, ["xlsx"], message_id=9_999_999),
            current=env["user"],
            db=db,
        )

    other = User(username="other", email="o@example.com", hashed_password="x")
    db.add(other)
    await db.flush()
    foreign = ChatSession(title="别人的会话", user_id=other.id)
    db.add(foreign)
    await db.flush()
    foreign_msg = ChatMessage(
        session_id=foreign.id, role="assistant", content=FULL_CONTINUATION_200
    )
    db.add(foreign_msg)
    await db.flush()

    with pytest.raises(NotFoundError):
        await export_reply_endpoint(
            env["skill"].id,
            _Payload(foreign.id, ["xlsx"], message_id=foreign_msg.id),
            current=env["user"],
            db=db,
        )

    with pytest.raises(NotFoundError):
        await export_reply_endpoint(
            env["skill"].id,
            _Payload(env["session"].id, ["xlsx"], message_id=foreign_msg.id),
            current=env["user"],
            db=db,
        )
