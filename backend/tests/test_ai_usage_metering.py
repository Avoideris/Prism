"""AI 调用计量（§1.12c）：把上游报的 token 用量采下来，并且**只采不编**。

在此之前 `chat_messages` 只有 `model` / `provider` / `duration_ms` —— 知道"谁答的、
花了多久"，但**答一次花了多少钱查不到**；全仓也从未读过 LLM 响应的 `usage` 字段
（唯一同名命中 `llm_configs.usage_query_enabled` 是另一件事，`builtins.py` 里的
`usage` 是技能参数的"调用写法"字符串）。

所有判据围绕一条纪律：**tokens 只在真连上、且上游确实报了 usage 时才有值**。
留 NULL 不是"没做"，而是"这一轮确实没有这个数字"；一旦按字数估算充数，这一列
就再也不能用来对账，而"对账"是它唯一的用途。

四组用例：
  1. 归一化 —— 两家字段名不同（OpenAI `prompt_tokens` vs Anthropic `input_tokens`）、
     Anthropic 不给 `total`、上游给了 `total` 就必须用上游的；
  2. 采集 —— 非流式 / 流式 × openai / anthropic，四条路径各自采到；
  3. 缺口可见 —— 连上了却没有数字时 `usage_note` 必须有值，不许退化成查不出来的裸 NULL；
  4. 计量不能把对话打死 —— 上游不认 `stream_options` 时降级重发，正文照常送达。
"""
from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.api.v1.ai.chat as _ai_chat_mod_import  # noqa: F401
ai_chat_mod = sys.modules["app.api.v1.ai.chat"]

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import ai
from app.api.v1.ai._shared import (
    USAGE_NOTE_SILENT,
    USAGE_NOTE_STREAM_UNSUPPORTED,
    _ANTHROPIC_DEFAULT_MAX_TOKENS,
    _CONTINUE_PROMPT,
    _as_token,
    _call_llm,
    _call_llm_failover,
    _call_llm_stream,
    _call_llm_stream_failover,
    _resolve_max_tokens,
    _normalize_usage,
    _rejects_stream_options,
    _reply_stats,
    _UpstreamHTTPError,
)
from app.database import Base
from app.models.ai import ChatMessage, ChatSession, LLMConfig
from app.models.system import User
from app.services import chat_runs


class _Cfg:
    """`_call_llm` / `_call_llm_stream` 只碰这几个字段，不必起真 ORM 对象。"""

    def __init__(
        self,
        provider: str = "custom",
        base_url: str = "https://gw.example.com/v1",
        max_tokens: int | None = None,
    ):
        self.provider = provider
        self.base_url = base_url
        self.api_key = "sk-test"
        self.model = "z-ai/glm-5.2"
        self.user_agent = None
        self.max_tokens = max_tokens


def _mock_async_client(monkeypatch, handler):
    """把 httpx.AsyncClient 换成挂了 MockTransport 的子类，不真出网。

    与 `test_upstream_error_surface.py` 同一套写法：`_shared` 里 `httpx` 是模块级
    导入，patch 全局 `httpx.AsyncClient` 就够。
    """
    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(
                *args, **{**kwargs, "transport": httpx.MockTransport(handler)}
            )

    monkeypatch.setattr(httpx, "AsyncClient", Spy)


def _sse(*events: dict) -> bytes:
    """把若干 JSON 事件拼成 SSE 响应体（末尾补 [DONE]）。"""
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
    return (body + "data: [DONE]\n\n").encode()


async def _collect(agen) -> list[str]:
    return [piece async for piece in agen]


# ==================== 组 1：归一化 ====================


def test_openai_usage_shape():
    assert _normalize_usage(
        {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    ) == {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}


def test_anthropic_usage_shape_derives_the_missing_total():
    """Anthropic 只报 input/output，**不给 total** —— 补出来，而不是让 total 空着。"""
    assert _normalize_usage({"input_tokens": 120, "output_tokens": 30}) == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }


def test_upstream_total_wins_over_the_sum():
    """上游给了 total 就用上游的：某些网关的 total 含缓存命中/思考 token，与两项之和不等。

    覆盖它等于篡改事实 —— 对账时两边永远差一截，而差额查不出来。
    """
    assert _normalize_usage(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99}
    )["total_tokens"] == 99


def test_partial_usage_keeps_the_missing_side_null():
    """只报了一半就只记一半 —— 另一侧留 NULL，不拿 0 冒充"没有输入 token"。"""
    assert _normalize_usage({"prompt_tokens": 10}) == {
        "prompt_tokens": 10,
        "completion_tokens": None,
        "total_tokens": 10,
    }


@pytest.mark.parametrize(
    "bad",
    [None, "x", [], 0, False],
)
def test_garbage_usage_envelope_is_treated_as_absent(bad):
    """整个 `usage` 不是字典就当没给（上游可能回 null / 字符串 / 数组）。"""
    assert _normalize_usage(bad) == {}


