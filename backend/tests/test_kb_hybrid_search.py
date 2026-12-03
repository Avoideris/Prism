"""知识库混合检索（阶段一）：BM25 全文路 + RRF 融合 + 可选重排 + RAG 上下文治理。

这组用例锁的是混合检索的**行为契约**：

1. 全文路独立可用：向量通道坏掉（配置被删/维度全失效）时 fulltext 照常出结果、
   hybrid 回退全文并带显著 warning——检索"还能用"与"索引要修"必须同时可见。
2. RRF 融合：两路同时命中的片段排最前；分路分数（semantic_score/bm25_score）
   原样透出，排序分与分路分不混淆。
3. 重排是**可选位**：未配置跳过、失败降级 warning，都不改变候选集的正确性。
4. RAG 上下文治理：cap_rag_hits 截断后编号才分配，[n] 与引用列表一一对应。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型
from app.config import settings
from app.database import Base
from app.models.ai import KBChunk, KBDocument, KnowledgeBase, LLMConfig
from app.services import knowledge as kbsvc
from app.services.embedding import EmbeddingError
from app.services.kb_fulltext import bm25_scores
from app.services.knowledge import (
    build_rag_context,
    cap_rag_hits,
    search_kb,
)
from app.services.rerank import RerankError, RerankProvider, resolve_rerank_provider

EMBED_NAME = "text-embedding-3-small"
REMOTE_BASE = "https://emb.example.com/v1"
REMOTE_TAG = f"remote:emb.example.com:{EMBED_NAME}"


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'kbh.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session


def _vec(dim: int, seed: int) -> list[float]:
    v = [0.0] * dim
    v[seed % dim] = 1.0
    return v


async def _mk_kb(db, *, model: str = "local-hash", cfg_id: int | None = None) -> KnowledgeBase:
    kb = KnowledgeBase(name="混合检索库", embedding_model=model, embedding_llm_config_id=cfg_id)
    db.add(kb)
    await db.flush()
    return kb


async def _mk_doc_chunks(
    db, kb: KnowledgeBase, items: list[tuple[int, int, str, str]]
) -> None:
    """items: [(doc_id_自定, seq, 内容, 向量JSON)]，直接写行，向量不受文本影响。"""
    docs: dict[int, KBDocument] = {}
    for doc_key, seq, content, emb_json in items:
        doc = docs.get(doc_key)
        if doc is None:
            doc = KBDocument(kb_id=kb.id, filename=f"文档{doc_key}.md", file_path="", status="done")
            db.add(doc)
            await db.flush()
            docs[doc_key] = doc
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=content,
                embedding=emb_json,
                embedding_model="local-hash" if kb.embedding_model == "local-hash" else REMOTE_TAG,
                embedding_dim=len(json.loads(emb_json)) if emb_json else None,
            )
        )
    await db.flush()


async def _mk_cfg(db) -> LLMConfig:
    cfg = LLMConfig(
        name="向量网关",
        provider="openai",
        model="gpt-4o",
        api_key="sk-test",
        base_url=REMOTE_BASE,
        enabled=1,
    )
    db.add(cfg)
    await db.flush()
    return cfg


def _fake_remote_onehot(dim: int):
    """query → one-hot(seed=0)。切片向量也是 one-hot：seed=0 的那条 cos=1，其余 0。"""
    def inner(provider, texts):
        return [_vec(dim, 0) for _ in texts]

    return inner


# ==================== BM25 单元 ====================
def test_bm25_keyword_hit_scores_above_zero():
    docs = ["基金最大回撤的定义与计算", "夏普比率衡量风险调整后收益"]
    scores = bm25_scores("最大回撤怎么计算", docs)
    assert scores[0] > 0
    # 无任何共享词的文档得 0 分
    scores_none = bm25_scores("恐龙灭绝", docs)
    assert all(s == 0 for s in scores_none)


def test_bm25_document_length_counts_repeated_terms():
    import math

    score = bm25_scores("alpha", ["alpha alpha", "alpha beta gamma delta"])[0]
    idf = math.log(1 + (2 - 2 + 0.5) / (2 + 0.5))
    expected = idf * (2 * (1.5 + 1)) / (2 + 1.5 * (1 - 0.75 + 0.75 * 2 / 3))
    assert score == pytest.approx(expected)


def test_bm25_empty_query_returns_zeros():
    assert bm25_scores("", ["a b c"]) == [0.0]
    assert bm25_scores("!!!", ["a b c"]) == [0.0]


# ==================== 混合检索行为 ====================
@pytest.mark.asyncio
async def test_hybrid_dual_route_hit_ranks_first(db, monkeypatch):
    """语义与关键词都命中的片段，RRF 融合后必须排第一，且双路分数都透出。"""
    import app.services.embedding as emb

    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    # 查询向量 = one-hot(seed0)；切片A 同 seed（cos=1）且含关键词；切片B 语义 0 分但有关键词
    await _mk_doc_chunks(
        db,
        kb,
        [
            (1, 0, "基金最大回撤的定义与计算方式", json.dumps(_vec(8, 0))),
            (2, 0, "夏普比率的最大值怎么算，用于横向比较", json.dumps(_vec(8, 1))),
        ],
    )
    monkeypatch.setattr(emb, "_embed_remote_batch", _fake_remote_onehot(8))

    res = await search_kb(db, kb.id, "最大回撤怎么计算", top_k=5, mode="hybrid")
    assert res.hits, "混合检索应有命中"
    assert res.provider_label, "语义路跑了，来源标签必须带出（前端要显示向量来源）"
    first = res.hits[0]
    assert first["content"].startswith("基金最大回撤")
    assert first["semantic_score"] is not None and first["bm25_score"] is not None
    # 次名只有关键词路命中：语义分存在但为 0（被 one-hot 正交算出），bm25 有分
    second = res.hits[1]
    assert second["content"].startswith("夏普比率")
    assert second["bm25_score"] > 0


@pytest.mark.asyncio
async def test_fulltext_mode_works_with_broken_vector_channel(db):
    """向量配置悬空（语义路必炸）时，fulltext 模式照常出结果——双通道解耦的直接收益。"""
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=999)  # 悬空配置 id
    await _mk_doc_chunks(db, kb, [(1, 0, "退换货流程说明", "[]")])

    # 语义模式：响亮失败
    with pytest.raises(EmbeddingError):
        await search_kb(db, kb.id, "退货", mode="semantic")
    # 全文模式：不碰向量通道，照常命中
    res = await search_kb(db, kb.id, "退货", mode="fulltext")
    assert len(res.hits) == 1
    assert res.hits[0]["bm25_score"] > 0


@pytest.mark.asyncio
async def test_hybrid_falls_back_to_fulltext_when_channel_broken(db, monkeypatch):
    """hybrid 下语义路挂掉（含解析失败/维度全失效）→ 回退全文 + 显著 warning。"""
    import app.services.embedding as emb

    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    await _mk_doc_chunks(
        db,
        kb,
        [(1, 0, "退款流程说明", json.dumps(_vec(8, 3)))],  # 8 维 vs 查询 4 维 → 全部失效
    )
    monkeypatch.setattr(emb, "_embed_remote_batch", _fake_remote_onehot(4))

    res = await search_kb(db, kb.id, "退款流程", top_k=5, mode="hybrid")
    assert res.hits, "语义路挂掉后全文路应兜住结果"
    assert "回退" in res.warning and "重新向量化" in res.warning


@pytest.mark.asyncio
async def test_semantic_mode_min_score_filters(db):
    import app.services.embedding as emb

    kb = await _mk_kb(db)  # local-hash：向量由文本哈希决定
    same = "最大回撤的定义与计算方式"
    v_same = emb.embed_batch(emb.local_provider(), [same])[0]
    v_other = emb.embed_batch(emb.local_provider(), ["夏普比率与波动率"])[0]
    await _mk_doc_chunks(
        db,
        kb,
        [(1, 0, same, json.dumps(v_same)), (2, 0, "夏普比率与波动率", json.dumps(v_other))],
    )
    # 把查询换成与切片完全相同的文本，local-hash cos=1；min_score=0.99 只留它
    res = await search_kb(db, kb.id, same, top_k=5, mode="semantic", min_score=0.99)
    assert [h["content"] for h in res.hits] == [same]


@pytest.mark.asyncio
async def test_hybrid_hits_carry_doc_name(db):
    kb = await _mk_kb(db)
    await _mk_doc_chunks(db, kb, [(1, 0, "退换货流程说明", "[]")])
    res = await search_kb(db, kb.id, "退货", mode="fulltext")
    assert res.hits[0]["doc_name"] == "文档1.md"


def test_search_mode_validated(db):
    pass  # 占位：真实断言在下面的异步用例里


@pytest.mark.asyncio
async def test_unknown_mode_rejected(db):
    kb = await _mk_kb(db)
    from app.core.exceptions import BadRequestError

    with pytest.raises(BadRequestError):
        await search_kb(db, kb.id, "任意", mode="keyword")


# ==================== Rerank 可选位 ====================
@pytest.mark.asyncio
async def test_rerank_skipped_when_not_configured(db, monkeypatch):
    monkeypatch.setattr(settings, "RERANK_API_URL", "")
    monkeypatch.setattr(settings, "RERANK_MODEL", "")
    assert resolve_rerank_provider() is None

    kb = await _mk_kb(db)
    await _mk_doc_chunks(db, kb, [(1, 0, "退换货流程说明", "[]")])
    res = await search_kb(db, kb.id, "退货", mode="fulltext", rerank_provider=None)
    assert res.rerank_applied is False


@pytest.mark.asyncio
async def test_rerank_failure_degrades_with_warning(db, monkeypatch):
    kb = await _mk_kb(db)
    await _mk_doc_chunks(db, kb, [(1, 0, "退换货流程说明", "[]")])
    provider = RerankProvider(base_url="https://r.example.com", api_key="k", model="bge-reranker")

    def _boom(p, q, docs, top_n):
        raise RerankError("重排服务返回 HTTP 500")

    monkeypatch.setattr(kbsvc, "rerank_documents", _boom)
    res = await search_kb(db, kb.id, "退货", mode="fulltext", rerank_provider=provider)
    assert res.rerank_applied is False
    assert res.hits, "重排失败不能吞掉结果"
    assert "重排失败" in res.warning


@pytest.mark.asyncio
async def test_rerank_provider_reorders_results(db, monkeypatch):
    kb = await _mk_kb(db)
    await _mk_doc_chunks(
        db,
        kb,
        [(1, 0, "内容甲", "[]"), (2, 0, "内容乙", "[]")],
    )
    provider = RerankProvider(base_url="https://r.example.com", api_key="k", model="bge-reranker")

    import threading
    loop_thread = threading.get_ident()

    def _fake_rerank(p, q, docs, top_n):
        assert threading.get_ident() != loop_thread
        # 声称"内容乙"相关性远高于"内容甲"
        order = sorted(range(len(docs)), key=lambda i: 1 if "乙" in docs[i] else 0, reverse=True)
        return [(i, 1.0 if "乙" in docs[i] else 0.1) for i in order]

    monkeypatch.setattr(kbsvc, "rerank_documents", _fake_rerank)
    res = await search_kb(db, kb.id, "乙", mode="fulltext", rerank_provider=provider)
    assert res.rerank_applied is True
    assert res.hits[0]["content"] == "内容乙"
    assert res.hits[0]["score"] == 1.0  # score 换成重排相关性分


def test_rerank_rejects_invalid_indices_and_non_finite_scores(monkeypatch):
    import httpx
    import app.services.rerank as rerank

    provider = RerankProvider(base_url="https://r.example.com", api_key="k", model="bge-reranker")
    class Response:
        status_code = 200
        text = ""
        payload = {}
        def json(self):
            return self.payload
    response = Response()
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: response)
    for results in ([{"index": True, "relevance_score": 1}],
                    [{"index": -1, "relevance_score": 1}],
                    [{"index": "0", "relevance_score": 1}],
                    [{"index": 0.0, "relevance_score": 1}],
                    [{"index": 0, "relevance_score": float("inf")}],
                    [{"index": 2, "relevance_score": 1}],
                    [{"index": 0, "relevance_score": 1}, {"index": 0, "relevance_score": 0.5}],
                    [{"index": 0, "relevance_score": float("nan")}]):
        response.payload = {"results": results}
        with pytest.raises(RerankError, match="响应体不合规"):
            rerank.rerank_documents(provider, "q", ["doc"], 1)


# ==================== RAG 上下文治理 ====================
def test_cap_rag_hits_truncates_by_chars():
    hits = [{"content": "a" * 10} for _ in range(3)]
    kept = cap_rag_hits(hits, max_chars=25)
    assert len(kept) == 2  # 第三条放不下（20+10>25）
    # 第一条无论多长都保留
    assert len(cap_rag_hits([{"content": "a" * 100}], max_chars=10)) == 1
    assert cap_rag_hits([], 100) == []


def test_build_rag_context_global_numbering():
    hits = [
        {"content": "内容一", "doc_id": 1, "doc_name": "A.md", "score": 0.9},
        {"content": "内容二", "doc_id": 2, "doc_name": "B.md", "score": 0.8},
    ]
    ctx = build_rag_context(hits, start=3)
    assert "[3]（A.md · score=0.9）" in ctx
    assert "[4]（B.md · score=0.8）" in ctx


@pytest.mark.asyncio
async def test_chat_build_returns_citations(db, monkeypatch):
    """_build_chat_messages 返回 (messages, citations)，编号与上下文 [n] 对齐。"""
    from app.api.v1.ai import _build_chat_messages
    from app.models.ai import ChatSession

    kb = await _mk_kb(db)
    await _mk_doc_chunks(db, kb, [(1, 0, "最大回撤是基金净值从峰值到谷底的最大跌幅", "[]")])
    session = ChatSession(title="引用测试", user_id=1)
    db.add(session)
    await db.flush()

    monkeypatch.setattr(settings, "RAG_SEMANTIC_FLOOR", 0.0)
    messages, citations = await _build_chat_messages(
        db,
        session.id,
        content="最大回撤是什么",
        ref_skills=[],
        files=[],
        ref_kbs=[kb.id],
        top_k=3,
    )
    sys_prompt = messages[0]["content"]
    assert "[1]" in sys_prompt and "用 [n] 标注来源" in sys_prompt
    assert len(citations) == 1
    c = citations[0]
    assert c["kb_id"] == kb.id and c["kb_name"] == "混合检索库"
    assert c["doc_name"] == "文档1.md" and c["seq"] == 0
    assert "最大回撤" in c["snippet"]


# ==================== 阶段二：父子分块 / 跨库融合 / 向量索引接缝 ====================
@pytest.mark.asyncio
async def test_expand_to_parents_merges_window(db):
    """命中窗口中间的子块，父上下文应包含整个窗口且按 seq 有序；同窗口多命中合并。"""
    from app.services.knowledge import expand_to_parents

    kb = await _mk_kb(db)
    await _mk_doc_chunks(
        db,
        kb,
        [(1, 0, "父窗口第一段", "[]"), (1, 1, "命中的第二段", "[]"), (1, 2, "父窗口第三段", "[]")],
    )
    hits = [
        {"chunk_id": 99, "doc_id": 1, "seq": 1, "content": "命中的第二段", "score": 0.5,
         "doc_name": "文档1.md"},
        {"chunk_id": 98, "doc_id": 1, "seq": 0, "content": "父窗口第一段", "score": 0.3,
         "doc_name": "文档1.md"},
    ]
    parents = await expand_to_parents(db, hits, span=3)
    assert len(parents) == 1, "同窗口两条命中合并为一条"
    assert parents[0]["score"] == 0.5
    assert parents[0]["content"] == "父窗口第一段\n命中的第二段\n父窗口第三段"


def test_fuse_cross_kb_is_rank_based():
    """跨库分数量纲不可比，融合只看各库内部排名：KB1 第二名 < KB2 第一名。"""
    from app.services.knowledge import fuse_cross_kb

    kb1 = [
        {"chunk_id": 1, "content": "A", "score": 0.9},
        {"chunk_id": 2, "content": "B", "score": 0.8},
    ]
    kb2 = [{"chunk_id": 3, "content": "C", "score": 0.99}]
    fused = fuse_cross_kb([kb1, kb2], top_k=3)
    assert [f["content"] for f in fused] == ["A", "C", "B"]  # A 与 C 同为 1/61，先到者先
    assert fused[1]["score"] == round(1 / 61, 4)


@pytest.mark.asyncio
async def test_semantic_rank_numpy_matches_pure_fallback(db, monkeypatch):
    """矩阵化快路径与纯 Python 兜底必须给出一致的排序与近似分数。"""
    from app.services import vector_index as vi

    kb = await _mk_kb(db)
    vecs = [[0.2, 1.0, 0.5], [1.0, 0.1, 0.3], [0.4, 0.6, 0.9]]
    await _mk_doc_chunks(
        db, kb, [(1, i, f"内容{i}", json.dumps(v)) for i, v in enumerate(vecs)]
    )
    chunks = (await db.execute(__import__("sqlalchemy").select(KBChunk))).scalars().all()
    q = [0.5, 0.8, 0.2]

    ranked_np, stale_np, _, _ = await vi.semantic_rank(db, kb.id, q, chunks)
    monkeypatch.setattr(vi, "_np", None)
    ranked_py, stale_py, _, _ = await vi.semantic_rank(db, kb.id, q, chunks)

    assert [c.id for _, c in ranked_np] == [c.id for _, c in ranked_py]
    for (s1, _), (s2, _) in zip(ranked_np, ranked_py):
        assert abs(s1 - s2) < 1e-5
    assert stale_np == stale_py == 0


@pytest.mark.asyncio
async def test_vector_cache_invalidated_on_new_chunk(db):
    """新增切片后指纹变化，缓存必须失效——否则新内容永远检索不到。"""
    from sqlalchemy import select

    from app.services.knowledge import search_kb

    kb = await _mk_kb(db)
    await _mk_doc_chunks(db, kb, [(1, 0, "原有内容", "[]")])
    r1 = await search_kb(db, kb.id, "新增", mode="fulltext")
    assert len(r1.hits) == 0
    await _mk_doc_chunks(db, kb, [(2, 0, "新增的内容里提到新增", "[]")])
    r2 = await search_kb(db, kb.id, "新增", mode="fulltext")
    assert len(r2.hits) == 1 and r2.hits[0]["content"].startswith("新增")


@pytest.mark.asyncio
async def test_chat_context_uses_parent_window(db, monkeypatch):
    """RAG 上下文按父窗口扩展：只命中中间子块，上下文里能看到整个窗口。"""
    from app.api.v1.ai import _build_chat_messages
    from app.models.ai import ChatSession

    kb = await _mk_kb(db)
    await _mk_doc_chunks(
        db,
        kb,
        [(1, 0, "窗口开头：背景介绍", "[]"), (1, 1, "命中点：退货时效为3个工作日", "[]"), (1, 2, "窗口结尾：补充说明", "[]")],
    )
    session = ChatSession(title="父窗口", user_id=1)
    db.add(session)
    await db.flush()
    monkeypatch.setattr(settings, "RAG_SEMANTIC_FLOOR", 0.0)

    messages, citations = await _build_chat_messages(
        db, session.id, content="退货时效", ref_skills=[], files=[], ref_kbs=[kb.id], top_k=3
    )
    sys_prompt = messages[0]["content"]
    assert "窗口开头：背景介绍" in sys_prompt and "窗口结尾：补充说明" in sys_prompt
    assert len(citations) == 1  # 同窗口合并为一条引用
