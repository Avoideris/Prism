"""知识库检索服务：向量化来源解析 + 混合检索（语义/全文/RRF 融合/可选重排）
+ 索引健康度 + 重新向量化。

三件事必须放在一起看，缺一件就会出静默 Bug：

1. **来源解析**（`resolve_kb_provider`）：知识库可以绑一条 §3.1 的大模型配置，用它库里的
   base_url + api_key 调真实 embeddings 接口；没绑就是内置 local-hash（256 维离线）。
   绑的配置被删/被停用/是 Anthropic（没有 embeddings 接口）时，**报错而不是退回本地** ——
   退回本地就等于悄悄换了向量空间。
2. **维度一致性**（`search_kb`）：`cosine_similarity` 对长度不等的向量直接返 0.0，所以换了
   向量模型之后，老切片不是"效果变差"而是**永不命中，且全链路无一处报错**。这里显式比
   query 与每条切片的维度，全不匹配就抛可读错误，部分不匹配就带上 warning。
3. **重新向量化**（`revectorize_kb`）：换模型后唯一的补救手段。整库先全部算完再落库
   （all-or-nothing），中途失败不留半迁移索引。

`build_rag_context` 给「AI 对话 RAG 引用」拼上下文，与「检索测试」共用同一条检索路径。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.models.ai import KBChunk, KBDocument, KnowledgeBase, LLMConfig
from app.services.embedding import (
    EMBED_DIM,
    LOCAL_MODEL,
    EmbeddingError,
    EmbeddingProvider,
    chunk_text,
    cosine_similarity,
    embed_batch,
    local_provider,
)
from app.services.kb_fulltext import bm25_scores
from app.services.llm_presets import protocol_of, requires_key, resolve_base_url
from app.services.llm_credentials import has_api_key, read_api_key
from app.services.rerank import RerankError, RerankProvider, rerank_documents
from app.services.vector_index import fetch_chunks, rank_kb

# 绑了配置但配置里没填 base_url 时的兜底（OpenAI 官方 embeddings 端点）
_DEFAULT_EMBED_BASE = "https://api.openai.com/v1"


async def resolve_kb_provider(db: AsyncSession, kb: KnowledgeBase) -> EmbeddingProvider:
    """解析这个知识库当前该用哪条向量化通道。

    刻意"宁可报错不要降级"：任何一处不满足都抛 `EmbeddingError`，由调用方决定是把
    文档标 failed、还是把原因回给用户。若这里偷偷 `return local_provider()`，库里就会
    混进 256 维向量，而检索侧只会表现为"搜不到东西"，没有任何报错可查。
    """
    if not kb.embedding_llm_config_id:
        # 没绑配置：兼容"没绑配置、但 .env 里配了 OPENAI_API_KEY"的老用法，
        # 其余情况都是内置 local-hash。
        from app.services.embedding import _is_remote_embedding_model  # 局部导入：私有兼容路径

        model = (kb.embedding_model or "").strip()
        if _is_remote_embedding_model(model):
            from app.config import settings

            return EmbeddingProvider(
                kind="remote",
                model=model,
                base_url=(settings.OPENAI_BASE_URL or _DEFAULT_EMBED_BASE).rstrip("/"),
                api_key=settings.OPENAI_API_KEY or "",
                label=f".env OPENAI_API_KEY · {model}",
            )
        return local_provider()

    cfg = await db.get(LLMConfig, kb.embedding_llm_config_id)
    if cfg is None:
        # ondelete=SET NULL 只在外键真正生效时兜住；这一列是 ALTER 加的，SQLite 上
        # 外键约束不生效，配置被删后这里会留一个悬空 id。照实报出来，别猜。
        raise EmbeddingError(
            f"知识库「{kb.name}」绑定的大模型配置（#{kb.embedding_llm_config_id}）已不存在，"
            "请重新选择向量化配置并重新向量化"
        )
    if not cfg.enabled:
        raise EmbeddingError(
            f"知识库「{kb.name}」绑定的大模型配置「{cfg.name}」已停用，"
            "请启用它或改绑其它配置（换配置后需要重新向量化）"
        )
    if protocol_of(cfg) == "anthropic":
        # Anthropic 只有 /v1/messages，没有 embeddings 接口。让它进来只会在远端 404。
        raise EmbeddingError(
            f"「{cfg.name}」是 Anthropic 协议，没有 embeddings 接口，不能用来做向量化；"
            "请改绑 OpenAI 兼容的配置"
        )

    model = (kb.embedding_model or "").strip()
    if not model or model == LOCAL_MODEL:
        raise EmbeddingError(
            f"知识库「{kb.name}」绑定了大模型配置，但向量模型名是「{model or '空'}」；"
            "请填写该配置支持的 embeddings 模型名（如 text-embedding-3-small）"
        )

    base_url = resolve_base_url(cfg, _DEFAULT_EMBED_BASE)
    if not base_url:
        raise EmbeddingError(f"配置「{cfg.name}」没有 base_url，无法调用 embeddings 接口")
    if requires_key(cfg) and not has_api_key(cfg.api_key):
        raise EmbeddingError(f"配置「{cfg.name}」缺少 api_key，无法调用 embeddings 接口")

    return EmbeddingProvider(
        kind="remote",
        model=model,
        base_url=base_url,
        api_key=read_api_key(cfg.api_key),
        label=f"{cfg.name} · {model}",
    )


def expected_dim(provider: EmbeddingProvider) -> int | None:
    """该通道产出的向量维度。远端要调用后才知道，返回 None 表示"未知"。"""
    return EMBED_DIM if provider.kind == "local" else None


# ==================== 索引健康度 ====================
@dataclass(frozen=True)
class IndexGroup:
    """按「来源指纹 + 维度」聚合的切片数。model/dim 为 None = 迁移前的老数据。"""

    model: str | None
    dim: int | None
    count: int

    @property
    def label(self) -> str:
        return f"{self.model or '未知来源'}（{self.dim or '?'} 维）"


def summarize_index(
    groups: Sequence[IndexGroup], provider_tag: str | None, provider_dim: int | None = None
) -> dict[str, Any]:
    """把聚合结果判成「是否需要重新向量化」。纯函数，可脱离 DB 单测。

    判据用**来源指纹**而不是只看维度：同维度的两个模型（都是 1536 维）向量空间照样
    不通用，只比维度会漏判。指纹为 None 的老数据一律算"来源不同"，因为无从证明它同源。
    """
    total = sum(g.count for g in groups)
    current = sum(g.count for g in groups if provider_tag and g.model == provider_tag)
    stale = total - current
    dims = sorted({g.dim for g in groups if g.dim})
    stale_sources = [g.label for g in groups if not (provider_tag and g.model == provider_tag)]

    warning = ""
    if stale and total:
        joined = "、".join(stale_sources[:3]) + ("…" if len(stale_sources) > 3 else "")
        if stale == total:
            warning = (
                f"全部 {total} 条切片来自 {joined}，与当前向量模型"
                f"（{provider_tag or '未解析'}）不是同一个向量空间，检索会零命中，请重新向量化"
            )
        else:
            warning = (
                f"{total} 条切片里有 {stale} 条来自 {joined}，索引处于半迁移状态，"
                "这部分永远检索不到，请重新向量化"
            )

    return {
        "chunk_count": total,
        "current_count": current,
        "stale_count": stale,
        "dims": dims,
        "sources": [g.label for g in groups],
        "mixed": len(dims) > 1,
        "needs_revectorize": bool(stale),
        "warning": warning,
        "provider_tag": provider_tag,
        "provider_dim": provider_dim,
    }


async def index_groups(db: AsyncSession, kb_ids: Sequence[int]) -> dict[int, list[IndexGroup]]:
    """一条 GROUP BY 查出多个知识库的切片来源分布（避免列表页 N+1）。"""
    if not kb_ids:
        return {}
    rows = await db.execute(
        select(
            KBChunk.kb_id,
            KBChunk.embedding_model,
            KBChunk.embedding_dim,
            func.count(KBChunk.id),
        )
        .where(KBChunk.kb_id.in_(list(kb_ids)))
        .group_by(KBChunk.kb_id, KBChunk.embedding_model, KBChunk.embedding_dim)
    )
    out: dict[int, list[IndexGroup]] = {}
    for kb_id, model, dim, count in rows.all():
        out.setdefault(kb_id, []).append(IndexGroup(model=model, dim=dim, count=int(count)))
    return out


async def kb_index_health(
    db: AsyncSession, kb: KnowledgeBase, groups: Sequence[IndexGroup] | None = None
) -> dict[str, Any]:
    """单个知识库的索引健康度。来源解析失败时不抛错，把原因放进 warning。

    列表页/详情页要能显示"这个库坏在哪"，所以这里不能抛 —— 抛了整页都打不开。
    列表页请传入 `index_groups` 批量查好的分布，避免每个库一条 GROUP BY。
    """
    if groups is None:
        groups = (await index_groups(db, [kb.id])).get(kb.id, [])
    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        summary = summarize_index(groups, provider_tag=None)
        summary["provider_label"] = "解析失败"
        summary["provider_error"] = str(exc)
        summary["needs_revectorize"] = bool(summary["chunk_count"])
        summary["warning"] = str(exc)
        return summary
    summary = summarize_index(groups, provider.tag, expected_dim(provider))
    summary["provider_label"] = provider.label
    summary["provider_error"] = None
    return summary


# ==================== 混合检索 ====================
SEARCH_MODES = ("semantic", "fulltext", "hybrid")
# RRF 融合常数（WeKnora / TREC 通用取值）：排名越靠前贡献越大，两条路权重相同
RRF_K = 60
# 每路召回深度：至少 10 条，保证 top_k 大时融合仍有余量
RECALL_MIN = 10


@dataclass
class KBSearchResult:
    """检索结果 + 索引状态。

    `hits` 之外还回 `warning`/`stale_count`，是因为"命中变少"和"索引半迁移"在只看
    hits 的调用方眼里长得一模一样，必须把后者显式带出去。
    hits 每条的字段：chunk_id / doc_id / seq / content / score / semantic_score /
    bm25_score / doc_name。`score` 是排序分（semantic=余弦、fulltext=BM25、
    hybrid=RRF 融合分，重排生效时=重排相关性分）；两个分路分原样保留，未参与的
    路为 None——前端可以分别展示"语义给了多少分、关键词给了多少分"。
    """

    hits: list[dict[str, Any]] = field(default_factory=list)
    query_dim: int = 0
    stale_count: int = 0
    scanned: int = 0
    warning: str = ""
    provider_label: str = ""
    mode: str = "hybrid"
    kb_name: str = ""
    rerank_applied: bool = False


async def search_kb(
    db: AsyncSession,
    kb_id: int,
    query: str,
    top_k: int = 5,
    min_score: float = 0.0,
    mode: str = "hybrid",
    rerank_provider: "RerankProvider | None" = None,
) -> KBSearchResult:
    """对指定知识库检索，返回 top_k 命中片段。

    三种模式（`mode`）：
    - **semantic** 语义检索：query 按知识库当前向量化通道编码，与切片算余弦。
      `min_score` 只在这里生效（余弦有 0~1 量纲）；索引整体失效时**响亮失败**。
    - **fulltext** 全文检索：BM25 打分（见 services/kb_fulltext.py）。**不调用
      embedding**——向量通道坏掉（配置被删/停用/缺 key）时全文检索照常可用，
      这是双通道解耦的直接收益。BM25 分数无量纲，`min_score` 不适用于该模式。
    - **hybrid** 混合检索（默认）：双路各召回 `recall_n = max(top_k, 10)` 条，
      RRF 融合排序；语义路索引整体失效时**降级为纯全文**并带显著 warning（结果
      还能出，但"请重新向量化"必须让用户看到）。`min_score` 仍只作用于语义路。

    `rerank_provider` 传入已解析的重排通道（services/rerank.py）时，对融合后的
    候选重排；调用失败降级为 warning（排序退回 RRF/单路序）——rerank 只影响
    质量不影响正确性，与向量空间的"响亮失败"分层。
    """
    if mode not in SEARCH_MODES:
        raise BadRequestError(f"不支持的检索模式：{mode}（可选：{'/'.join(SEARCH_MODES)}）")
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    # 全文路（BM25）必须拿到正文，所以 fulltext / hybrid 先加载一次。**semantic 模式
    # 刻意不预加载**：向量后端自己决定怎么取切片——换 pgvector 时它要下推 SQL
    # （`ORDER BY embedding <=> ? LIMIT k`），先物化全量就白换了。
    chunks: list[KBChunk] | None = (
        await fetch_chunks(db, kb_id) if mode in ("fulltext", "hybrid") else None
    )
    result = KBSearchResult(mode=mode, kb_name=kb.name)
    recall_n = max(top_k, RECALL_MIN)

    sem_ranked: list[tuple[float, KBChunk]] = []
    bm_ranked: list[tuple[float, KBChunk]] = []

    # ---- 语义路（fulltext 模式整路跳过，不解析也不调用向量通道）----
    if mode in ("semantic", "hybrid"):
        try:
            provider = await resolve_kb_provider(db, kb)
            result.provider_label = provider.label
            q_vec = embed_batch(provider, [query])[0]
            result.query_dim = len(q_vec)
            # 向量打分走**后端注册表**（`settings.VECTOR_BACKEND`），见 vector_index.py。
            # chunks 传了就用（hybrid 已为 BM25 加载过，不取第二遍），没传后端自己取。
            outcome = await rank_kb(db, kb.id, q_vec, chunks)
            chunks = outcome.chunks
            sem_ranked = [(s, c) for s, c in outcome.ranked if s >= min_score]
            result.stale_count = outcome.stale
            if chunks and outcome.stale == len(chunks):
                msg = (
                    f"知识库「{kb.name}」的 {outcome.stale} 条切片是 "
                    f"{'/'.join(str(d) for d in sorted(outcome.stale_dims)) or '?'} 维"
                    f"（来源：{'、'.join(sorted(outcome.stale_sources))}），当前向量模型"
                    f"（{provider.label}）产出 {len(q_vec)} 维，两者不是同一个向量空间，"
                    "检索必然零命中 —— 请先对该知识库执行「重新向量化」"
                )
                if mode == "semantic":
                    raise EmbeddingError(msg)
                # hybrid：全文路还能兜住结果，但索引失效这件事必须显著带出
                result.warning = f"{msg}（混合模式已回退为纯全文检索结果）"
            elif outcome.stale:
                result.warning = (
                    f"已跳过 {outcome.stale} 条与当前向量模型维度不符的切片（索引处于半迁移状态，"
                    "这部分内容检索不到），建议重新向量化"
                )
        except EmbeddingError as exc:
            if mode == "semantic":
                raise
            # hybrid：解析失败（配置被删/停用/缺 key）或远端 embeddings 挂掉，语义路
            # 让位给全文路——结果还能出，但"语义路为什么不可用"必须显式带出
            result.warning = f"语义路不可用（{exc}）；混合模式已回退为纯全文检索结果"
        sem_ranked.sort(key=lambda x: x[0], reverse=True)
        sem_ranked = sem_ranked[:recall_n]

    # ---- 全文路（semantic 模式跳过）----
    if mode in ("fulltext", "hybrid"):
        # 这个分支下 chunks 必然已加载（见上面的取数判据）；用 `or []` 只是让"取不到"
        # 退化成"零命中"而不是 TypeError——检索挂掉比少几条结果严重得多。
        rows_for_bm = chunks or []
        scores = bm25_scores(query, [c.content for c in rows_for_bm])
        bm_ranked = [
            (s, c)
            for s, c in sorted(zip(scores, rows_for_bm), key=lambda x: x[0], reverse=True)
            if s > 0
        ][:recall_n]

    # 扫描条数在这里才定得下来：semantic 模式下要等后端取完数才知道（见上面注释）。
    # 它进响应、页面印"扫描 N 条切片"，所以不能拿"召回数"顶替。
    result.scanned = len(chunks or [])

    # ---- 排序（单路直取；hybrid 走 RRF 融合）----
    if mode == "semantic":
        ordered: list[tuple[float, KBChunk, float | None, float | None]] = [
            (s, c, s, None) for s, c in sem_ranked
        ]
    elif mode == "fulltext":
        ordered = [(s, c, None, s) for s, c in bm_ranked]
    else:
        fused: dict[int, dict[str, Any]] = {}
        for rank, (s, c) in enumerate(sem_ranked):
            e = fused.setdefault(c.id, {"chunk": c, "sem": None, "bm": None, "rrf": 0.0})
            e["sem"] = s
            e["rrf"] += 1.0 / (RRF_K + rank + 1)
        for rank, (s, c) in enumerate(bm_ranked):
            e = fused.setdefault(c.id, {"chunk": c, "sem": None, "bm": None, "rrf": 0.0})
            e["bm"] = s
            e["rrf"] += 1.0 / (RRF_K + rank + 1)
        ordered = [
            (e["rrf"], e["chunk"], e["sem"], e["bm"]) for e in fused.values()
        ]
        ordered.sort(key=lambda x: x[0], reverse=True)

    # ---- 重排（可选位）：只影响顺序与 score，不影响候选集 ----
    rerank_applied = False
    if rerank_provider is not None and ordered:
        try:
            docs = [c.content for _, c, _, _ in ordered]
            pairs = rerank_documents(rerank_provider, query, docs, top_n=len(ordered))
            reordered = []
            for orig_idx, rel in pairs:
                score, c, sem, bm = ordered[orig_idx]
                reordered.append((rel, c, sem, bm))
            ordered = reordered
            rerank_applied = True
        except RerankError as exc:
            result.warning = (result.warning + "；" if result.warning else "") + (
                f"重排失败已跳过（{exc}），当前排序为检索融合序"
            )
    result.rerank_applied = rerank_applied

    top = ordered[:top_k]
    doc_ids = {c.doc_id for _, c, _, _ in top}
    names: dict[int, str] = {}
    if doc_ids:
        rows = await db.execute(
            select(KBDocument.id, KBDocument.filename).where(KBDocument.id.in_(doc_ids))
        )
        names = {i: fn for i, fn in rows.all()}

    result.hits = [
        {
            "chunk_id": c.id,
            "doc_id": c.doc_id,
            "seq": c.seq,
            "content": c.content,
            "score": round(float(score), 4),
            "semantic_score": round(float(sem), 4) if sem is not None else None,
            "bm25_score": round(float(bm), 4) if bm is not None else None,
            "doc_name": names.get(c.doc_id, ""),
        }
        for score, c, sem, bm in top
    ]
    return result


def cap_rag_hits(hits: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """按序取命中，直到累计正文超过 max_chars，返回保留的前缀。

    第一条无论如何保留（单条超限的长切片仍有价值）；截断只发生在"再放一条就超"
    的边界上。编号（[n]）由调用方在截断**之后**统一分配，保证上下文里的 [n] 与
    引用列表一一对应——先编号后截断会出现"模型引用了它没见过的 [n]"。
    """
    kept: list[dict[str, Any]] = []
    total = 0
    for h in hits:
        n = len(h.get("content") or "")
        if kept and total + n > max_chars:
            break
        kept.append(h)
        total += n
    return kept


def build_rag_context(hits: list[dict[str, Any]], start: int = 1) -> str:
    """把检索命中拼成可注入 system_prompt 的上下文段落。

    `start` 支持跨知识库的全局编号：对话链路对多个库连续编号，上下文里的 [n] 与
    引用来源列表一一对应，模型才能用 [n] 标注出处、用户才能核对。
    """
    if not hits:
        return ""
    blocks = []
    for i, h in enumerate(hits, start):
        source = h.get("doc_name") or f"文档{h['doc_id']}"
        blocks.append(f"[{i}]（{source} · score={h['score']}）\n{h['content']}")
    return "\n\n".join(blocks)


# ==================== 父子分块 + 跨库融合（阶段二） ====================
async def expand_to_parents(
    db: AsyncSession, hits: list[dict[str, Any]], span: int = 3
) -> list[dict[str, Any]]:
    """父子分块（轻量实现，零迁移）：检索与排序发生在**子块**粒度（现有切片），
    命中后把同一**父窗口**——同文档内连续 span 个切片——的内容按序拼成父上下文。

    父窗口不需要落库：切片的 doc_id + seq 本身就是坐标，按 (doc_id, seq//span) 分组
    即可重建。同一父窗口命中多个子块时合并为一条（分数取最高）——这正是"子块负责
    找得准、父块负责读得全"的父子分块思想，代价只是每个命中组一条查询。
    """
    if not hits:
        return []
    span = max(1, int(span))
    doc_ids = {h["doc_id"] for h in hits}
    rows = (
        await db.execute(
            select(KBChunk.doc_id, KBChunk.seq, KBChunk.content).where(
                KBChunk.doc_id.in_(doc_ids)
            )
        )
    ).all()
    contents: dict[tuple[int, int], str] = {(d, s): c for d, s, c in rows}

    ordered: list[dict[str, Any]] = []
    seen: dict[tuple[int, int], dict[str, Any]] = {}
    for h in hits:
        key = (h["doc_id"], h["seq"] // span)
        g = seen.get(key)
        if g is not None:
            g["score"] = max(g["score"], h["score"])
            continue
        start = (h["seq"] // span) * span
        parts = [contents.get((h["doc_id"], s), "") for s in range(start, start + span)]
        g = {
            "kb_id": h.get("kb_id"),
            "kb_name": h.get("kb_name") or "",
            "doc_id": h["doc_id"],
            "doc_name": h.get("doc_name") or "",
            "seq": start,
            "chunk_id": h["chunk_id"],
            "score": h["score"],
            "content": "\n".join(p for p in parts if p),
        }
        seen[key] = g
        ordered.append(g)
    return ordered


def fuse_cross_kb(
    per_kb_hits: list[list[dict[str, Any]]], top_k: int
) -> list[dict[str, Any]]:
    """跨库 RRF 融合：各库内部已是各自的混合检索序，但**分数量纲跨库不可比**
    （不同语料规模、不同向量空间），跨库只能比排名——RRF 正是为此设计的。
    chunk_id 是全局主键，直接作融合键；融合分覆盖各库分（调用方只看排序）。"""
    fused: dict[int, dict[str, Any]] = {}
    for hits in per_kb_hits:
        for rank, h in enumerate(hits):
            e = fused.setdefault(h["chunk_id"], {"hit": h, "rrf": 0.0})
            e["rrf"] += 1.0 / (RRF_K + rank + 1)
    out = sorted(fused.values(), key=lambda e: e["rrf"], reverse=True)[:top_k]
    results: list[dict[str, Any]] = []
    for e in out:
        h = dict(e["hit"])
        h["score"] = round(e["rrf"], 4)
        results.append(h)
    return results



# ==================== 重新向量化 ====================
async def revectorize_kb(db: AsyncSession, kb_id: int) -> dict[str, Any]:
    """用知识库当前的向量化通道重算整库向量。

    **all-or-nothing**：先把所有文本算完，全部成功才落库。逐条算逐条写的话，远端在
    第 30 条挂掉就会留下"前 29 条新维度 + 其余老维度"的半迁移索引 —— 而这正是本轮
    要根治的病。中途抛错时 db 尚未被改动（写操作全在算完之后），由 get_db 回滚。

    顺带把上传时向量化失败（status=failed、0 切片）的文档从磁盘原文重新切片：
    否则那些文档除了删掉重传没有任何补救路径。
    """
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    provider = await resolve_kb_provider(db, kb)

    # 取切片走 `vector_index.fetch_chunks`（唯一入口，按 id 升序）：这里曾经自己写了一份
    # `select(KBChunk)...order_by(id)`，与检索路的取数是两份，改一处漏一处。
    chunk_rows = await fetch_chunks(db, kb_id)
    doc_rows = (
        (await db.execute(select(KBDocument).where(KBDocument.kb_id == kb_id))).scalars().all()
    )

    # 有切片的文档不用回磁盘重解析；只补"一条切片都没有"的（上传时向量化就失败了）
    docs_with_chunks = {c.doc_id for c in chunk_rows}
    recovered: list[tuple[KBDocument, list[str]]] = []
    for doc in doc_rows:
        if doc.id in docs_with_chunks:
            continue
        texts = _reslice_document(doc)
        if texts:
            recovered.append((doc, texts))

    texts = [c.content for c in chunk_rows] + [t for _, ts in recovered for t in ts]
    if not texts:
        # 空库：仍然把维度基线写上，让"绑了新配置"这件事落到库里
        kb.embedding_dim = expected_dim(provider)
        await db.flush()
        return {
            "chunk_count": 0,
            "recovered_docs": 0,
            "dim": kb.embedding_dim,
            "provider": provider.label,
        }

    vectors = embed_batch(provider, texts)  # 失败即抛 EmbeddingError，下面一行都不会执行
    dim = len(vectors[0])
    tag = provider.tag

    for c, vec in zip(chunk_rows, vectors):
        c.embedding = json.dumps(vec)
        c.embedding_model = tag
        c.embedding_dim = dim

    cursor = len(chunk_rows)
    for doc, doc_texts in recovered:
        for seq, text in enumerate(doc_texts):
            db.add(
                KBChunk(
                    kb_id=kb_id,
                    doc_id=doc.id,
                    seq=seq,
                    content=text,
                    embedding=json.dumps(vectors[cursor + seq]),
                    embedding_model=tag,
                    embedding_dim=dim,
                )
            )
        cursor += len(doc_texts)
        doc.chunk_count = len(doc_texts)
        doc.status = "done"

    kb.embedding_dim = dim
    await db.flush()
    return {
        "chunk_count": len(texts),
        "recovered_docs": len(recovered),
        "dim": dim,
        "provider": provider.label,
    }


def _reslice_document(doc: KBDocument) -> list[str]:
    """从磁盘原文重新解析并切片。文件不在了就返回空列表（不阻断整库重算）。"""
    return chunk_text(_extract_document_text(doc))


_TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".csv", ".json", ".yml", ".yaml",
    ".log", ".xml", ".html", ".htm",
}


def _extract_document_text(doc: KBDocument) -> str:
    """从磁盘原文提取纯文本。文件不在或解析失败返回空串（不抛）。

    解析器用 ``file_path`` 的后缀，不用展示名：编辑 PDF/DOCX 后 sidecar 是 ``.txt``，
    ``filename`` 仍是原名，按展示名走 pypdf 会把 UTF-8 正文当二进制解。
    """
    import os

    from app.services.docparser import extract_text

    if not doc.file_path or not os.path.isfile(doc.file_path):
        return ""
    try:
        with open(doc.file_path, "rb") as f:
            raw = f.read()
        parse_name = os.path.basename(doc.file_path) or doc.filename
        text, _ = extract_text(raw, parse_name, None)
    except Exception:  # noqa: BLE001  查看/重切都不该因单文件解析失败而整请求炸掉
        return ""
    return text or ""


def _is_plain_text_filename(name: str) -> bool:
    import os

    ext = os.path.splitext(name or "")[1].lower()
    if not ext:
        return True
    return ext in _TEXT_SUFFIXES


async def _join_chunk_text(db: AsyncSession, doc_id: int) -> str:
    rows = (
        await db.execute(
            select(KBChunk.content).where(KBChunk.doc_id == doc_id).order_by(KBChunk.seq)
        )
    ).scalars().all()
    return "\n".join(c for c in rows if c)


async def get_document_content(db: AsyncSession, doc_id: int) -> dict[str, Any]:
    """查看文档正文：优先磁盘原文（无 overlap），没有文件再按 seq 拼接切片。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    text = _extract_document_text(doc)
    source = "file"
    if not text.strip():
        text = await _join_chunk_text(db, doc.id)
        source = "chunks" if text.strip() else "empty"
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "content": text,
        "source": source,
    }