@pytest.mark.parametrize(
    "bad",
    ["15", 15.5, True, False, -1, None, "abc", [], {}],
)
def test_garbage_usage_value_is_treated_as_absent(bad):
    """**字段位**上的垃圾值：只认非负整数，其余当没给。

    上游报的 token 数一律当**不可信输入** —— `"15"` 这种真实发生过（网关把数字写成
    字符串）。放进去轻则 SQLite 静默存成 15、重则 MySQL 直接报错整轮对话失败。

    注意垃圾值必须放在**字段位**（`{"total_tokens": bad}`）而不是当成整个 `usage`：
    后者在 `isinstance(raw, dict)` 那一关就返回了，**根本走不到取值函数**，
    用例会全绿而实际什么都没测（本用例第一版就是这么写的，被变异 1 当场抓到）。
    """
    assert _normalize_usage({"total_tokens": bad}) == {}
    assert _normalize_usage({"prompt_tokens": bad}) == {}


def test_as_token_rejects_bool_and_negative_directly():
    """`True` 是 `int` 的子类 —— 不显式挡掉就会被当成"1 个 token"记进库里。"""
    assert _as_token(True) is None
    assert _as_token(False) is None
    assert _as_token(-1) is None
    assert _as_token(0) == 0  # 0 是合法值（例如空输入）


def test_integral_float_is_accepted():
    """`15.0` 是数字，不是噪声；`15.5` 才是（见上一条）。"""
    assert _as_token(15.0) == 15
    assert _as_token(15.5) is None


# ==================== 组 2：采集（四条路径） ====================


@pytest.mark.asyncio
async def test_nonstream_openai_records_usage(monkeypatch):
    def handler(_request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "答案。"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            },
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    reply = await _call_llm(_Cfg(), [{"role": "user", "content": "问"}], diag)

    assert reply == "答案。"
    assert diag["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }
    assert "usage_note" not in diag


@pytest.mark.asyncio
async def test_nonstream_anthropic_records_usage(monkeypatch):
    def handler(_request):
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "答案。"}],
                "usage": {"input_tokens": 120, "output_tokens": 30},
            },
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    reply = await _call_llm(_Cfg(provider="claude"), [{"role": "user", "content": "问"}], diag)

    assert reply == "答案。"
    assert diag["usage"]["total_tokens"] == 150


@pytest.mark.asyncio
async def test_nonstream_without_usage_records_a_note(monkeypatch):
    """连上了、上游没给 usage → 数字留空，但**必须留下原因**。"""

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "答案。"}}]})

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    await _call_llm(_Cfg(), [{"role": "user", "content": "问"}], diag)

    assert "usage" not in diag
    assert diag["usage_note"] == USAGE_NOTE_SILENT


@pytest.mark.asyncio
async def test_stream_openai_asks_for_usage_in_the_body(monkeypatch):
    """流式默认**不带** usage，必须自己索要：`stream_options.include_usage`。"""
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": "答案。"}}]},
                {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], diag))

    assert "".join(pieces) == "答案。"
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert diag["usage"] == {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}


@pytest.mark.asyncio
async def test_stream_openai_ignores_the_empty_choices_usage_chunk_as_text(monkeypatch):
    """收尾块 `choices` 为空 —— 不能被当成正文片段吐出去。"""

    def handler(_request):
        return httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": "答"}}]},
                {"choices": [], "usage": {"total_tokens": 9}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], {}))

    assert "".join(pieces) == "答"


@pytest.mark.asyncio
async def test_stream_anthropic_merges_message_start_and_delta(monkeypatch):
    """Anthropic 把 usage **分两处**报：输入侧在 message_start、输出侧在 message_delta。"""

    def handler(_request):
        return httpx.Response(
            200,
            content=_sse(
                {
                    "type": "message_start",
                    "message": {"usage": {"input_tokens": 120, "output_tokens": 1}},
                },
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "答案。"}},
                {"type": "message_delta", "usage": {"output_tokens": 30}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(
        _call_llm_stream(_Cfg(provider="claude"), [{"role": "user", "content": "问"}], diag)
    )

    assert "".join(pieces) == "答案。"
    assert diag["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }


@pytest.mark.asyncio
async def test_stream_anthropic_takes_the_last_cumulative_output_tokens(monkeypatch):
    """`message_delta.usage.output_tokens` 是**累计值**且可能发多次 —— 取最后一个。

    取第一个会把一次 3000 token 的回答记成 50，而且看起来完全正常。
    """

    def handler(_request):
        return httpx.Response(
            200,
            content=_sse(
                {"type": "message_start", "message": {"usage": {"input_tokens": 10}}},
                {"type": "message_delta", "usage": {"output_tokens": 50}},
                {"type": "message_delta", "usage": {"output_tokens": 3000}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    await _collect(
        _call_llm_stream(_Cfg(provider="claude"), [{"role": "user", "content": "问"}], diag)
    )

    assert diag["usage"]["completion_tokens"] == 3000


@pytest.mark.asyncio
async def test_stream_without_usage_records_a_note(monkeypatch):
    def handler(_request):
        return httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "答"}}]}))

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], diag))

    assert "usage" not in diag
    assert diag["usage_note"] == USAGE_NOTE_SILENT


