"""AI 会话：生成搬到后台之后必须成立的几件事。

本轮改的是**生成归谁管**：以前生成写在 SSE 响应体里，客户端一断开就 `GeneratorExit`
→ 会话记 `aborted`。于是"切个菜单页/关标签页"等于掐断生成，而且前端一次只能维持
一条流，多个会话没法一起跑。现在生成是后台 run，HTTP 响应只是订阅者。

这里钉住的正是那些"看起来还能跑、其实已经退化"的点：
* 订阅者断开只退订 —— **不许**再取消生成（本轮核心诉求）；
* 中途接进来能补齐已产出的内容（不是从此刻开始只看新字）；
* 两个会话真能同时生成（用交叉信号迫使它们必须并发，否则测试会超时）；
* 同一个会话不许并排两条 —— 挡成 409，且不留下没人回答的用例消息；
* 「停止」是真的服务端动作，半截回复照样保留；
* 每条助手消息记得下"谁答的、答了多久"，没连上模型时 model 必须是 NULL；
* 回放缓冲触顶只截回放，不截生成（数据库仍是完整正文的唯一真相）；
* 进程重启造成的无主 processing 由启动清扫改判，且**不会**误伤在跑的 run。

用真文件 sqlite + 与生产同样的 WAL/busy_timeout pragma：这些用例会让两个会话
几乎同时收尾写库，默认 rollback journal + busy_timeout=0 下就是 `database is locked`。
测试环境跟生产用同一套 pragma，才能让这条前置条件真的被验到。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
import pytest_asyncio

import sys

import app.api.v1.ai.chat as _ai_chat_mod_import  # noqa: F401
ai_chat_mod = sys.modules["app.api.v1.ai.chat"]
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app import main as app_main
from app.api.v1 import ai
from app.core.exceptions import ConflictError, NotFoundError
from app.database import Base
from app.models.ai import ChatMessage, ChatSession
from app.models.system import User
from app.services import chat_runs


@pytest_asyncio.fixture
async def maker(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'chat.db').as_posix()}"
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
        finally:
            cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture(autouse=True)
def _clean_registry():
    chat_runs.reset_for_tests()
    yield
    chat_runs.reset_for_tests()


@pytest_asyncio.fixture
async def ids(maker, monkeypatch):
    """一个用户 + 两个空会话；并把全局 session 工厂指到测试库。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        user = User(username="tester", email="t@example.com", hashed_password="x")
        intruder = User(username="other", email="other@example.com", hashed_password="x")
        db.add_all([user, intruder])
        await db.flush()
        a = ChatSession(title="会话 A", user_id=user.id)
        b = ChatSession(title="会话 B", user_id=user.id)
        db.add_all([a, b])
        await db.flush()
        db.add_all(
            [
                ChatMessage(session_id=a.id, role="user", content="A 的问题"),
                ChatMessage(session_id=b.id, role="user", content="B 的问题"),
            ]
        )
        await db.commit()
        return {"user": user, "intruder": intruder, "a": a.id, "b": b.id}


# ---------------------------------------------------------------- 工具


def _texts(frames: list[str]) -> str:
    """把 SSE 原文里的 txt 帧拼回正文。"""
    out = []
    for chunk in frames:
        if not chunk.startswith("data: "):
            continue  # 心跳注释帧
        body = chunk[len("data: "):].strip()
        if body == "[DONE]":
            continue
        obj = json.loads(body)
        if "txt" in obj:
            out.append(obj["txt"])
    return "".join(out)


def _objs(frames: list[str]) -> list[dict]:
    out = []
    for chunk in frames:
        if not chunk.startswith("data: "):
            continue
        body = chunk[len("data: "):].strip()
        if body != "[DONE]":
            out.append(json.loads(body))
    return out


