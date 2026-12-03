"""上下文档位（auto / none / pick）：本轮用户消息在任何档位下都必须送到。

用户诉求是"这一轮我不想让它被前面的对话带偏"。要命的地方在于：**本轮用户消息在
调用 `_build_chat_messages` 之前就已经 commit 进库了**（见 `chat()` 的落库段），
所以它本来就混在 auto 那条"最近 20 条"里，`messages += history` 是本轮内容进入
messages 的**唯一路径**（`content` 形参在函数体内只被 RAG 检索用了一次）。

于是"不结合历史"若按字面实现成"不查历史"，送给模型的就是**零条 user 消息**——
只有一个 system，模型完全不知道用户问了什么，却还会一本正经地答。这种坏法在
"接口返回 200 且有回复"的用例下全绿，所以这里直接断言 messages 的形状。

四组钉子：
1. auto 档与本功能上线前**行为一致**（本轮只出现一次，不因新代码被重复追加）；
2. 三档**都**以本轮用户消息结尾（P0 不变量）；
3. pick 档的归属校验、无 limit、配对补齐、剔除本轮；
4. 两道预算超限时会截断，且**明确告知**模型省了多少条（静默截断会让用户
   以为勾了的都送到了）。

时序纪律见 `_make_convo`：本轮必须是最后一条落库的消息。这不是摆设——
首轮实现里两条用例就是因为把填充消息插在本轮之后，通过/失败的原因都不再可信。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1.ai import _build_chat_messages
from app.api.v1.ai.chat import MAX_PICK, MAX_PICK_CHARS
from app.database import Base
from app.models.ai import ChatMessage, ChatSession
from app.models.system import User

pytestmark = pytest.mark.asyncio

THIS_TURN = "这一轮我只想问这个，别看前面"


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
async def owner(db):
    user = User(username="tester", email="t@example.com", hashed_password="x")
    db.add(user)
    await db.flush()
    return user.id


async def _add(db, session_id: int, role: str, content: str) -> int:
    m = ChatMessage(session_id=session_id, role=role, content=content)
    db.add(m)
    await db.flush()
    return m.id


async def _make_convo(db, owner_id: int, history: list[tuple[str, str]]) -> dict:
    """建会话并铺历史，**最后**才追加本轮用户消息。

    真实调用时序里本轮永远是最后一条，也就是本会话 role='user' 的最大 id
    ——`_load_picked_history` 正是据此认出并剔除本轮的。测试若把 user 消息
    插在本轮之后，就造出了线上不存在的形态：`max(id)` 会认错本轮，用例
    通过或失败的原因都不再可信（首轮实现就在这里假红过一次）。
    """
    s = ChatSession(title="上下文会话", user_id=owner_id)
    db.add(s)
    await db.flush()
    ids = [await _add(db, s.id, role, content) for role, content in history]
    current = await _add(db, s.id, "user", THIS_TURN)
    await db.commit()
    return {"sid": s.id, "ids": ids, "current": current}


@pytest_asyncio.fixture
async def convo(db, owner):
    """3 轮问答 + 本轮（已落库）。"""
    return await _make_convo(
        db,
        owner,
        [
            ("user", "第1轮问：基金估值口径"),
            ("assistant", "第1轮答：净值法"),
            ("user", "第2轮问：最大回撤"),
            ("assistant", "第2轮答：复权净值为准"),
            ("user", "第3轮问：任期回报"),
            ("assistant", "第3轮答：按季度年化"),
        ],
    )


async def _build(db, sid: int, content: str = THIS_TURN, **kw):
    """填掉四个必填 kwarg，只把本用例关心的参数露出来。"""
    return await _build_chat_messages(
        db,
        sid,
        content=content,
        ref_skills=[],
        files=[],
        ref_kbs=[],
        top_k=5,
        **kw,
    )


def _users(messages) -> list[str]:
    return [m["content"] for m in messages if m["role"] == "user"]


def _history_of(messages) -> list[dict]:
    """去掉 system 与末尾的本轮，剩下的就是被带上的历史。"""
    return [m for m in messages if m["role"] != "system"][:-1]


# --------------------------------------------------------------------------
# ① auto 档：与上线前行为一致
# --------------------------------------------------------------------------


async def test_auto_is_the_default_and_unchanged(db, convo):
    """不传参数 == 显式 auto。本轮**只出现一次**（它已在 history 里，不该再被追加）。"""
    default, _ = await _build(db, convo["sid"])
    explicit, _ = await _build(db, convo["sid"], context_mode="auto")

    assert default == explicit
    assert [m["role"] for m in default] == ["system"] + ["user", "assistant"] * 3 + ["user"]
    # 最容易犯的新错：auto 下把本轮又 append 一遍 → 模型看到用户问了两遍
    assert _users(default).count(THIS_TURN) == 1


async def test_auto_carries_the_whole_history(db, convo):
    messages, _ = await _build(db, convo["sid"], context_mode="auto")
    body = "\n".join(m["content"] for m in messages)
    assert "第1轮问" in body and "第3轮答" in body


# --------------------------------------------------------------------------
# ② P0 不变量：三档都以本轮用户消息结尾
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["auto", "none", "pick"])
async def test_every_mode_ends_with_this_turn(db, convo, mode):
    """本文件存在的全部理由。三档任意一档丢了本轮，模型都在瞎答。"""
    messages, _ = await _build(
        db,
        convo["sid"],
        context_mode=mode,
        context_message_ids=convo["ids"][:2] if mode == "pick" else [],
    )
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"] == THIS_TURN
    assert messages[0]["role"] == "system"


async def test_none_sends_exactly_one_user_message(db, convo):
    """P0 回归钉：坏实现会送出**零条** user 消息（只有 system）。"""
    messages, _ = await _build(db, convo["sid"], context_mode="none")

    assert [m["role"] for m in messages] == ["system", "user"]
    assert _users(messages) == [THIS_TURN]
    body = "\n".join(m["content"] for m in messages)
    assert "第1轮" not in body and "第3轮" not in body


# --------------------------------------------------------------------------
# ③ pick 档
# --------------------------------------------------------------------------


async def test_pick_takes_only_the_checked_pair(db, convo):
    messages, _ = await _build(
        db,
        convo["sid"],
        context_mode="pick",
        context_message_ids=convo["ids"][2:4],  # 只勾第 2 轮
    )
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert "第2轮问：最大回撤" in messages[1]["content"]
    assert "第2轮答" in messages[2]["content"]
    body = "\n".join(m["content"] for m in messages)
    assert "第1轮" not in body and "第3轮" not in body


async def test_pick_has_no_limit_and_keeps_every_checked_message(db, owner):
    """前端消息列表是全量的，用户能勾第 1 轮，也能一次勾很多条。

    沿用 auto 那条的 ``limit(20)`` 会静默丢掉一部分勾选——UI 显示"已选 32 条"、
    实际只带了 20 条，丢的是哪一头取决于排序方向，用户完全无从察觉。
    所以这里勾**跨越最早与最新**的 32 条，数量与两端内容一起断言。
    """
    convo = await _make_convo(
        db,
        owner,
        [("user", "第1轮问：基金估值口径"), ("assistant", "第1轮答：净值法")]
        + [("user" if i % 2 == 0 else "assistant", f"填充{i}") for i in range(30)],
    )

    picked = convo["ids"]  # 32 条，仍在 MAX_PICK 之内，不该有任何截断
    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=picked
    )
    assert len(_history_of(messages)) == len(picked), "勾选被静默丢弃"
    body = "\n".join(m["content"] for m in messages)
    assert "第1轮问：基金估值口径" in body, "最早的勾选被丢了"
    assert "填充29" in body, "最新的勾选被丢了"


async def test_pick_cannot_read_another_sessions_messages(db, convo, owner):
    """归属校验写在 where 里：传别人会话的 id 只能拿到空。

    骨架查询与终查各有一道 session 过滤。单删任一道都测不出来（另一道兜住了），
    一起删则本用例转红——冗余是有意的，别当死代码清理掉。
    """
    other = await _make_convo(db, owner, [("assistant", "别人的机密数据ABC")])

    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=other["ids"]
    )
    body = "\n".join(m["content"] for m in messages)
    assert "机密数据ABC" not in body
    assert [m["role"] for m in messages] == ["system", "user"]  # 只剩本轮


async def test_pick_pairs_a_lone_assistant_with_its_question(db, convo):
    """只勾 assistant 时补齐配对 user，否则模型看到自己连说两次话。"""
    messages, _ = await _build(
        db,
        convo["sid"],
        context_mode="pick",
        context_message_ids=[convo["ids"][1], convo["ids"][3]],  # 两条 assistant
    )
    roles = [m["role"] for m in messages]
    assert roles == ["system", "user", "assistant", "user", "assistant", "user"]
    # 补进来的是各自那轮的提问，不是随便一条
    assert "第1轮问" in messages[1]["content"]
    assert "第2轮问" in messages[3]["content"]


async def test_pick_never_duplicates_this_turn(db, convo):
    """本轮已落库，是本会话 role='user' 的最大 id；带进来就会拼重。"""
    messages, _ = await _build(
        db,
        convo["sid"],
        context_mode="pick",
        context_message_ids=[convo["current"], convo["ids"][0]],
    )
    assert _users(messages).count(THIS_TURN) == 1


async def test_pairing_never_resurrects_this_turn(db, convo):
    """配对补齐不得把被剔除的本轮又加回来。

    被勾的 assistant 紧跟在本轮之后时，它的"最近一条 user"就是本轮。首轮实现
    就栽在这里：本轮被拼了两遍。这里**故意**造了线上不存在的时序（本轮之后
    还有消息），因为"剔除本轮"必须是最终的，不能被后续步骤推翻。
    """
    late = await _add(db, convo["sid"], "assistant", "本轮之后的回答")
    await db.commit()

    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=[late]
    )
    assert _users(messages).count(THIS_TURN) == 1


async def test_pick_with_nothing_checked_behaves_like_none(db, convo):
    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=[]
    )
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[-1]["content"] == THIS_TURN


# --------------------------------------------------------------------------
# ④ 两道预算：截断必须说出来
# --------------------------------------------------------------------------


async def test_pick_caps_the_count_and_says_so(db, owner):
    convo = await _make_convo(
        db,
        owner,
        [
            ("user" if i % 2 == 0 else "assistant", f"多余{i}")
            for i in range(MAX_PICK + 10)
        ],
    )

    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=convo["ids"]
    )
    assert len(_history_of(messages)) <= MAX_PICK
    assert "已省略最早的" in messages[0]["content"], "静默截断会让用户以为都送到了"
    # 保留的是**最近**的：最早那几条被丢
    body = "\n".join(m["content"] for m in messages)
    assert "多余0" not in body and f"多余{MAX_PICK + 9}" in body


async def test_pick_caps_total_characters_and_says_so(db, owner):
    big = "x" * (MAX_PICK_CHARS // 3)
    convo = await _make_convo(
        db, owner, [("assistant", big + f"#{i}") for i in range(5)]
    )

    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=convo["ids"]
    )
    total = sum(len(m["content"]) for m in messages if m["role"] == "assistant")
    assert total <= MAX_PICK_CHARS
    assert "已省略最早的" in messages[0]["content"]
    assert _users(messages).count(THIS_TURN) == 1


async def test_no_truncation_note_when_everything_fits(db, convo):
    """没截断就不许出现那句提示——否则模型会平白无故告诉用户"内容不全"。"""
    messages, _ = await _build(
        db, convo["sid"], context_mode="pick", context_message_ids=convo["ids"][:2]
    )
    assert "已省略最早的" not in messages[0]["content"]
