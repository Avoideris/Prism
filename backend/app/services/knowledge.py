"""知识库检索服务：语义检索 + 命中片段构造。

从 knowledge 路由下沉，供「AI 对话 RAG 引用」与「检索测试」复用，避免检索逻辑散落。
底层向量化仍是 app.services.embedding 的 local-hash（后续可替换为真实向量库）。
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.ai import KBChunk, KnowledgeBase
from app.services.embedding import cosine_similarity, embed_text


async def search_kb(
    db: AsyncSession,
    kb_id: int,
    query: str,
    top_k: int = 5,
    min_score: float = 0.0,
) -> list[dict[str, Any]]:
    """对指定知识库做语义检索，返回 top_k 命中片段（含 content/score/doc_id）。

    策略与 knowledge 路由一致：query 向量化后与库内全部切片算余弦，取 top_k。
    过滤掉低于 min_score 的弱命中，避免噪声进入 RAG 上下文。
    """
    kb = await db.get(KnowledgeBase, kb_id)
    if not kb:
        raise NotFoundError("知识库不存在")

    q_vec = embed_text(query, model=kb.embedding_model)

    result = await db.execute(select(KBChunk).where(KBChunk.kb_id == kb_id))
    chunks = result.scalars().all()

    scored = []
    for c in chunks:
        try:
            vec = json.loads(c.embedding)
        except Exception:  # noqa: BLE001
            continue
        score = cosine_similarity(q_vec, vec)
        if score >= min_score:
            scored.append((score, c))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:top_k]
    return [
        {
            "chunk_id": c.id,
            "doc_id": c.doc_id,
            "seq": c.seq,
            "content": c.content,
            "score": round(float(score), 4),
        }
        for score, c in top
    ]


def build_rag_context(hits: list[dict[str, Any]]) -> str:
    """把检索命中拼成可注入 system_prompt 的上下文段落。"""
    if not hits:
        return ""
    blocks = []
    for i, h in enumerate(hits, 1):
        blocks.append(f"[{i}] (score={h['score']}, 文档{h['doc_id']})\n{h['content']}")
    return "\n\n".join(blocks)