# ==================== 组 3：缺口必须可见（`_reply_stats` 是不变量的落点） ====================


def test_reply_stats_carries_the_usage_through():
    diag = {
        "succeeded": "主配置",
        "model": "m",
        "attempts": [{"name": "主配置", "provider": "openai", "ok": True, "error": ""}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }
    stats = _reply_stats(diag, 42)

    assert stats["prompt_tokens"] == 1
    assert stats["completion_tokens"] == 2
    assert stats["total_tokens"] == 3
    assert stats["usage_note"] is None


def test_reply_stats_never_leaves_a_bare_null_when_connected():
    """**连上了就没理由没有 note。**

    真实路径：流到一半断了，`_record_usage` 根本没跑到 —— 那时 diag 里既没有
    usage 也没有 note。若放任它落库，`WHERE usage_note IS NOT NULL` 这句
    "查计量洞"的查询就永远查不到这一类，洞被一个查不出来的裸 NULL 盖住。

    不变量落在 `_reply_stats`（唯一来源）这里，而不是指望每个调用点自觉。
    """
    diag = {
        "succeeded": "主配置",
        "model": "m",
        "attempts": [{"name": "主配置", "provider": "openai", "ok": True, "error": ""}],
    }
    stats = _reply_stats(diag, 42)

    assert stats["prompt_tokens"] is None
    assert stats["usage_note"] == USAGE_NOTE_SILENT


def test_reply_stats_keeps_everything_empty_when_no_model_connected():
    """没连上模型时 tokens 必然空，那是**正常** —— 不写 note。

    写了会让上面那句"查计量洞"的查询全是噪声：绝大多数降级轮次都会命中。
    """
    diag = {"attempts": [{"name": "主配置", "provider": "openai", "ok": False, "error": "boom"}]}
    stats = _reply_stats(diag, 42)

    assert stats["model"] is None
    assert stats["prompt_tokens"] is None
    assert stats["usage_note"] is None


def test_reply_stats_drops_usage_when_the_model_did_not_answer():
    """diag 里有 usage 但没 `succeeded` = 这次调用没成功 —— 数字一律不带出去。

    与 model 同一条纪律：给一次没调成的生成配上"用量凭证"，比不记更糟
    （它会让对账把没花掉的钱算成花掉了）。
    """
    diag = {
        "attempts": [{"name": "主配置", "provider": "openai", "ok": False, "error": "boom"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }
    stats = _reply_stats(diag, 42)

    assert stats["prompt_tokens"] is None
    assert stats["total_tokens"] is None
    assert stats["usage_note"] is None


# ==================== 组 4：计量不能把对话打死 ====================


def test_rejects_stream_options_only_when_the_body_names_the_field():
    """只认"400 + 报文里点到这个字段名"。

    别的 400（模型名写错、余额不足、认证头不对）必须原样上抛 —— 借这条路把真错误
    吞成"重发一次再失败"，用户拿到的原因里会少掉第一次那条，而它往往才是真因。
    """
    assert _rejects_stream_options(
        _UpstreamHTTPError("上游返回 HTTP 400（https://gw）: unknown field stream_options", 400)
    )
    assert not _rejects_stream_options(
        _UpstreamHTTPError("上游返回 HTTP 400（https://gw）: model not found", 400)
    )
    assert not _rejects_stream_options(
        _UpstreamHTTPError("上游返回 HTTP 500（https://gw）: stream_options boom", 500)
    )


@pytest.mark.asyncio
async def test_stream_retries_without_stream_options_and_still_delivers_text(monkeypatch):
    """上游不认 `stream_options` → 去掉它重发，**正文照常送达**。

    这是本轮唯一一处"为了计量而多发一次请求"的地方，所以必须证明：退让的是计量，
    不是功能。用真机网关会回的那种报文（400 + unknown field）驱动。
    """
    bodies: list[dict] = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "stream_options" in body:
            return httpx.Response(400, json={"error": {"message": "unknown field stream_options"}})
        return httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "答案。"}}]}))

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], diag))

    assert "".join(pieces) == "答案。"
    assert len(bodies) == 2
    assert "stream_options" in bodies[0] and "stream_options" not in bodies[1]
    assert diag["usage_note"] == USAGE_NOTE_STREAM_UNSUPPORTED