def _fake_llm(pieces: list[str], gate: asyncio.Event | None = None, *, ok: bool = True):
    """造一个假的流式模型：可选在第一块之后卡在 gate 上，便于制造"正在生成中"。"""

    async def stream(_db, _cfg, _messages, diag=None, *, fallback_on_all_failed=True):
        for index, piece in enumerate(pieces):
            if index == 1 and gate is not None:
                await gate.wait()
            if index == 0 and diag is not None and ok:
                diag.setdefault("attempts", []).append(
                    {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
                )
                diag["succeeded"] = "假配置"
                diag["model"] = "fake-model"
            yield piece

    return stream


def _run_stream(session_id: int, user_id: int, content: str = "问题"):
    return ai._stream_chat(
        session_id=session_id,
        cfg=None,
        payload=ai.ChatIn(session_id=session_id, content=content, stream=True),
        user_id=user_id,
    )


async def _collect(agen) -> list[str]:
    return [chunk async for chunk in agen]


async def _wait_frames(run: chat_runs.ChatRun, needle: str, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(needle in f for f in run.frames):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"等不到帧里出现 {needle!r}：{run.frames}")


async def _wait_status(maker, session_id: int, expected: str, timeout: float = 5.0):
    """等终态落库。终态可能由 finalize_generation_detached 派的独立任务写，只能轮询。"""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        async with maker() as check:
            session = await check.get(ChatSession, session_id)
            last = session.generation_status if session else None
            if last == expected:
                return session
        await asyncio.sleep(0.02)
    raise AssertionError(f"会话 {session_id} 的状态停在 {last!r}，等不到 {expected!r}")


async def _replies(maker, session_id: int) -> list[ChatMessage]:
    async with maker() as check:
        rows = await check.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
            .order_by(ChatMessage.id)
        )
        return list(rows.scalars().all())


# ---------------------------------------------------------------- 用例


@pytest.mark.asyncio
async def test_subscriber_disconnect_does_not_stop_generation(maker, ids, monkeypatch):
    """本轮的核心诉求：读到一半把连接关掉，生成必须照跑到底并完整落库。

    改之前这条必挂——响应体生成器被关闭时抛 GeneratorExit，_stream_chat 把会话
    记成 aborted，后面的字一个都不会产生。
    """
    gate = asyncio.Event()
    monkeypatch.setattr(
        ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["前半段。", "后半段。"], gate)
    )

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    agen = chat_runs.subscribe(ids["a"], 0)
    first = await agen.__anext__()  # 头帧（session_id）
    assert json.loads(first[len("data: "):])["session_id"] == ids["a"]
    await agen.aclose()  # ← 关掉标签页 / 切菜单页

    gate.set()
    await asyncio.wait_for(run.task, 5)

    assert run.status == "done"
    session = await _wait_status(maker, ids["a"], "completed")
    assert session.generation_error is None
    replies = await _replies(maker, ids["a"])
    assert len(replies) == 1
    # 断开之后才产生的"后半段"同样落了库 —— 这就是"离开页面也继续生成"
    assert replies[0].content == "前半段。后半段。"


@pytest.mark.asyncio
async def test_reattach_replays_everything_generated_so_far(maker, ids, monkeypatch):
    """中途接进来：先补齐已产出的内容，再跟随新增量，最后拿到诊断帧。"""
    gate = asyncio.Event()
    monkeypatch.setattr(
        ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["第一段。", "第二段。"], gate)
    )

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await _wait_frames(run, "第一段")

    collector = asyncio.create_task(_collect(chat_runs.subscribe(ids["a"], 0)))
    gate.set()
    frames = await asyncio.wait_for(collector, 5)

    assert _texts(frames) == "第一段。第二段。"  # 接进来之前那段也补上了
    assert frames[-1] == chat_runs.DONE_FRAME
    diag = next(o["diag"] for o in _objs(frames) if "diag" in o)
    assert diag["succeeded"] == "假配置" and diag["model"] == "fake-model"

    # from=n 只要增量：跳过头帧与第一段
    await asyncio.wait_for(run.task, 5)
    tail = await _collect(chat_runs.subscribe(ids["a"], 2))
    assert "第一段" not in _texts(tail) and "第二段" in _texts(tail)


@pytest.mark.asyncio
async def test_no_run_answers_immediately_instead_of_hanging(ids):
    """没有 run 时不许把连接吊着：立刻回 live=false，前端才能区分"没在跑"。"""
    frames = await asyncio.wait_for(_collect(chat_runs.subscribe(ids["a"], 0)), 2)
    assert _objs(frames) == [{"live": False, "session_id": ids["a"]}]
    assert frames[-1] == chat_runs.DONE_FRAME


@pytest.mark.asyncio
async def test_session_children_are_hidden_from_other_users(maker, ids):
    """会话列表按用户过滤，详情/消息/停止等子接口也必须复用同一规则。"""
    async with maker() as db:
        with pytest.raises(NotFoundError, match="会话不存在"):
            await ai.list_messages(ids["a"], ids["intruder"], db)
        with pytest.raises(NotFoundError, match="会话不存在"):
            await ai.stop_session_generation(ids["a"], ids["intruder"], db)