def _persist_edited_text(doc: KBDocument, text: str) -> None:
    """把编辑后的纯文本落到磁盘，好让重新向量化还能从原文补回。

    PDF/DOCX 不能 round-trip：覆盖会毁掉二进制。那些文件改写成同目录 sidecar `.txt`，
    并把 `file_path` 指过去；列表上的 filename 仍显示原名。
    """
    import os

    payload = text.encode("utf-8")
    path = doc.file_path or ""
    directory = os.path.dirname(path) if path else ""
    if not directory:
        from app.config import settings

        directory = os.path.join(settings.UPLOAD_DIR, "kb", str(doc.kb_id))
    os.makedirs(directory, exist_ok=True)
    if path and os.path.isfile(path) and _is_plain_text_filename(os.path.basename(path)):
        with open(path, "wb") as f:
            f.write(payload)
        return
    sidecar = os.path.join(directory, f"doc_{doc.id}_edited.txt")
    with open(sidecar, "wb") as f:
        f.write(payload)
    doc.file_path = sidecar


async def update_document_content(
    db: AsyncSession, doc_id: int, content: str
) -> dict[str, Any]:
    """用新正文重切并重向量化。先算完全部向量再换切片，失败不留半迁移。"""
    doc = await db.get(KBDocument, doc_id)
    if not doc:
        raise NotFoundError("文档不存在")
    text = (content or "").strip()
    if not text:
        raise BadRequestError("文档内容不能为空")
    kb = await db.get(KnowledgeBase, doc.kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")
    try:
        provider = await resolve_kb_provider(db, kb)
    except EmbeddingError as exc:
        raise BadRequestError(f"该知识库的向量化通道不可用：{exc}") from exc

    chunks = chunk_text(text)
    if not chunks:
        raise BadRequestError("文档内容不能为空")
    try:
        vectors = embed_batch(provider, chunks)
    except EmbeddingError as exc:
        raise BadRequestError(f"向量化失败（原文未改）：{exc}") from exc

    # 先落盘：写文件失败时切片还没动；向量已算完，换切片不会半迁移。
    _persist_edited_text(doc, text)

    await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc.id))
    dim = len(vectors[0]) if vectors else None
    for seq, (chunk, vec) in enumerate(zip(chunks, vectors)):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=chunk,
                embedding=json.dumps(vec),
                embedding_model=provider.tag,
                embedding_dim=dim,
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "done"
    if dim and kb.embedding_dim != dim:
        kb.embedding_dim = dim
    await db.flush()
    return {
        "id": doc.id,
        "kb_id": doc.kb_id,
        "filename": doc.filename,
        "status": doc.status,
        "chunk_count": doc.chunk_count,
        "provider": provider.label,
        "dim": dim,
    }