@pytest.mark.asyncio
async def test_stream_does_not_retry_other_400s(monkeypatch):
    """模型名写错这类 400 **只发一次**，且原因原样出现在正文里。"""
    bodies: list[dict] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "model not found"}})

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], diag))

    assert len(bodies) == 1
    assert "model not found" in "".join(pieces)
    assert "usage_note" not in diag


@pytest.mark.asyncio
async def test_stream_does_not_retry_after_text_was_already_delivered(monkeypatch):
    """已吐过字的流不许重发，否则用户会看到重复正文。

    如实说明：`_stream_openai` 里的 `yielded` 闸目前**没有可达路径** —— 400 只可能
    来自响应头阶段的 `_raise_for_upstream`，那一刻一个 chunk 都还没 yield 出去。
    这条用例因此不驱动那条闸（驱动不了），而是钉住**可达的那一半**：首块正常之后
    流结束，不会再多发一次请求。那道闸是给"将来有人把校验挪到正文里"留的保险，
    属于**防御性改动、无对应变异**。
    """
    bodies: list[dict] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": "答"}}]},
                {"choices": [{"delta": {"content": "案。"}}]},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], {}))

    assert "".join(pieces) == "答案。"
    assert len(bodies) == 1


# ==================== 组 5：接线（落库 + 唯一来源守卫） ====================


@pytest_asyncio.fixture
async def maker(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'usage.db').as_posix()}"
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
    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        user = User(username="tester", email="t@example.com", hashed_password="x")
        db.add(user)
        await db.flush()
        session = ChatSession(title="计量会话", user_id=user.id)
        db.add(session)
        await db.flush()
        db.add(ChatMessage(session_id=session.id, role="user", content="问题"))
        await db.commit()
        return {"user_id": user.id, "session": session.id}


@pytest_asyncio.fixture
async def db(maker, ids):
    async with maker() as session:
        yield session