@pytest.mark.asyncio
async def test_malformed_message_meta_does_not_break_history(maker, ids):
    async with maker() as db:
        db.add(
            ChatMessage(
                session_id=ids["a"], role="assistant", content="历史回复", meta="{bad-json"
            )
        )
        await db.commit()
        result = await ai.list_messages(ids["a"], ids["user"], db)

    malformed = next(item for item in result["data"] if item["content"] == "历史回复")
    assert malformed["meta"] is None
    assert malformed["attachments"] == []


@pytest.mark.asyncio
async def test_two_sessions_generate_at_the_same_time(maker, ids, monkeypatch):
    """两个会话真并发。

    用交叉信号迫使并发：A 的第二块要等 B 开跑之后才出得来。串行实现（哪怕是
    "先跑完 A 再跑 B"）在这里会直接卡死超时，不会侥幸变绿。
    """
    b_started = asyncio.Event()

    async def stream_a(_db, _cfg, _messages, diag=None, *, fallback_on_all_failed=True):
        yield "A1"
        await asyncio.wait_for(b_started.wait(), 5)
        yield "A2"

    async def stream_b(_db, _cfg, _messages, diag=None, *, fallback_on_all_failed=True):
        yield "B1"
        b_started.set()
        yield "B2"

    calls = {"n": 0}

    def dispatch(db, cfg, messages, diag=None, *, fallback_on_all_failed=True):
        # 两个会话共用同一个被 patch 的入口，按调用顺序分派
        calls["n"] += 1
        picked = stream_a if calls["n"] == 1 else stream_b
        return picked(db, cfg, messages, diag, fallback_on_all_failed=fallback_on_all_failed)

    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", dispatch)

    run_a = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id, "A 的问题"))
    await _wait_frames(run_a, "A1")
    run_b = chat_runs.start_run(ids["b"], _run_stream(ids["b"], ids["user"].id, "B 的问题"))

    assert chat_runs.live_session_ids() == {ids["a"], ids["b"]}
    await asyncio.wait_for(asyncio.gather(run_a.task, run_b.task), 8)

    await _wait_status(maker, ids["a"], "completed")
    await _wait_status(maker, ids["b"], "completed")
    assert [m.content for m in await _replies(maker, ids["a"])] == ["A1A2"]
    assert [m.content for m in await _replies(maker, ids["b"])] == ["B1B2"]


@pytest.mark.asyncio
async def test_same_session_second_send_is_rejected_without_orphan_message(
    maker, ids, monkeypatch
):
    """同会话并排两条会把历史写乱：挡成 409，且不留下一条没人回答的提问。"""
    gate = asyncio.Event()
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["一", "二"], gate))

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await _wait_frames(run, "一")

    async with maker() as db:
        before = await db.scalar(
            select(ChatSession).where(ChatSession.id == ids["a"])
        )
        assert before is not None
        with pytest.raises(ConflictError) as err:
            await ai.chat(
                ai.ChatIn(session_id=ids["a"], content="再问一句", stream=True),
                current=ids["user"],
                db=db,
            )
    assert "正在生成中" in str(err.value.detail if hasattr(err.value, "detail") else err.value)

    async with maker() as check:
        users = await check.execute(
            select(ChatMessage).where(
                ChatMessage.session_id == ids["a"], ChatMessage.role == "user"
            )
        )
        # 只有 fixture 那一条；被拒的这一发没有在历史里留痕
        assert [m.content for m in users.scalars().all()] == ["A 的问题"]

    # 另一个会话不受影响：并发粒度是会话
    assert chat_runs.live_run(ids["b"]) is None
    gate.set()
    await asyncio.wait_for(run.task, 5)


@pytest.mark.asyncio
async def test_live_session_must_be_stopped_before_delete(maker, ids, monkeypatch):
    gate = asyncio.Event()
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["一", "二"], gate))
    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await _wait_frames(run, "一")

    async with maker() as db:
        with pytest.raises(ConflictError, match="先停止生成"):
            await ai.delete_session(ids["a"], ids["user"], db)

    gate.set()
    await asyncio.wait_for(run.task, 5)


@pytest.mark.asyncio
async def test_post_chat_stream_subscribes_and_records_model_and_duration(
    maker, ids, monkeypatch
):
    """走真接口：响应是订阅流，落库的助手消息带「谁答的 + 多久」。"""
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["结论：", "可控。"]))

    async with maker() as db:
        response = await ai.chat(
            ai.ChatIn(session_id=ids["a"], content="163417", stream=True),
            current=ids["user"],
            db=db,
        )
    assert response.media_type == "text/event-stream"
    # 响应头必须是共用的那份（no-transform / X-Accel-Buffering，见 test_sse_headers）
    assert response.headers["cache-control"].find("no-transform") >= 0
    frames = await asyncio.wait_for(_collect(response.body_iterator), 5)
    assert _texts(frames) == "结论：可控。"

    run = chat_runs.get_run(ids["a"])
    await asyncio.wait_for(run.task, 5)
    await _wait_status(maker, ids["a"], "completed")

    replies = await _replies(maker, ids["a"])
    assert replies[-1].model == "fake-model"
    assert replies[-1].provider == "openai"
    assert replies[-1].duration_ms is not None and replies[-1].duration_ms >= 0


