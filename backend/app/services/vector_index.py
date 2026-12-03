"""语义检索的向量打分：可切换后端的接缝。

职责：给定知识库 + 查询向量 → 按余弦分排序的切片，并由后端自己决定怎么取切片。
`chunks` 是可选提示：传了就用（调用方为跑 BM25 已加载过，避免取两遍），没传后端自己取
（真向量库要下推 SQL、拿不到物化全量切片）。

`BACKENDS` 是唯一注册点，`settings.VECTOR_BACKEND` 选名字，认不出的值响亮报错、绝不静默回退 json
（静默回退会让"配了 pgvector"变成"实际还在全量扫描"且无报错）。当前只注册 `json`。
加新后端 = 实现 `VectorBackend` 协议 + 往 `BACKENDS` 加一项。

json 后端三层策略：
1. numpy 矩阵化（可用时）：一次矩阵乘法出全部余弦，万级切片秒级降毫秒级，存储仍是 JSON、零迁移；
2. 进程内缓存：矩阵按「库 + 指纹」缓存，指纹从切片行现算（增删改换模型都会改变指纹），上限 8 库、超界淘汰最旧；
3. 纯 Python 兜底：numpy 不可用或混维度时逐条余弦。

维度治理：解析失败/维度不符的切片计入 stale（跳过不参评），全失效由 search_kb 决定响亮失败还是回退全文。
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai import KBChunk

try:  # numpy 是 ddddocr 的传递依赖（本机已装）；显式声明见 requirements.txt
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

_CACHE: "OrderedDict[tuple[str, Any], tuple[Any, list[int]]]" = OrderedDict()
_CACHE_MAX_KB = 8


def json_loads(raw: str | None) -> list[float]:
    import json

    return json.loads(raw)


# ==================== 取切片（后端可复用的默认实现）====================
async def fetch_chunks(db: AsyncSession, kb_id: int) -> list[KBChunk]:
    """取一个知识库的**全部**切片，按 id 升序。

    单列出来是因为它此前藏在 `search_kb` 里，于是"取"这件事同时属于调用方和后端，
    谁也说不清换后端时该改哪边。现在它是 json 后端的取数实现，也是调用方为 BM25
    预热、以及 `revectorize_kb` 重建索引时的唯一入口——**别在别处再写一遍这个 select**
    （`tests/test_vector_backend.py` 有源码扫描守卫）。

    **按 id 升序**是刻意的：矩阵缓存的指纹是切片行的有序哈希，无序返回会让同一个库
    在两次查询间拿到不同指纹、缓存永远命中不了。SQLite/MySQL 都不保证无 ORDER BY 的
    返回顺序。
    """
    rows = await db.execute(select(KBChunk).where(KBChunk.kb_id == kb_id).order_by(KBChunk.id))
    return list(rows.scalars().all())


# ==================== 打分结果 ====================
@dataclass
class RankOutcome:
    """一次语义打分的完整结果。

    `chunks` 必须带回：调用方在混合检索里要用它跑 BM25，而"取了多少条"同时是
    响应里的 `scanned`（页面上印着"扫描 N 条切片"）。所以后端不能只回候选——
    那会让 `scanned` 变成"召回数"，与用户理解的不符。
    """

    ranked: list[tuple[float, KBChunk]] = field(default_factory=list)
    chunks: list[KBChunk] = field(default_factory=list)
    stale: int = 0
    stale_dims: set[int] = field(default_factory=set)
    stale_sources: set[str] = field(default_factory=set)


# ==================== 后端协议与注册表 ====================
class VectorBackend(Protocol):
    """向量后端协议。

    实现者只需提供 `name` 与 `rank`。`chunks` 是**可选提示**：传了就用（调用方
    已为全文路加载过），没传就自己取——真向量库在这里下推 SQL，不要退化成
    "先全量加载再算"。
    """

    name: str

    async def rank(
        self,
        db: AsyncSession,
        kb_id: int,
        q_vec: list[float],
        chunks: list[KBChunk] | None = None,
        embedding_model: str | None = None,
    ) -> RankOutcome: ...


class JsonVectorBackend:
    """默认后端：JSON 列存向量 + 进程内矩阵化打分。零依赖、零迁移、可离线。"""

    name = "json"

    async def rank(
        self,
        db: AsyncSession,
        kb_id: int,
        q_vec: list[float],
        chunks: list[KBChunk] | None = None,
        embedding_model: str | None = None,
    ) -> RankOutcome:
        if chunks is None:
            chunks = await fetch_chunks(db, kb_id)
        return await _rank_json(db, kb_id, q_vec, chunks, embedding_model)


#: 唯一注册点。加后端往这里加一项，别在调用方写 if/else。
BACKENDS: dict[str, VectorBackend] = {JsonVectorBackend.name: JsonVectorBackend()}

DEFAULT_BACKEND = JsonVectorBackend.name


def backend(name: str | None = None) -> VectorBackend:
    """按名字取后端；不传则读 `settings.VECTOR_BACKEND`。

    认不出的值**抛 ValueError**，不静默回退默认——见模块 docstring。
    """
    from app.config import settings

    key = (name if name is not None else getattr(settings, "VECTOR_BACKEND", DEFAULT_BACKEND))
    key = (key or DEFAULT_BACKEND).strip().lower()
    got = BACKENDS.get(key)
    if got is None:
        raise ValueError(
            f"未知的向量后端 {key!r}；已注册：{'/'.join(sorted(BACKENDS))}"
            "（VECTOR_BACKEND 配错不会自动回退，否则'我配了 pgvector'会变成'实际还在全量扫描'）"
        )
    return got


async def rank_kb(
    db: AsyncSession,
    kb_id: int,
    q_vec: list[float],
    chunks: list[KBChunk] | None = None,
    *,
    backend_name: str | None = None,
    embedding_model: str | None = None,
) -> RankOutcome:
    """调用方（`search_kb`）的唯一入口：选后端 → 打分。"""
    selected = backend(backend_name)
    if embedding_model is None:
        return await selected.rank(db, kb_id, q_vec, chunks)
    return await selected.rank(db, kb_id, q_vec, chunks, embedding_model=embedding_model)


# ==================== json 后端的矩阵缓存 ====================
def _db_key(db: AsyncSession) -> str:
    """缓存键的库维度：不同连接串（含测试的临时库）互不串台。"""
    try:
        return str(db.get_bind().url)
    except Exception:  # noqa: BLE001  拿不到连接信息就放弃缓存维度
        return ""


def _cache_fingerprint(chunks: list[KBChunk]) -> tuple | None:
    """从**已在手上**的切片行现算指纹：任何增删改/换模型都会改变它。"""
    if not chunks:
        return None
    try:
        digest = hashlib.sha256()
        for chunk in chunks:
            payload = json.dumps(
                (chunk.id, chunk.embedding_model, chunk.embedding_dim, chunk.embedding),
                ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")
            digest.update(len(payload).to_bytes(8, "big"))
            digest.update(payload)
        return len(chunks), max(c.id for c in chunks), digest.digest()
    except Exception:  # noqa: BLE001
        return None


async def _cached_matrix(
    db: AsyncSession, kb_id: int, chunks: list[KBChunk], dim: int,
    embedding_model: str | None,
) -> tuple[list[int], Any] | None:
    """返回 (与矩阵行对齐的 chunk_id 列表, 归一化矩阵)。构不出返回 None（走兜底）。"""
    if _np is None:
        return None
    key = (_db_key(db), kb_id)
    fp = _cache_fingerprint(chunks)
    if fp is None:
        return None
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == (fp, dim, embedding_model):
        _CACHE.move_to_end(key)
        return hit[1]

    ids: list[int] = []
    rows: list[list[float]] = []
    for c in chunks:
        try:
            vec = json_loads(c.embedding or "")
            if len(vec) == dim and (embedding_model is None or c.embedding_model == embedding_model):
                ids.append(c.id)
                rows.append(vec)
        except Exception:  # noqa: BLE001  解析失败的行不进矩阵，由调用方按 stale 统计
            continue
    if not rows:
        return None
    matrix = _np.asarray(rows, dtype=_np.float32)
    norms = _np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    matrix = matrix / norms

    _CACHE[key] = ((fp, dim, embedding_model), (ids, matrix))
    if len(_CACHE) > _CACHE_MAX_KB:
        _CACHE.popitem(last=False)
    return ids, matrix


# ==================== json 后端的打分 ====================
async def _rank_json(
    db: AsyncSession, kb_id: int, q_vec: list[float], chunks: list[KBChunk],
    embedding_model: str | None = None,
) -> RankOutcome:
    stale_dims: set[int] = set()
    stale_sources: set[str] = set()

    def _mark_stale(c: KBChunk, dim: int | None) -> None:
        if dim:
            stale_dims.add(dim)
        stale_sources.add(c.embedding_model or "未知来源")

    matrix_hit = await _cached_matrix(db, kb_id, chunks, len(q_vec), embedding_model)
    if matrix_hit is not None:
        ids, matrix = matrix_hit
        by_id = {c.id: c for c in chunks}
        q = _np.asarray(q_vec, dtype=_np.float32)
        qn = q / (max(_np.linalg.norm(q), 1e-12))
        scores = matrix @ qn
        ranked = sorted(
            ((float(s), by_id[i]) for i, s in zip(ids, scores)), key=lambda x: x[0], reverse=True
        )
        stale = len(chunks) - len(ids)
        if stale:
            kept_ids = set(ids)
            for c in chunks:
                if c.id not in kept_ids:
                    try:
                        _mark_stale(c, len(json_loads(c.embedding or "")))
                    except Exception:  # noqa: BLE001
                        _mark_stale(c, None)
        return RankOutcome(
            ranked=ranked,
            chunks=list(chunks),
            stale=stale,
            stale_dims=stale_dims,
            stale_sources=stale_sources,
        )

    # ---- 纯 Python 兜底：与升级前的行为逐位一致 ----
    ranked_py: list[tuple[float, KBChunk]] = []
    stale = 0
    for c in chunks:
        try:
            vec = json_loads(c.embedding)
        except Exception:  # noqa: BLE001
            stale += 1
            _mark_stale(c, None)
            continue
        if len(vec) != len(q_vec) or (embedding_model is not None and c.embedding_model != embedding_model):
            stale += 1
            _mark_stale(c, len(vec))
            continue
        ranked_py.append((cosine(q_vec, vec), c))
    ranked_py.sort(key=lambda x: x[0], reverse=True)
    return RankOutcome(
        ranked=ranked_py,
        chunks=list(chunks),
        stale=stale,
        stale_dims=stale_dims,
        stale_sources=stale_sources,
    )


async def semantic_rank(
    db: AsyncSession,
    kb_id: int,
    q_vec: list[float],
    chunks: list[KBChunk] | None = None,
) -> tuple[list[tuple[float, KBChunk]], int, set[int], set[str]]:
    """兼容入口：返回（按分降序的 [(score, chunk)]，stale 数，stale 维度集，stale 来源集）。

    **新代码请用 `rank_kb`**——它走注册表，换后端时自动生效。这个 4 元组形态是
    json 后端的历史签名，留着是为了不打断既有调用点与测试；`chunks` 现在可省略
    （省略即自己取），行为与从前逐位一致。
    """
    out = await JsonVectorBackend().rank(db, kb_id, q_vec, chunks)
    return out.ranked, out.stale, out.stale_dims, out.stale_sources


def cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度（兜底路径专用，语义与 embedding.cosine_similarity 一致）。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def reset_cache_for_tests() -> None:
    """测试隔离用：清空矩阵缓存（生产代码不要调用）。"""
    _CACHE.clear()