def _diag_for_fake(usage: dict | None):
    """造一个"连上了"的 diag；usage 为 None 时模拟上游没给数字。"""

    def _fill(diag):
        if diag is None:
            return
        diag.setdefault("attempts", []).append(
            {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
        )
        diag["succeeded"] = "假配置"
        diag["model"] = "fake-model"
        if usage is not None:
            diag["usage"] = usage

    return _fill


@pytest.mark.asyncio
async def test_nonstream_persists_the_tokens_end_to_end(maker, db, ids, monkeypatch):
    """接线：非流式跑完，token 三列真的落进了 `chat_messages`。

    单测 `_reply_stats` 全绿却没人调用它，是本仓最反复的失败模式（"声明已做但没接"）。
    所以这里走真 `chat()`：`_call_llm_failover` 的假实现只往 diag 里塞 usage，
    落库那一跳由产品代码自己完成。
    """
    fill = _diag_for_fake(
        {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    )

    async def fake_failover(_db, _cfg, _messages, diag=None):
        fill(diag)
        return "答案。", _Cfg()

    monkeypatch.setattr(ai_chat_mod, "_call_llm_failover", fake_failover)
    user = await db.scalar(select(User))

    await ai.chat(
        ai.ChatIn(session_id=ids["session"], content="问题", stream=False),
        current=user,
        db=db,
    )

    async with maker() as check:
        row = await check.scalar(
            select(ChatMessage).where(ChatMessage.role == "assistant")
        )
    assert row is not None
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (120, 30, 150)
    assert row.usage_note is None


@pytest.mark.asyncio
async def test_nonstream_persists_a_note_when_the_upstream_was_silent(maker, db, ids, monkeypatch):
    """上游没给数字时，落库的是"有洞"这件事本身，而不是三个 0。"""
    fill = _diag_for_fake(None)

    async def fake_failover(_db, _cfg, _messages, diag=None):
        fill(diag)
        return "答案。", _Cfg()

    monkeypatch.setattr(ai_chat_mod, "_call_llm_failover", fake_failover)
    user = await db.scalar(select(User))

    await ai.chat(
        ai.ChatIn(session_id=ids["session"], content="问题", stream=False),
        current=user,
        db=db,
    )

    async with maker() as check:
        row = await check.scalar(
            select(ChatMessage).where(ChatMessage.role == "assistant")
        )
    assert row.prompt_tokens is None
    assert row.total_tokens is None
    assert row.usage_note == USAGE_NOTE_SILENT


# ---- 真 failover：变异 11 暴露的覆盖缺口 ----
#
# 上面两条端到端用的是**假** `_call_llm_failover`（只往 diag 里塞 usage），于是产品代码里
# "真 failover 把 `succeeded` / `model` 填进 diag"这一跳**没有任何用例驱动** ——
# 把那段删掉（变异 11）测试仍 40 条全绿。这是**接线没人测**，不是"判据不敏感"；
# 而假实现填得再对，也证明不了真路径会填。下面三条打真 `_call_llm_failover`：
# 真 db 建 `LLMConfig` + MockTransport 假上游，不 mock 被测函数本身。


async def _add_cfg(maker, name, *, priority, model="glm-5.2", enabled=1):
    """往真库里塞一条可用配置，返回 id。

    `provider="custom"` 走 OpenAI 兼容分支（`requires_key=False`），所以配一条真能用的
    候选不需要额外绕。key 仍走唯一写入路径 `store_api_key` 加密落库 —— 测试里手写明文
    key 会被后来人照着抄进产品代码。
    """
    from app.services.llm_credentials import store_api_key

    async with maker() as other:
        cfg = LLMConfig(
            name=name,
            provider="custom",
            model=model,
            api_key=store_api_key("sk-test"),
            base_url="https://gw.example.com/v1",
            enabled=enabled,
            is_default=0,
            priority=priority,
        )
        other.add(cfg)
        await other.commit()
        return cfg.id


def _openai_reply(usage: dict | None = None, content: str = "答案。"):
    payload: dict = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    if usage is not None:
        payload["usage"] = usage
    return httpx.Response(200, json=payload)


@pytest.mark.asyncio
async def test_real_failover_fills_diag_for_the_nonstream_path(maker, db, monkeypatch):
    """真 `_call_llm_failover` 跑通一次，diag 里该有的四样都得有，且能一路接到落库。"""
    await _add_cfg(maker, "计量候选", priority=0)
    _mock_async_client(
        monkeypatch,
        lambda req: _openai_reply(
            usage={"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
        ),
    )

    diag: dict = {}
    reply, used = await _call_llm_failover(
        db, None, [{"role": "user", "content": "问题"}], diag
    )

    assert reply == "答案。"
    assert used is not None and used.name == "计量候选"
    assert diag["candidate_count"] == 1
    assert diag["succeeded"] == "计量候选"
    assert diag["model"] == "glm-5.2"
    assert diag["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "total_tokens": 150,
    }
    assert [
        {key: attempt[key] for key in ("name", "provider", "ok", "error")}
        for attempt in diag["attempts"]
    ] == [{"name": "计量候选", "provider": "custom", "ok": True, "error": ""}]

    # 真 diag → 唯一来源 → 要落库的那几个值，全程没有一处手写
    stats = _reply_stats(diag, 12)
    assert (stats["prompt_tokens"], stats["completion_tokens"], stats["total_tokens"]) == (
        120,
        30,
        150,
    )
    assert stats["usage_note"] is None
    assert stats["model"] == "glm-5.2"
    assert stats["provider"] == "custom"


@pytest.mark.asyncio
async def test_real_failover_names_the_candidate_that_actually_answered(maker, db, monkeypatch):
    """第一个候选 500、第二个成功：`succeeded` 必须点名**第二个**。

    写死"列表里的第一个"或"最后一个"都会在这条红 —— `succeeded` 的含义是"谁答的"，
    不是"谁排在前面"。它同时是 `provider` 的来源（`_succeeded_provider` 按名字回查），
    点错人会让 token 数挂到一个没出过网的供应商名下。
    """
    await _add_cfg(maker, "先试的", priority=0, model="bad-model")
    await _add_cfg(maker, "后补的", priority=1, model="good-model")

    def handler(req: httpx.Request):
        if json.loads(req.content)["model"] == "bad-model":
            return httpx.Response(500, json={"error": {"message": "上游炸了"}})
        return _openai_reply(
            usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
        )

    _mock_async_client(monkeypatch, handler)

    diag: dict = {}
    reply, used = await _call_llm_failover(
        db, None, [{"role": "user", "content": "问题"}], diag
    )

    assert reply == "答案。"
    assert used is not None and used.name == "后补的"
    assert diag["candidate_count"] == 2
    assert diag["succeeded"] == "后补的"
    assert diag["model"] == "good-model"
    assert [a["ok"] for a in diag["attempts"]] == [False, True]
    assert _reply_stats(diag, 12)["total_tokens"] == 3


@pytest.mark.asyncio
async def test_real_failover_leaves_succeeded_unset_when_all_fail(maker, db, monkeypatch):
    """全部候选挂掉：**不许**留下 `succeeded`，否则降级文案会被当成"连上了"。

    后果很具体：`succeeded` 一被误填，`_reply_stats` 就会因为"连上了却没有 usage"补一条
    `USAGE_NOTE_SILENT`（语义是"连上了但上游没给数字"），于是
    `WHERE usage_note IS NOT NULL` 这句"查计量洞"的查询里混进一堆**根本没连上**的行，
    真正的洞反而被淹没。
    """
    await _add_cfg(maker, "唯一候选", priority=0)
    _mock_async_client(
        monkeypatch, lambda req: httpx.Response(500, json={"error": {"message": "炸"}})
    )

    diag: dict = {}
    reply, used = await _call_llm_failover(
        db, None, [{"role": "user", "content": "问题"}], diag
    )

    assert used is None
    assert reply.startswith("【本地降级模式】已配置的大模型都没能连上")
    assert "succeeded" not in diag
    assert "usage" not in diag

    stats = _reply_stats(diag, 12)
    assert stats["total_tokens"] is None
    assert stats["model"] is None
    assert stats["usage_note"] is None, "没连上不是『计量有洞』，不该留 note"


@pytest.mark.asyncio
async def test_real_stream_failover_clears_the_note_left_by_an_empty_candidate(
    maker, db, monkeypatch
):
    """候选 A 空流留下『有洞』note → 候选 B 成功拿到 usage：note 必须被抹掉。

    这条钉的是 `_record_usage` 里 `diag.pop("usage_note", None)` 的**可达路径**：
    同一个 diag 会跟着 `_call_llm_stream_failover` 走遍所有候选，A 留下的 note 不清，
    就会出现"有 token 数、却还标着『上游未返回 usage』"的自相矛盾行 ——
    而 `WHERE usage_note IS NOT NULL` 正是排查计量洞的那句查询，会被它带偏。

    为什么 A 会留下 note：空流（只有 `[DONE]`）正常结束却一个 usage 都没见到，
    `_stream_openai` 就按"计量有洞"标注，然后 `__anext__` 抛 `StopAsyncIteration`
    → failover 记 `未返回任何内容` 转下一个候选。
    """
    await _add_cfg(maker, "空流的", priority=0, model="empty-model")
    await _add_cfg(maker, "有内容的", priority=1, model="good-model")

    def handler(req: httpx.Request):
        sse = {"content-type": "text/event-stream"}
        if json.loads(req.content)["model"] == "empty-model":
            return httpx.Response(200, content=b"data: [DONE]\n\n", headers=sse)
        return httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": "答案。"}}]},
                {
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 4,
                        "completion_tokens": 1,
                        "total_tokens": 5,
                    },
                },
            ),
            headers=sse,
        )

    _mock_async_client(monkeypatch, handler)

    diag: dict = {}
    pieces = await _collect(
        _call_llm_stream_failover(
            db, None, [{"role": "user", "content": "问题"}], diag
        )
    )

    assert "".join(pieces) == "答案。"
    assert diag["succeeded"] == "有内容的"
    assert diag["usage"]["total_tokens"] == 5
    assert [a["ok"] for a in diag["attempts"]] == [False, True]
    assert "usage_note" not in diag, "上一个候选留下的 note 没被清掉"

    stats = _reply_stats(diag, 12)
    assert stats["total_tokens"] == 5
    assert stats["usage_note"] is None, "有 token 数却还标着『上游未返回 usage』"