@pytest.mark.asyncio
async def test_without_any_model_the_reply_keeps_duration_but_no_model_name(
    maker, ids, monkeypatch
):
    """一个配置都没连上时 model 必须是 NULL。

    写上"试过的那个模型名"等于给一次没调到模型的生成配张模型的凭证——正文其实是
    本地降级文案。耗时照记：用户问"卡了多久"时那是唯一有用的数字。
    """
    monkeypatch.setattr(
        ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["【本地降级模式】", "占位回答。"], ok=False)
    )

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await asyncio.wait_for(run.task, 5)

    replies = await _replies(maker, ids["a"])
    assert replies[-1].model is None
    assert replies[-1].provider is None
    assert replies[-1].duration_ms is not None


@pytest.mark.asyncio
async def test_stop_is_a_real_server_side_action_and_keeps_partial(maker, ids, monkeypatch):
    """停止：真取消后台任务，已产出的半截回复保留，状态记 aborted。"""
    never = asyncio.Event()
    monkeypatch.setattr(
        ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["半截。", "永远到不了"], never)
    )

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await _wait_frames(run, "半截")

    assert chat_runs.cancel(ids["a"]) is run
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run.task, 5)

    session = await _wait_status(maker, ids["a"], "aborted")
    assert "停止" in (session.generation_error or "")
    # 文案不再把一次主动停止说成网络问题
    assert "客户端断开连接" not in (session.generation_error or "")
    replies = await _replies(maker, ids["a"])
    assert [m.content for m in replies] == ["半截。"]
    assert replies[0].model == "fake-model"  # 半截回复也说得清是谁答的
    assert replies[0].duration_ms is not None
    # 订阅者能看到"被停止"这件事，不是莫名其妙断掉
    frames = await asyncio.wait_for(_collect(chat_runs.subscribe(ids["a"], 0)), 3)
    assert any(o.get("stopped") for o in _objs(frames))
    assert frames[-1] == chat_runs.DONE_FRAME


@pytest.mark.asyncio
async def test_buffer_cap_truncates_the_replay_not_the_generation(maker, ids, monkeypatch):
    """缓冲触顶只截回放：完整正文仍然落库（数据库是唯一真相）。"""
    monkeypatch.setattr(chat_runs, "MAX_BUFFERED_CHARS", 120)
    pieces = [f"第{i}块内容。" for i in range(40)]
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(pieces))

    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await asyncio.wait_for(run.task, 5)

    assert run.truncated is True
    assert any("实时回放已截断" in f for f in run.frames)
    replay = _texts(await _collect(chat_runs.subscribe(ids["a"], 0)))
    full = "".join(pieces)
    assert len(replay) < len(full)  # 回放确实短了

    replies = await _replies(maker, ids["a"])
    assert replies[-1].content == full  # 但正文一个字没少
    await _wait_status(maker, ids["a"], "completed")


@pytest.mark.asyncio
async def test_startup_sweep_reclassifies_orphans_but_spares_live_runs(
    maker, ids, monkeypatch
):
    """进程重启是"离开页面也继续生成"唯一不成立的场合，必须照实改判。

    同时钉住反面：本进程真在跑的 run 不许被清扫误伤——那会给一个正在进行中的生成
    盖上 failed 的假章。
    """
    async with maker() as db:
        for sid in (ids["a"], ids["b"]):
            session = await db.get(ChatSession, sid)
            ai._set_generation_state(session, "processing")
        await db.commit()

    gate = asyncio.Event()

    async def slow(_db, _cfg, _messages, diag=None, *, fallback_on_all_failed=True):
        yield "在跑"
        await asyncio.wait_for(gate.wait(), 5)

    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", slow)
    run = chat_runs.start_run(ids["b"], _run_stream(ids["b"], ids["user"].id))
    await _wait_frames(run, "在跑")

    await app_main._sweep_stuck_generations()

    async with maker() as check:
        orphan = await check.get(ChatSession, ids["a"])
        alive = await check.get(ChatSession, ids["b"])
    assert orphan.generation_status == "failed"
    assert "进程" in orphan.generation_error and "重启" in orphan.generation_error
    assert alive.generation_status == "processing"  # 在跑的没被动

    gate.set()
    await asyncio.wait_for(run.task, 5)


