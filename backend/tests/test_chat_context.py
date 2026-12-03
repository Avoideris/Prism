"""对话上下文组装：技能命中的那一轮，知识库/附件/历史一样都不能少。

这是本轮修掉的偏移的回归钉。原来的 `chat()` 在"命中可执行技能"时**提前 return**，
而附件清单注入、知识库检索注入的代码都写在那个 return 之后——结构上永远到不了。
界面上「技能 / 知识库 / 附件」三个引用是平级的三个按钮，一旦技能命中，后两个静默失效，
用户完全看不出来（AI 还会照常回答，只是没用上你给的资料）。

坏实现在只测"有没有回答"的用例下全绿，所以这里直接断言**送进模型的 messages 里
到底有什么**：技能原始输出、知识库命中片段、附件清单、历史，四样都要在。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio

import sys

import app.api.v1.ai.chat as _ai_chat_mod_import  # noqa: F401
ai_chat_mod = sys.modules["app.api.v1.ai.chat"]
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import ai
from app.api.v1.ai import _build_chat_messages, _clip_middle
from app.config import settings
from app.database import Base
from app.models.ai import ChatMessage, ChatSession, KBChunk, KBDocument, KnowledgeBase
from app.models.system import User
from app.services.embedding import embed_text


class _FileRef:
    """替身：只需要 name/content_type/size/url 四个属性（对齐 UploadedFileRef）。"""

    def __init__(self, name: str, content_type: str, size: int, url: str):
        self.name = name
        self.content_type = content_type
        self.size = size
        self.url = url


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
async def fixture_ids(db):
    """一个会话（含两条历史）+ 一个装了三段内容的知识库。"""
    user = User(username="tester", email="tester@example.com", hashed_password="x")
    db.add(user)
    await db.flush()
    session = ChatSession(title="取证会话", user_id=user.id)
    db.add(session)
    await db.flush()
    db.add_all(
        [
            ChatMessage(session_id=session.id, role="user", content="上一轮问的是估值口径"),
            ChatMessage(session_id=session.id, role="assistant", content="上一轮答的是净值法"),
            ChatMessage(session_id=session.id, role="user", content="163417"),
        ]
    )
    kb = KnowledgeBase(name="基金研究规范", embedding_model="local-hash")
    db.add(kb)
    await db.flush()
    doc = KBDocument(kb_id=kb.id, filename="规范.md", file_path="/tmp/规范.md", status="done")
    db.add(doc)
    await db.flush()
    texts = [
        "基金经理任期回报需按季度年化后再比较",
        "最大回撤统计口径以复权净值为准",
        "无关内容：接口鉴权用 Bearer Token",
    ]
    for seq, text in enumerate(texts):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=text,
                embedding=json.dumps(embed_text(text, model="local-hash")),
            )
        )
    await db.commit()
    return session.id, kb.id


@pytest.mark.asyncio
async def test_skill_turn_still_carries_kb_attachments_and_history(db, fixture_ids):
    session_id, kb_id = fixture_ids
    skill_output = "已识别技能 fund-manager-alpha，开始执行：163417\n报告已生成：fund-163417.html"

    messages, _ = await _build_chat_messages(
        db,
        session_id,
        content="最大回撤口径",
        ref_skills=["fund-manager-alpha"],
        files=[_FileRef("持仓.xlsx", "application/vnd.ms-excel", 2048, "/uploads/x.xlsx")],
        ref_kbs=[kb_id],
        top_k=2,
        skill_output=skill_output,
    )

    system = messages[0]["content"]
    assert messages[0]["role"] == "system"
    # ① 技能原始输出进了上下文，并附带"别复述、请收口"的指令
    assert "【技能运行输出】" in system and "报告已生成" in system
    assert "解读收口" in system
    # ② 知识库真检索并命中了相关片段（无关那条排在后面，top_k=2 也可能带进来，
    #    所以只断言相关片段在、且检索确实发生了）
    assert "最大回撤统计口径以复权净值为准" in system
    assert "【知识库检索命中】" in system  # 阶段二：命中块头按名称呈现
    # ③ 附件清单在
    assert "持仓.xlsx" in system and "/uploads/x.xlsx" in system
    # ④ 历史在（system 之后按时间正序）
    assert [m["content"] for m in messages[1:]] == [
        "上一轮问的是估值口径",
        "上一轮答的是净值法",
        "163417",
    ]


@pytest.mark.asyncio
async def test_unmatched_skill_reference_is_explained_to_the_model(db, fixture_ids):
    """引用了可执行技能但输入不符：上下文里必须写清需要什么输入，别让技能静默失效。"""
    session_id, _ = fixture_ids
    messages, _ = await _build_chat_messages(
        db,
        session_id,
        content="帮我看看这只基金",
        ref_skills=["fund-manager-alpha"],
        files=[],
        ref_kbs=[],
        top_k=5,
        skill_hints=(("fund-manager-alpha", "6 位基金代码，例如 163417"),),
    )
    system = messages[0]["content"]
    assert "技能未被执行" in system
    assert "6 位基金代码" in system


@pytest.mark.asyncio
async def test_missing_kb_reports_the_failure_instead_of_pretending(db, fixture_ids):
    session_id, _ = fixture_ids
    messages, _ = await _build_chat_messages(
        db,
        session_id,
        content="随便问",
        ref_skills=[],
        files=[],
        ref_kbs=[99999],
        top_k=5,
    )
    assert "检索失败" in messages[0]["content"]


def test_clip_middle_keeps_both_ends():
    """技能输出可能夹着几百行 pip 日志；掐中间是因为结论行在末尾。"""
    text = "开头" * 50 + "中段" * 500 + "结尾产物已生成"
    out = _clip_middle(text, 200)
    assert out.startswith("开头开头")
    assert out.endswith("结尾产物已生成")
    assert "中间省略" in out
    assert len(out) < len(text)
    assert _clip_middle("短的", 200) == "短的"


# ==================== 统一流式生成器：技能前奏 → 模型收口 ====================


def _frames(raw: list[str]) -> list[dict | str]:
    """把 SSE 原文切成帧：JSON 帧解析成 dict，[DONE] 原样留着。"""
    out: list[dict | str] = []
    for chunk in raw:
        body = chunk[len("data: "):].strip()
        out.append("[DONE]" if body == "[DONE]" else json.loads(body))
    return out


async def _fake_skill_run(_db, _skill_id, _content, _session_id):
    yield "已识别技能 fund-manager-alpha，开始执行：163417"
    yield "报告已生成并存入 Skills 产物库：fund-163417.html"


@pytest.mark.asyncio
async def test_skill_turn_streams_then_hands_everything_to_the_model(
    db, maker, fixture_ids, monkeypatch
):
    """技能轮次：先实时流技能输出，再让模型收口，最后必须补一帧 diag。

    修之前技能走的是独立生成器：不发 diag（前端只能挂着上一轮的"实际使用 xxx"，
    等于给一次没调模型的生成配了张模型的凭证），头帧却照报 cfg.model。
    """
    session_id, kb_id = fixture_ids
    captured: dict = {}

    async def fake_stream(_db, _cfg, messages, diag=None, *, fallback_on_all_failed=True):
        captured["messages"] = messages
        captured["fallback"] = fallback_on_all_failed
        if diag is not None:
            diag.setdefault("attempts", []).append(
                {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
            )
            diag["succeeded"] = "假配置"
            diag["model"] = "fake-model"
        yield "结论："
        yield "该基金回撤可控。"

    monkeypatch.setattr(ai_chat_mod, "execute_skill", _fake_skill_run)
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", fake_stream)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    payload = ai.ChatIn(
        session_id=session_id,
        content="163417 最大回撤口径",
        ref_skills=["fund-manager-alpha"],
        ref_kbs=[kb_id],
        files=[ai.UploadedFileRef(name="持仓.xlsx", url="/uploads/x.xlsx", size=2048)],
        top_k=2,
        stream=True,
    )
    frames = _frames(
        [
            chunk
            async for chunk in ai._stream_chat(
                session_id=session_id,
                cfg=None,
                user_id=await db.scalar(select(User.id).where(User.username == "tester")),
                payload=payload,
                skill_id=7,
                skill_name="fund-manager-alpha",
            )
        ]
    )

    assert frames[0]["session_id"] == session_id
    assert frames[-1] == "[DONE]"
    text = "".join(f["txt"] for f in frames if isinstance(f, dict) and "txt" in f)
    # 技能输出与模型收口都在同一条流里，顺序不能反
    assert text.index("报告已生成") < text.index("该基金回撤可控")

    # 送给模型的上下文里四样齐全
    system = captured["messages"][0]["content"]
    assert "【技能运行输出】" in system and "报告已生成" in system
    assert "最大回撤统计口径以复权净值为准" in system  # 知识库真检索
    assert "持仓.xlsx" in system  # 附件清单
    assert captured["messages"][-1]["content"] == "163417"  # 历史
    assert captured["fallback"] is False  # 技能轮次不许吐降级文案

    diag = frames[-2]["diag"]
    assert diag["succeeded"] == "假配置" and diag["model"] == "fake-model"
    assert diag["skill"] == "fund-manager-alpha"
    assert diag["skill_chars"] > 0

    # 落库：只新增一条助手消息，内含技能输出 + 模型收口；会话终态 completed
    async with maker() as check:
        rows = await check.execute(
            select(ChatMessage).where(
                ChatMessage.session_id == session_id, ChatMessage.role == "assistant"
            )
        )
        replies = [m.content for m in rows.scalars().all()]
        assert len(replies) == 2  # fixture 里那条历史 + 本轮这条
        assert "报告已生成" in replies[-1] and "该基金回撤可控" in replies[-1]
        session = await check.get(ChatSession, session_id)
        assert session.generation_status == "completed"


@pytest.mark.asyncio
async def test_skill_output_is_never_covered_by_the_local_fallback_text(
    db, maker, fixture_ids, monkeypatch
):
    """没有任何可用模型配置时：技能的真实产出必须留着，不能被"本地降级文案"盖掉。

    这里刻意用**真的** `_call_llm_stream_failover`（库里一条 LLMConfig 都没有），
    所以它同时验了 `fallback_on_all_failed=False` 真的生效——若该开关被忽略，
    正文里会出现"本地降级模式"那段模板文字，而用户会以为那就是模型的解读。
    """
    session_id, _ = fixture_ids
    monkeypatch.setattr(ai_chat_mod, "execute_skill", _fake_skill_run)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    payload = ai.ChatIn(
        session_id=session_id, content="163417", ref_skills=["fund-manager-alpha"], stream=True
    )
    frames = _frames(
        [
            chunk
            async for chunk in ai._stream_chat(
                session_id=session_id,
                cfg=None,
                user_id=await db.scalar(select(User.id).where(User.username == "tester")),
                payload=payload,
                skill_id=7,
                skill_name="fund-manager-alpha",
            )
        ]
    )
    text = "".join(f["txt"] for f in frames if isinstance(f, dict) and "txt" in f)
    assert "报告已生成" in text
    assert "本地降级模式" not in text
    assert "没有可用的大模型配置" in text

    diag = frames[-2]["diag"]
    assert diag["succeeded"] is None
    assert diag["skill"] == "fund-manager-alpha"  # 前端据此别再说"返回的是本地降级文案"

    async with maker() as check:
        session = await check.get(ChatSession, session_id)
        # 技能真跑完了，这一轮不算失败；模型缺位只记进 generation_error
        assert session.generation_status == "completed"
        assert "缺少模型解读" in (session.generation_error or "")


# ==================== 技能中途崩了：留住已产出的，交给模型收口 ====================


async def _crashing_skill_run(_db, _skill_id, _content, _session_id):
    """真实形态的复现：先吐几千字真东西，末尾一步崩掉。

    线上那次是基金技能的 `build_fund_report.py` 在拼 HTML 时撞上空样本
    （`None > 5` → TypeError），run.py 退出码非零，`execute_skill` 抛
    `RuntimeError("技能运行失败")`——而此前已经流出去 6163 字真实产出。
    """
    yield "已识别技能 fund-manager-alpha，开始执行：020639"
    yield "任期切割完成：4 期真实披露"
    raise RuntimeError("技能运行失败")


@pytest.mark.asyncio
async def test_crashed_skill_output_survives_and_still_reaches_the_model(
    db, maker, fixture_ids, monkeypatch
):
    """技能中途崩掉**不再终止整轮**：已产出的要留住、要落库、要交给模型解读。

    修之前这条路是 `_mark_generation_state(failed)` + return，于是：
    已经流到屏幕上的真实产出既不落库也不进模型上下文（刷新即失），
    库里那条用户提问永远没有回复，界面上只剩一句 RuntimeError。
    而同一个 `execute_skill` 的另三条中止路径（技能不存在 / 无契约 / 输入不符）
    走的都是"已回退到模型对话"——四条路里只有这条硬中断。
    """
    session_id, _ = fixture_ids
    captured: dict = {}

    async def fake_stream(_db, _cfg, messages, diag=None, *, fallback_on_all_failed=True):
        captured["messages"] = messages
        if diag is not None:
            diag.setdefault("attempts", []).append(
                {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
            )
            diag["succeeded"] = "假配置"
            diag["model"] = "fake-model"
            diag["candidate_count"] = 1
        yield "技能只跑到任期切割就中止了，"
        yield "已披露的 4 期数据如下。"

    monkeypatch.setattr(ai_chat_mod, "execute_skill", _crashing_skill_run)
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", fake_stream)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    payload = ai.ChatIn(
        session_id=session_id, content="020639", ref_skills=["fund-manager-alpha"], stream=True
    )
    frames = _frames(
        [
            chunk
            async for chunk in ai._stream_chat(
                session_id=session_id,
                cfg=None,
                user_id=await db.scalar(select(User.id).where(User.username == "tester")),
                payload=payload,
                skill_id=7,
                skill_name="fund-manager-alpha",
            )
        ]
    )
    text = "".join(f["txt"] for f in frames if isinstance(f, dict) and "txt" in f)

    # ① 崩之前流出去的每一行都还在，且报错原因就地说明
    assert "任期切割完成：4 期真实披露" in text
    assert "技能运行失败" in text
    # ② 模型真被调到了，而且拿到了残缺的那份输出
    assert "已披露的 4 期数据如下" in text
    system = captured["messages"][0]["content"]
    assert "【技能运行输出】" in system and "任期切割完成" in system
    assert "【技能执行失败】" in system and "残缺" in system
    # ③ 顺序：技能原始输出 → 报错说明 → 模型解读
    assert text.index("任期切割完成") < text.index("技能运行失败") < text.index("已披露的 4 期")

    diag = frames[-2]["diag"]
    # 技能名要报出来（否则前端只能说"没跑技能"，而它其实跑了、还崩了）
    assert diag["skill"] == "fund-manager-alpha"
    assert "RuntimeError" in diag["skill_error"]
    assert diag["skill_chars"] > 0
    assert diag["succeeded"] == "假配置"

    async with maker() as check:
        rows = await check.execute(
            select(ChatMessage).where(
                ChatMessage.session_id == session_id, ChatMessage.role == "assistant"
            )
        )
        replies = [m.content for m in rows.scalars().all()]
        # 落库：技能残骸 + 模型解读在同一条助手消息里，刷新后还看得见
        assert len(replies) == 2  # fixture 里那条历史 + 本轮这条
        assert "任期切割完成" in replies[-1] and "已披露的 4 期" in replies[-1]
        session = await check.get(ChatSession, session_id)
        # 模型接住了 → 这一轮算完成；技能为什么崩必须留痕，否则事后查不出来
        assert session.generation_status == "completed"
        assert "技能运行失败" in (session.generation_error or "")


@pytest.mark.asyncio
async def test_crashed_skill_without_any_model_is_a_failed_round(
    db, maker, fixture_ids, monkeypatch
):
    """技能崩了、又没有可用模型：这一轮确实没交付东西，记 failed。

    同时钉住 `candidate_count`：库里一条 LLMConfig 都没有 → 0。
    前端凭它区分"真的一条可用配置都没有"和"压根没走到模型调用那一步"，
    而不是看 attempts 为空就一律说"没有已启用的大模型配置可供尝试"
    （线上那次库里明明有启用着的配置，这句假话把人推去查了一个不存在的问题）。
    """
    session_id, _ = fixture_ids
    monkeypatch.setattr(ai_chat_mod, "execute_skill", _crashing_skill_run)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    payload = ai.ChatIn(
        session_id=session_id, content="020639", ref_skills=["fund-manager-alpha"], stream=True
    )
    frames = _frames(
        [
            chunk
            async for chunk in ai._stream_chat(
                session_id=session_id,
                cfg=None,
                user_id=await db.scalar(select(User.id).where(User.username == "tester")),
                payload=payload,
                skill_id=7,
                skill_name="fund-manager-alpha",
            )
        ]
    )
    text = "".join(f["txt"] for f in frames if isinstance(f, dict) and "txt" in f)
    assert "任期切割完成：4 期真实披露" in text  # 残骸照样留着
    assert "本地降级模式" not in text  # 不许拿模板文字冒充解读

    diag = frames[-2]["diag"]
    assert diag["candidate_count"] == 0
    assert diag["succeeded"] is None
    assert "RuntimeError" in diag["skill_error"]

    async with maker() as check:
        session = await check.get(ChatSession, session_id)
        assert session.generation_status == "failed"
        assert "技能运行失败" in (session.generation_error or "")
        assert "没有可用的大模型配置" in (session.generation_error or "")


@pytest.mark.asyncio
async def test_skill_that_produced_nothing_does_not_claim_a_truncated_output(db, fixture_ids):
    """技能一个字都没产出就崩了：别让模型去"解读残缺输出"——没有输出可解读。

    这两档措辞必须分开：说成"残缺"会让模型编出一段基于不存在数据的分析。
    """
    session_id, _ = fixture_ids
    messages, _ = await _build_chat_messages(
        db,
        session_id,
        content="020639",
        ref_skills=["fund-manager-alpha"],
        files=[],
        ref_kbs=[],
        top_k=5,
        skill_output=None,
        skill_error="技能执行失败：RuntimeError: 技能运行失败",
    )
    system = messages[0]["content"]
    assert "【技能执行失败】" in system
    assert "一个字都没产出" in system
    assert "残缺" not in system
    assert "【技能运行输出】" not in system


@pytest.mark.asyncio
async def test_no_skill_error_means_no_failure_wording_in_context(db, fixture_ids):
    """技能正常跑完时不许出现任何"执行失败"的字样（防守反面：措辞不能常驻）。"""
    session_id, _ = fixture_ids
    messages, _ = await _build_chat_messages(
        db,
        session_id,
        content="163417",
        ref_skills=["fund-manager-alpha"],
        files=[],
        ref_kbs=[],
        top_k=5,
        skill_output="报告已生成：fund-163417.html",
    )
    system = messages[0]["content"]
    assert "【技能运行输出】" in system
    assert "【技能执行失败】" not in system
    assert "残缺" not in system


async def _instantly_crashing_skill(_db, _skill_id, _content, _session_id):
    """一行都没吐就崩：产物目录不存在、依赖没装、python 起不来都是这个形态。"""
    raise RuntimeError("技能运行失败")
    yield ""  # pragma: no cover  仅为让它是异步生成器


@pytest.mark.asyncio
async def test_skill_that_crashed_with_zero_output_still_names_itself_in_diag(
    db, maker, fixture_ids, monkeypatch
):
    """技能一个字都没产出就崩了：诊断里仍要报技能名，别说成"没跑技能"。

    `skill_chars=0` 时若不看 `skill_error`，前端只能显示"未执行技能"——
    而它明明跑了、还崩了，用户看不到该去修哪。
    这一轮没有技能产出，所以模型侧允许吐降级文案（不存在"真产出被模板盖掉"的风险）。
    """
    session_id, _ = fixture_ids
    captured: dict = {}

    async def fake_stream(_db, _cfg, messages, diag=None, *, fallback_on_all_failed=True):
        captured["fallback"] = fallback_on_all_failed
        captured["messages"] = messages
        if diag is not None:
            diag["succeeded"] = "假配置"
            diag["model"] = "fake-model"
            diag.setdefault("attempts", []).append(
                {"name": "假配置", "provider": "openai", "ok": True, "error": ""}
            )
        yield "技能没跑起来，我先按普通对话答。"

    monkeypatch.setattr(ai_chat_mod, "execute_skill", _instantly_crashing_skill)
    monkeypatch.setattr(ai_chat_mod, "_call_llm_stream_failover", fake_stream)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    payload = ai.ChatIn(
        session_id=session_id, content="020639", ref_skills=["fund-manager-alpha"], stream=True
    )
    frames = _frames(
        [
            chunk
            async for chunk in ai._stream_chat(
                session_id=session_id,
                cfg=None,
                user_id=await db.scalar(select(User.id).where(User.username == "tester")),
                payload=payload,
                skill_id=7,
                skill_name="fund-manager-alpha",
            )
        ]
    )
    text = "".join(f["txt"] for f in frames if isinstance(f, dict) and "txt" in f)
    assert "已回退到模型对话" in text
    assert "技能没跑起来，我先按普通对话答。" in text
    assert captured["fallback"] is True  # 没有技能产出可被盖掉，降级文案照常允许

    diag = frames[-2]["diag"]
    assert diag["skill"] == "fund-manager-alpha"  # 崩了也要报名字
    assert diag["skill_chars"] == 0
    assert "RuntimeError" in diag["skill_error"]

    system = captured["messages"][0]["content"]
    assert "一个字都没产出" in system

    async with maker() as check:
        session = await check.get(ChatSession, session_id)
        assert session.generation_status == "completed"
        assert "技能运行失败" in (session.generation_error or "")



# ==================== 非流式：同一次请求换个 stream 开关不该换语义 ====================


class _Skill:
    """替身：resolve_skill_run 命中的技能，只用到 id / name。"""

    def __init__(self, sid: int, name: str):
        self.id = sid
        self.name = name


class _Resolution:
    def __init__(self, skill, hints=()):
        self.skill = skill
        self.hints = hints


class _FakeCfg:
    name = "假配置"
    model = "fake-model"
    provider = "openai"


def _hit_fund_skill(monkeypatch):
    async def fake_resolve(_db, _ref_skills, _content):
        return _Resolution(_Skill(7, "fund-manager-alpha"))

    monkeypatch.setattr(ai_chat_mod, "resolve_skill_run", fake_resolve)


@pytest.mark.asyncio
async def test_nonstream_crashed_skill_keeps_output_and_marks_the_round_completed(
    db, maker, fixture_ids, monkeypatch
):
    """非流式路径同样"技能崩了不毁整轮"。

    这条路原来是列表推导 `[line async for line in execute_skill(...)]`：技能跑到一半
    崩掉，推导式把**已经产出的行一起丢掉**，异常再一路冒到外层 except，整轮记 failed。
    逐行 append + 就地兜住，才和流式是同一套语义——同一次请求只换 stream 开关，
    不该得到两种对话内容。
    """
    session_id, _ = fixture_ids
    captured: dict = {}

    async def fake_failover(_db, _cfg, messages, _diag=None):
        captured["messages"] = messages
        return "就已产出的 4 期数据来看，回撤可控。", _FakeCfg()

    monkeypatch.setattr(ai_chat_mod, "execute_skill", _crashing_skill_run)
    monkeypatch.setattr(ai_chat_mod, "_call_llm_failover", fake_failover)
    monkeypatch.setattr("app.database.async_session_maker", maker)
    _hit_fund_skill(monkeypatch)

    user = await db.scalar(select(User))
    result = await ai.chat(
        ai.ChatIn(
            session_id=session_id,
            content="020639",
            ref_skills=["fund-manager-alpha"],
            stream=False,
        ),
        current=user,
        db=db,
    )
    reply = result["data"]["reply"]
    # 崩之前的产出 + 报错说明 + 模型解读，三段都在正文里（这条回复会带进下一轮历史）
    assert "任期切割完成：4 期真实披露" in reply
    assert "技能运行失败" in reply
    assert "回撤可控" in reply
    system = captured["messages"][0]["content"]
    assert "【技能执行失败】" in system and "残缺" in system

    async with maker() as check:
        session = await check.get(ChatSession, session_id)
        assert session.generation_status == "completed"
        assert "技能运行失败" in (session.generation_error or "")


@pytest.mark.asyncio
async def test_nonstream_crashed_skill_without_model_is_failed(
    db, maker, fixture_ids, monkeypatch
):
    """非流式 + 技能崩了 + 一条可用配置都没有 = failed（与流式同档）。

    这里用**真的** `_call_llm_failover`（库里一条 LLMConfig 都没有），所以顺带钉住：
    没模型时正文接的是那句实话，而不是"本地降级模式"那段模板文字。
    """
    session_id, _ = fixture_ids
    monkeypatch.setattr(ai_chat_mod, "execute_skill", _crashing_skill_run)
    monkeypatch.setattr("app.database.async_session_maker", maker)
    _hit_fund_skill(monkeypatch)

    user = await db.scalar(select(User))
    result = await ai.chat(
        ai.ChatIn(
            session_id=session_id,
            content="020639",
            ref_skills=["fund-manager-alpha"],
            stream=False,
        ),
        current=user,
        db=db,
    )
    reply = result["data"]["reply"]
    assert "任期切割完成：4 期真实披露" in reply  # 残骸留着
    assert "没有可用的大模型配置" in reply  # 说实话，不拿降级文案冒充解读
    assert "本地降级模式" not in reply
    assert result["data"]["model"] is None  # 没调成模型就别发凭证

    async with maker() as check:
        session = await check.get(ChatSession, session_id)
        assert session.generation_status == "failed"
        assert "技能运行失败" in (session.generation_error or "")