@pytest.mark.asyncio
async def test_stream_persists_the_tokens_end_to_end(maker, ids, monkeypatch):
    """接线：流式那条路（`_stream_chat`）同样把 token 落库。

    流式是本仓的主路径（前端 `body: {stream: true}`），所以它必须单独钉一遍 ——
    只测非流式会漏掉"两条路各写各的"这个老毛病。
    """
    fill = _diag_for_fake(
        {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
    )

    async def fake_stream(_db, _cfg, _messages, diag=None, *, fallback_on_all_failed=True):
        fill(diag)
        yield "答案。"

    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", fake_stream)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    run = ai._stream_chat(
        session_id=ids["session"],
        cfg=None,
        payload=ai.ChatIn(session_id=ids["session"], content="问题", stream=True),
        user_id=ids["user_id"],
    )
    await _collect(run)

    deadline = asyncio.get_running_loop().time() + 3.0
    row = None
    while asyncio.get_running_loop().time() < deadline:
        async with maker() as check:
            row = await check.scalar(
                select(ChatMessage).where(ChatMessage.role == "assistant")
            )
        if row is not None:
            break
        await asyncio.sleep(0.02)

    assert row is not None, "流式跑完却没落助手消息"
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens) == (7, 2, 9)
    assert row.usage_note is None


def test_chat_does_not_recompute_the_stats_itself():
    """唯一来源守卫：`chat.py` 不许再自己判断"谁答的"。

    本轮收口前非流式那条路是手写 `model=used_cfg.model if used_cfg else None` 的 ——
    与流式的 `_reply_stats` 是同一决定的第二份实现。第二份实现漏掉 token 三列
    只是时间问题（这次就是它漏的），所以钉住：一旦有人再抄一份，这条红。
    """
    import re
    from pathlib import Path

    source = Path(ai_chat_mod.__file__).read_text(encoding="utf-8")
    # 只认"把 used_cfg 的属性直接当列值写"的形态；注释里提到 cfg.model 不算。
    assert not re.search(r"model\s*=\s*used_cfg\.", source), (
        "chat.py 又出现手写的 model=used_cfg.… —— 统计口径必须走 _reply_stats"
    )
    assert not re.search(r"provider\s*=\s*used_cfg\.", source)
    assert "**_reply_stats(" in source


# ==================== 组 5：max_tokens 调用体 ====================