@pytest.mark.asyncio
async def test_finished_runs_are_pruned_after_ttl(ids, monkeypatch):
    """终态 run 留一会儿供切回来看尾巴，过了 TTL 必须清掉，别攒着占内存。"""
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["完"]))
    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await asyncio.wait_for(run.task, 5)

    assert chat_runs.get_run(ids["a"]) is run  # TTL 内还在
    chat_runs.prune(now=run.finished_at + chat_runs.FINISHED_TTL_SECONDS + 1)
    assert chat_runs.get_run(ids["a"]) is None
    # 清掉之后同一个会话可以再起新 run
    assert chat_runs.live_run(ids["a"]) is None


def _fake_nonstream(reply: str, gate: asyncio.Event | None = None, *, used: bool = True):
    """造一个假的**非流式**模型（对应 `_call_llm_failover`）：可选卡在 gate 上，
    便于在第一发还没收尾时制造\"正在生成中\"。返回 (reply, used_cfg)。"""

    async def failover(_db, _primary, _messages, diag=None):
        if gate is not None:
            await gate.wait()
        if diag is not None and used:
            diag.setdefault("attempts", []).append(
                {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
            )
            diag["succeeded"] = "假配置"
            diag["model"] = "fake-model"
        return reply, None

    return failover


@pytest.mark.asyncio
async def test_nonstream_same_session_second_send_is_rejected(maker, ids, monkeypatch):
    """非流式同样要独占会话：第一发还在跑时，第二发非流式必须挡成 409。

    改之前这条必挂——非流式从不注册 run，`live_run` 只挡得住流式 run，两发并排的
    非流式请求会双双越过 409、交错写同一会话的历史。收尾后槽要释放、能再发。
    """
    gate = asyncio.Event()
    monkeypatch.setattr(ai_chat_mod, "_call_llm_failover", _fake_nonstream("非流式回复", gate))

    async def first():
        async with maker() as db:
            return await ai.chat(
                ai.ChatIn(session_id=ids["a"], content="第一发", stream=False),
                current=ids["user"],
                db=db,
            )

    task = asyncio.create_task(first())
    # 等第一发占住会话槽：reserve 是同步的，但它前面还有 await（存消息/查配置），
    # 得让出事件循环让第一发跑到 reserve。
    deadline = time.monotonic() + 3.0
    while chat_runs.live_run(ids["a"]) is None:
        if time.monotonic() > deadline:
            task.cancel()
            raise AssertionError("第一发始终没占住会话槽")
        await asyncio.sleep(0.01)

    async with maker() as db:
        with pytest.raises(ConflictError) as err:
            await ai.chat(
                ai.ChatIn(session_id=ids["a"], content="第二发", stream=False),
                current=ids["user"],
                db=db,
            )
    assert "正在生成中" in str(getattr(err.value, "detail", err.value))

    # 被拒的第二发没在历史里留痕（没有\"第二发\"这条 user 消息）
    async with maker() as check:
        rows = await check.execute(
            select(ChatMessage).where(
                ChatMessage.session_id == ids["a"], ChatMessage.role == "user"
            )
        )
        contents = [m.content for m in rows.scalars().all()]
    assert "第二发" not in contents

    gate.set()
    result = await asyncio.wait_for(task, 5)
    assert result["data"]["reply"] == "非流式回复"
    # 收尾后槽必须释放，同一会话可以再发（否则此后永久 409）
    assert chat_runs.live_run(ids["a"]) is None


@pytest.mark.asyncio
async def test_stream_and_nonstream_share_one_lock(maker, ids, monkeypatch):
    """流式与非流式共用同一把会话锁：流式在跑时，同一会话发非流式也必须 409。"""
    gate = asyncio.Event()
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", _fake_llm(["一", "二"], gate))
    run = chat_runs.start_run(ids["a"], _run_stream(ids["a"], ids["user"].id))
    await _wait_frames(run, "一")

    async with maker() as db:
        with pytest.raises(ConflictError):
            await ai.chat(
                ai.ChatIn(session_id=ids["a"], content="插一发非流式", stream=False),
                current=ids["user"],
                db=db,
            )

    # 另一个会话不受影响：并发粒度仍是会话
    assert chat_runs.live_run(ids["b"]) is None
    gate.set()
    await asyncio.wait_for(run.task, 5)
