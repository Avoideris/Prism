"""知识库检索服务：向量化来源解析 + 语义检索 + 索引健康度 + 重新向量化。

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

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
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
from app.services.llm_presets import protocol_of, requires_key, resolve_base_url
from app.services.llm_credentials import has_api_key, read_api_key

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


# ==================== 语义检索 ====================
@dataclass
class KBSearchResult:
    """检索结果 + 索引状态。

    `hits` 之外还回 `warning`/`stale_count`，是因为"命中变少"和"索引半迁移"在只看
    hits 的调用方眼里长得一模一样，必须把后者显式带出去。
    """

    hits: list[dict[str, Any]] = field(default_factory=list)
    query_dim: int = 0
    stale_count: int = 0
    scanned: int = 0
    warning: str = ""
    provider_label: str = ""


async def search_kb(
    db: AsyncSession,
    kb_id: int,
    query: str,
    top_k: int = 5,
    min_score: float = 0.0,
) -> KBSearchResult:
    """对指定知识库做语义检索，返回 top_k 命中片段（含 content/score/doc_id）。

    query 用**知识库当前的向量化通道**编码，再与库内切片算余弦，取 top_k；
    低于 min_score 的弱命中丢掉，避免噪声进 RAG 上下文。

    维度不一致的切片会被跳过并计入 `stale_count`：算它们只会得到 0.0，混进结果里
    反而会挤掉真命中。**全部不一致**时抛 `EmbeddingError` —— 那已经不是"没搜到"，
    而是索引整体失效，必须让用户看到"请重新向量化"，不能回一个空列表了事。
    """
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    provider = await resolve_kb_provider(db, kb)
    q_vec = embed_batch(provider, [query])[0]

    result = await db.execute(select(KBChunk).where(KBChunk.kb_id == kb_id))
    chunks = result.scalars().all()

    scored: list[tuple[float, KBChunk]] = []
    stale = 0
    stale_dims: set[int] = set()
    stale_sources: set[str] = set()
    for c in chunks:
        try:
            vec = json.loads(c.embedding)
        except Exception:  # noqa: BLE001
            stale += 1
            stale_sources.add(c.embedding_model or "未知来源")
            continue
        if len(vec) != len(q_vec):
            stale += 1
            stale_dims.add(len(vec))
            stale_sources.add(c.embedding_model or "未知来源")
            continue
        score = cosine_similarity(q_vec, vec)
        if score >= min_score:
            scored.append((score, c))

    if chunks and stale == len(chunks):
        raise EmbeddingError(
            f"知识库「{kb.name}」的 {stale} 条切片是 "
            f"{'/'.join(str(d) for d in sorted(stale_dims)) or '?'} 维"
            f"（来源：{'、'.join(sorted(stale_sources))}），当前向量模型"
            f"（{provider.label}）产出 {len(q_vec)} 维，两者不是同一个向量空间，"
            "检索必然零命中 —— 请先对该知识库执行「重新向量化」"
        )

    warning = ""
    if stale:
        warning = (
            f"已跳过 {stale} 条与当前向量模型维度不符的切片（索引处于半迁移状态，"
            "这部分内容检索不到），建议重新向量化"
        )

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:top_k]
    return KBSearchResult(
        hits=[
            {
                "chunk_id": c.id,
                "doc_id": c.doc_id,
                "seq": c.seq,
                "content": c.content,
                "score": round(float(score), 4),
            }
            for score, c in top
        ],
        query_dim=len(q_vec),
        stale_count=stale,
        scanned=len(chunks),
        warning=warning,
        provider_label=provider.label,
    )


def build_rag_context(hits: list[dict[str, Any]]) -> str:
    """把检索命中拼成可注入 system_prompt 的上下文段落。"""
    if not hits:
        return ""
    blocks = []
    for i, h in enumerate(hits, 1):
        blocks.append(f"[{i}] (score={h['score']}, 文档{h['doc_id']})\n{h['content']}")
    return "\n\n".join(blocks)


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

    chunk_rows = (
        (await db.execute(select(KBChunk).where(KBChunk.kb_id == kb_id).order_by(KBChunk.id)))
        .scalars()
        .all()
    )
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
    import os

    from app.services.docparser import extract_text

    if not doc.file_path or not os.path.isfile(doc.file_path):
        return []
    try:
        with open(doc.file_path, "rb") as f:
            raw = f.read()
        text, _ = extract_text(raw, doc.filename, None)
    except Exception:  # noqa: BLE001  解析失败不该让整库重算失败
        return []
    return chunk_text(text)