def test_resolve_max_tokens_treats_garbage_as_unset():
    """非法值当未配置：bool 是 int 子类，必须挡掉，否则 True 会变成 1。"""
    assert _resolve_max_tokens(_Cfg()) is None
    assert _resolve_max_tokens(_Cfg(max_tokens=0)) is None
    assert _resolve_max_tokens(_Cfg(max_tokens=-1)) is None
    assert _resolve_max_tokens(_Cfg(max_tokens=True)) is None  # type: ignore[arg-type]
    assert _resolve_max_tokens(_Cfg(max_tokens=8192)) == 8192


@pytest.mark.asyncio
async def test_anthropic_unset_max_tokens_falls_back_to_2048(monkeypatch):
    """Anthropic 协议必填 max_tokens；未配置时保持历史默认 2048，不抬高。"""
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": "答案。"}]},
        )

    _mock_async_client(monkeypatch, handler)
    await _call_llm(_Cfg(provider="claude"), [{"role": "user", "content": "问"}])

    assert seen[0]["max_tokens"] == _ANTHROPIC_DEFAULT_MAX_TOKENS


@pytest.mark.asyncio
async def test_anthropic_uses_configured_max_tokens(monkeypatch):
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": "答案。"}]},
        )

    _mock_async_client(monkeypatch, handler)
    await _call_llm(
        _Cfg(provider="claude", max_tokens=8192),
        [{"role": "user", "content": "问"}],
    )

    assert seen[0]["max_tokens"] == 8192


@pytest.mark.asyncio
async def test_anthropic_stream_uses_configured_or_2048(monkeypatch):
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_sse(
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "答"}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    await _collect(_call_llm_stream(_Cfg(provider="claude"), [{"role": "user", "content": "问"}], {}))
    await _collect(
        _call_llm_stream(
            _Cfg(provider="claude", max_tokens=16384),
            [{"role": "user", "content": "问"}],
            {},
        )
    )

    assert seen[0]["max_tokens"] == _ANTHROPIC_DEFAULT_MAX_TOKENS
    assert seen[1]["max_tokens"] == 16384


@pytest.mark.asyncio
async def test_openai_omits_max_tokens_when_unset(monkeypatch):
    """OpenAI 兼容路径未配置时不传该字段，沿用网关默认。"""
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "答案。"}}]})

    _mock_async_client(monkeypatch, handler)
    await _call_llm(_Cfg(), [{"role": "user", "content": "问"}])

    assert "max_tokens" not in seen[0]


@pytest.mark.asyncio
async def test_openai_includes_max_tokens_when_set(monkeypatch):
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "答案。"}}]})

    _mock_async_client(monkeypatch, handler)
    await _call_llm(_Cfg(max_tokens=8192), [{"role": "user", "content": "问"}])

    assert seen[0]["max_tokens"] == 8192


@pytest.mark.asyncio
async def test_openai_stream_includes_max_tokens_only_when_set(monkeypatch):
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "答"}}]}))

    _mock_async_client(monkeypatch, handler)
    await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], {}))
    await _collect(_call_llm_stream(_Cfg(max_tokens=16384), [{"role": "user", "content": "问"}], {}))

    assert "max_tokens" not in seen[0]
    assert seen[1]["max_tokens"] == 16384


# ==================== 组 6：触顶续写 ====================


@pytest.mark.asyncio
async def test_nonstream_openai_continues_on_length_and_sums_usage(monkeypatch):
    """OpenAI `finish_reason=length` 后续写一轮，正文拼接、completion_tokens 相加。"""
    seen: list[dict] = []
    n = {"i": 0}

    def handler(request):
        seen.append(json.loads(request.content))
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "用例1\\n用例2"}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "\\n用例3"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45},
            },
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    reply = await _call_llm(_Cfg(), [{"role": "user", "content": "输出100条"}], diag)

    assert reply == "用例1\\n用例2\\n用例3"
    assert len(seen) == 2
    assert seen[1]["messages"][-1]["content"] == _CONTINUE_PROMPT
    assert seen[1]["messages"][-2]["content"] == "用例1\\n用例2"
    dumped = json.dumps(seen, ensure_ascii=False)
    assert "sk-test" not in dumped
    assert diag["usage"] == {
        "prompt_tokens": 50,
        "completion_tokens": 25,
        "total_tokens": 75,
    }



@pytest.mark.asyncio
async def test_nonstream_anthropic_continues_on_max_tokens(monkeypatch):
    seen: list[dict] = []
    n = {"i": 0}

    def handler(request):
        seen.append(json.loads(request.content))
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "前半"}],
                    "stop_reason": "max_tokens",
                    "usage": {"input_tokens": 8, "output_tokens": 12},
                },
            )
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "后半"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 20, "output_tokens": 4},
            },
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    reply = await _call_llm(
        _Cfg(provider="claude"), [{"role": "user", "content": "问"}], diag
    )

    assert reply == "前半后半"
    assert len(seen) == 2
    assert seen[0]["max_tokens"] == _ANTHROPIC_DEFAULT_MAX_TOKENS
    assert seen[1]["messages"][-1]["content"] == _CONTINUE_PROMPT
    assert diag["usage"]["completion_tokens"] == 16
    assert diag["usage"]["prompt_tokens"] == 28



@pytest.mark.asyncio
async def test_stream_openai_continues_on_length_and_sums_usage(monkeypatch):
    seen: list[dict] = []
    n = {"i": 0}

    def handler(request):
        seen.append(json.loads(request.content))
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(
                200,
                content=_sse(
                    {"choices": [{"delta": {"content": "用例1"}}]},
                    {"choices": [{"delta": {}, "finish_reason": "length"}]},
                    {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}},
                ),
            )
        return httpx.Response(
            200,
            content=_sse(
                {"choices": [{"delta": {"content": "用例2"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45}},
            ),
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(_call_llm_stream(_Cfg(), [{"role": "user", "content": "问"}], diag))

    assert "".join(pieces) == "用例1用例2"
    assert len(seen) == 2
    assert seen[1]["messages"][-1]["content"] == _CONTINUE_PROMPT
    dumped = json.dumps(seen, ensure_ascii=False)
    assert "sk-test" not in dumped
    assert "Authorization" not in dumped
    assert diag["usage"] == {
        "prompt_tokens": 50,
        "completion_tokens": 25,
        "total_tokens": 75,
    }



@pytest.mark.asyncio
async def test_stream_anthropic_continues_on_max_tokens(monkeypatch):
    n = {"i": 0}

    def handler(_request):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(
                200,
                content=_sse(
                    {
                        "type": "message_start",
                        "message": {"usage": {"input_tokens": 8}},
                    },
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "前半"}},
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "max_tokens"},
                        "usage": {"output_tokens": 12},
                    },
                ),
            )
        return httpx.Response(
            200,
            content=_sse(
                {
                    "type": "message_start",
                    "message": {"usage": {"input_tokens": 20}},
                },
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "后半"}},
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": 4},
                },
            ),
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(
        _call_llm_stream(_Cfg(provider="claude"), [{"role": "user", "content": "问"}], diag)
    )

    assert "".join(pieces) == "前半后半"
    assert n["i"] == 2
    assert diag["usage"]["completion_tokens"] == 16
    assert diag["usage"]["prompt_tokens"] == 28



@pytest.mark.asyncio
async def test_nonstream_empty_truncated_round_does_not_continue(monkeypatch):
    n = {"i": 0}

    def handler(_request):
        n["i"] += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3},
            },
        )

    _mock_async_client(monkeypatch, handler)
    reply = await _call_llm(_Cfg(), [{"role": "user", "content": "问"}])

    assert reply == ""
    assert n["i"] == 1



def test_large_list_instruction_kicks_in_at_forty():
    assert ai_chat_mod._large_list_instruction("输出20条用例") == ""
    assert ai_chat_mod._large_list_instruction("输出39条") == ""
    assert ai_chat_mod._large_list_instruction("请输出40条测试用例") == ai_chat_mod._BATCH_HINT
    assert ai_chat_mod._large_list_instruction("帮我生成1000条") == ai_chat_mod._BATCH_HINT

@pytest.mark.asyncio
async def test_stream_failover_does_not_attribute_failed_candidate_usage_to_successful_candidate(
    maker, db, monkeypatch
):
    """An output-less candidate's usage must not be charged to a later answer."""
    await _add_cfg(maker, "有用量但无正文", priority=0, model="usage-only-model")
    await _add_cfg(maker, "有正文但无用量", priority=1, model="text-only-model")

    def handler(req: httpx.Request):
        sse = {"content-type": "text/event-stream"}
        model = json.loads(req.content)["model"]
        if model == "usage-only-model":
            return httpx.Response(
                200,
                content=_sse({"choices": [], "usage": {
                    "prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105,
                }}),
                headers=sse,
            )
        return httpx.Response(
            200,
            content=_sse({"choices": [{"delta": {"content": "最终答案。"}}]}),
            headers=sse,
        )

    _mock_async_client(monkeypatch, handler)
    diag: dict = {}
    pieces = await _collect(
        _call_llm_stream_failover(db, None, [{"role": "user", "content": "问题"}], diag)
    )

    assert "".join(pieces) == "最终答案。"
    assert diag["succeeded"] == "有正文但无用量"
    assert "usage" not in diag
    assert diag["usage_note"] == USAGE_NOTE_SILENT
    assert [attempt["ok"] for attempt in diag["attempts"]] == [False, True]
    stats = _reply_stats(diag, 12)
    assert stats["total_tokens"] is None
    assert stats["usage_note"] == USAGE_NOTE_SILENT

