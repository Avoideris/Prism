"""向量后端接缝（`services/vector_index.py`）的契约测试。

§1.8 的后端部分。这个文件锁的是"**可切换**"这四个字真的成立，而不是注释里的宣称：

1. **注册表是唯一入口**：`settings.VECTOR_BACKEND` 选名字，认不出的值**响亮报错**，
   绝不静默回退 `json`。静默回退会让"我配了 pgvector"变成"实际还在全量扫描"，
   而且没有任何一处报错——这正是本仓最忌讳的病（与 §7.1 坏契约静默降级同源）。
2. **后端自己决定怎么取切片**：这是本轮修的核心。旧签名 `semantic_rank(db, kb_id, q_vec, chunks)`
   收的是**已经物化好的**全量切片，真向量库（pgvector 要下推 `ORDER BY embedding <=> ? LIMIT k`）
   根本换不进来。现在 `chunks` 是可选提示：调用方为 BM25 加载过就传，没传后端自己取。
3. **`chunks` 必须随结果带回**：混合检索要用它跑 BM25，`scanned`（页面印"扫描 N 条切片"）
   也由它定——后端只回候选会让 `scanned` 变成"召回数"，与用户理解的不符。
4. **取切片只有一处**：`fetch_chunks` 是唯一入口，源码扫描守卫挡第二份。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型
from app.database import Base
from app.models.ai import KBChunk, KnowledgeBase
from app.services import knowledge as kbsvc
from app.services import vector_index as vi
from app.services.knowledge import search_kb

APP = Path(__file__).resolve().parents[1] / "app"

DIM = 256  # local-hash 的维度（embedding.EMBED_DIM）


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'vec.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session
    vi.reset_cache_for_tests()


async def _mk_kb_with_chunks(db, seeds: list[int]) -> KnowledgeBase:
    """造一个 local-hash 知识库；`seeds` 只用来生成互不相同的文本。

    向量用**真实的** `embed_text` 产出（256 维），不手搓 one-hot：`search_kb` 会用
    同一个 provider 编码 query，维度对不上就会被整库判成 stale、semantic 模式直接
    抛 EmbeddingError——那样测的就不是接缝而是维度治理了。
    """
    import json

    from app.services.embedding import embed_text

    kb = KnowledgeBase(name="向量后端库", embedding_model="local-hash", embedding_dim=DIM)
    db.add(kb)
    await db.flush()
    for seq, seed in enumerate(seeds):
        text = _text(seed)
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=1,
                seq=seq,
                content=text,
                embedding=json.dumps(embed_text(text)),
                embedding_model="local-hash",
                embedding_dim=DIM,
            )
        )
    await db.flush()
    return kb


def _text(seed: int) -> str:
    return f"第 {seed} 段"


def _vec(seed: int) -> list[float]:
    """查询向量：与切片同源的 local-hash 产出。"""
    from app.services.embedding import embed_text

    return embed_text(_text(seed))


# ==================== 1. 注册表 ====================
def test_default_backend_is_json():
    assert vi.DEFAULT_BACKEND == "json"
    assert vi.backend().name == "json"
    assert "json" in vi.BACKENDS


def test_unknown_backend_name_fails_loudly_and_lists_the_registered_ones():
    """认不出的名字必须报错：静默回退会让"配了 pgvector"变成"实际还在全量扫描"。"""
    with pytest.raises(ValueError) as ei:
        vi.backend("pgvector")
    msg = str(ei.value)
    assert "pgvector" in msg
    assert "json" in msg, "报错要把已注册的后端列出来，否则用户只能猜"


@pytest.mark.parametrize("name", ["JSON", " json ", "Json"])
def test_backend_name_is_normalised(name):
    assert vi.backend(name).name == "json"


def test_settings_actually_selects_the_backend(monkeypatch):
    """`VECTOR_BACKEND` 配错也要响亮报错——这是"配置真的被读"的证明。"""
    from app.config import settings

    monkeypatch.setattr(settings, "VECTOR_BACKEND", "milvus", raising=False)
    with pytest.raises(ValueError):
        vi.backend()

    monkeypatch.setattr(settings, "VECTOR_BACKEND", "json", raising=False)
    assert vi.backend().name == "json"


def test_empty_setting_falls_back_to_default():
    """空串（.env 里写了键没写值）算"没配"，退回默认；这不算错配置。"""
    from app.config import settings

    assert vi.backend("").name == vi.DEFAULT_BACKEND
    assert vi.backend(None).name == vi.DEFAULT_BACKEND
    assert getattr(settings, "VECTOR_BACKEND", None) == "json"


# ==================== 2. rank_kb 真的走注册表 ====================
class _RecordingBackend:
    """假后端：只记录收到了什么、返回什么，不做真算。"""

    name = "fake"

    def __init__(self, *, ranked=None):
        self.seen_chunks = "未调用"
        self.calls = 0
        self._ranked = ranked or []

    async def rank(self, db, kb_id, q_vec, chunks=None, embedding_model=None):
        self.calls += 1
        self.seen_chunks = chunks
        self.seen_embedding_model = embedding_model
        return vi.RankOutcome(ranked=list(self._ranked), chunks=list(chunks or []))


@pytest.fixture
def fake_backend(monkeypatch):
    """注册一个假后端并**让它成为当前选中的后端**。

    必须同时改 `settings.VECTOR_BACKEND`——只改 `BACKENDS` 是不够的：`backend()`
    读的是配置项，光注册名字不会生效（第一版就是这么假绿的）。
    """
    from app.config import settings

    b = _RecordingBackend()
    monkeypatch.setitem(vi.BACKENDS, "fake", b)
    monkeypatch.setattr(settings, "VECTOR_BACKEND", "fake", raising=False)
    return b


@pytest.mark.asyncio
async def test_rank_kb_dispatches_to_the_registered_backend(db, fake_backend):
    kb = await _mk_kb_with_chunks(db, [0, 1])
    out = await vi.rank_kb(db, kb.id, _vec(0), backend_name="fake")
    assert fake_backend.calls == 1
    assert isinstance(out, vi.RankOutcome)


@pytest.mark.asyncio
@pytest.mark.parametrize("use_numpy", [True, False])
async def test_rank_filters_same_dimension_vectors_from_another_model(db, monkeypatch, use_numpy):
    if not use_numpy:
        monkeypatch.setattr(vi, "_np", None)
    kb = await _mk_kb_with_chunks(db, [0, 1])
    rows = await vi.fetch_chunks(db, kb.id)
    rows[1].embedding_model = "remote:other:model"
    await db.flush()

    out = await vi.rank_kb(db, kb.id, _vec(0), rows, embedding_model="local-hash")

    assert out.stale == 1
    assert [chunk.id for _, chunk in out.ranked] == [rows[0].id]
    assert out.stale_sources == {"remote:other:model"}


@pytest.mark.asyncio
async def test_vector_cache_invalidates_when_vector_content_changes_without_length_change(db):
    import json

    kb = await _mk_kb_with_chunks(db, [0, 1])
    rows = await vi.fetch_chunks(db, kb.id)
    q = [1.0] + [0.0] * (DIM - 1)
    rows[0].embedding = json.dumps([0.0, 1.0] + [0.0] * (DIM - 2))
    rows[1].embedding = json.dumps([0.0, 0.0, 1.0] + [0.0] * (DIM - 3))
    await db.flush()
    before = await vi.rank_kb(db, kb.id, q, rows)
    assert before.ranked[0][0] == 0.0

    rows[1].embedding = json.dumps(q)
    await db.flush()
    after = await vi.rank_kb(db, kb.id, q, rows)

    assert after.ranked[0][1].id == rows[1].id
    assert after.ranked[0][0] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_search_kb_honours_a_swapped_backend(db, fake_backend):
    """**可切换**的硬证据：换掉后端，`search_kb` 的结果跟着变，而 `search_kb` 一行没改。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    rows = await vi.fetch_chunks(db, kb.id)
    # 让假后端把第 3 条切片以最高分吐出来（真后端会按余弦排，第 1 条才是命中）
    fake_backend._ranked = [(9.9, rows[2])]

    res = await search_kb(db, kb.id, "任意", mode="semantic", top_k=1)
    assert fake_backend.seen_embedding_model == "local-hash"
    assert [h["chunk_id"] for h in res.hits] == [rows[2].id]
    assert res.hits[0]["semantic_score"] == 9.9


# ==================== 3. 后端自己取数 ====================
@pytest.mark.asyncio
async def test_semantic_mode_does_not_preload_chunks(db, fake_backend):
    """semantic 模式必须让后端自己取——调用方先物化全量就白换 pgvector 了。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    await search_kb(db, kb.id, "任意", mode="semantic")
    assert fake_backend.seen_chunks is None, (
        "调用方在 semantic 模式下预加载了全量切片；换 pgvector 时它下推不了 SQL"
    )


@pytest.mark.asyncio
async def test_hybrid_mode_passes_the_already_loaded_chunks(db, fake_backend):
    """hybrid 模式必须复用调用方为 BM25 加载的那一份，不许取第二遍。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    await search_kb(db, kb.id, "任意", mode="hybrid")
    assert isinstance(fake_backend.seen_chunks, list)
    assert len(fake_backend.seen_chunks) == 3


@pytest.mark.asyncio
async def test_fulltext_mode_never_touches_the_backend(db, fake_backend):
    """全文路与向量通道解耦：向量通道全坏时 fulltext 也要能出结果。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    res = await search_kb(db, kb.id, "第 1 段", mode="fulltext")
    assert fake_backend.calls == 0
    assert res.scanned == 3


@pytest.mark.asyncio
async def test_json_backend_fetches_when_not_given_chunks(db):
    """省略 chunks 时 json 后端自己取，结果与显式传入逐位一致。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    q = _vec(1)

    auto = await vi.rank_kb(db, kb.id, q)
    rows = await vi.fetch_chunks(db, kb.id)
    explicit = await vi.rank_kb(db, kb.id, q, rows)

    assert [c.id for _, c in auto.ranked] == [c.id for _, c in explicit.ranked]
    assert [s for s, _ in auto.ranked] == [s for s, _ in explicit.ranked]
    assert len(auto.chunks) == 3


@pytest.mark.asyncio
async def test_fetch_chunks_is_ordered_by_id(db):
    """按 id 升序是缓存指纹的前提：无序返回会让同一库两次查询指纹不同、永不命中。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2, 3])
    rows = await vi.fetch_chunks(db, kb.id)
    assert [c.id for c in rows] == sorted(c.id for c in rows)


# ==================== 4. chunks / scanned 口径 ====================
@pytest.mark.asyncio
async def test_outcome_carries_chunks_so_the_caller_can_reuse_them(db):
    kb = await _mk_kb_with_chunks(db, [0, 1, 2])
    out = await vi.rank_kb(db, kb.id, _vec(0))
    assert len(out.chunks) == 3, "后端只回候选的话，调用方的 BM25 与 scanned 都会失真"


@pytest.mark.parametrize("mode", ["semantic", "fulltext", "hybrid"])
@pytest.mark.asyncio
async def test_scanned_is_the_number_of_chunks_examined_in_every_mode(db, mode):
    """`scanned` 进响应、页面印"扫描 N 条切片"——三种模式下都必须是全量条数，不是召回数。"""
    kb = await _mk_kb_with_chunks(db, [0, 1, 2, 3, 4])
    res = await search_kb(db, kb.id, "第 2 段", mode=mode, top_k=1)
    assert res.scanned == 5


# ==================== 5. 兼容面与单一来源守卫 ====================
@pytest.mark.asyncio
async def test_semantic_rank_keeps_the_legacy_four_tuple(db):
    """4 元组形态是历史签名，留着是为了不打断既有调用点与测试。"""
    kb = await _mk_kb_with_chunks(db, [0, 1])
    ranked, stale, dims, sources = await vi.semantic_rank(db, kb.id, _vec(0))
    assert len(ranked) == 2 and stale == 0 and dims == set() and sources == set()


def _selects_kbchunk_whole_row(path: Path) -> bool:
    """AST 判定：有没有 `select(KBChunk)`（整行取切片）。

    刻意**不用正则扫原文**：那样连注释里写一句 `select(KBChunk)` 都会误报
    （第一版就是这么红的）。列选择 `select(KBChunk.doc_id, ...)` 不算——那是取字段，
    不是取切片。
    """
    import ast

    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name != "select" or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Name) and first.id == "KBChunk":
            return True
    return False


def test_chunk_fetching_happens_in_exactly_one_module():
    """取切片只有一处实现：两份取数 = 改一处漏一处（`revectorize_kb` 曾经自己写了一份）。"""
    offenders = [
        str(p.relative_to(APP))
        for p in APP.rglob("*.py")
        if "__pycache__" not in p.parts
        and p.name != "vector_index.py"
        and _selects_kbchunk_whole_row(p)
    ]
    assert offenders == [], f"这些文件自己取了切片：{offenders}（请用 vector_index.fetch_chunks）"


def test_ranking_is_only_called_through_the_registry():
    """调用方不许直接 import 具体后端的实现——那就绕过了 `VECTOR_BACKEND` 开关。"""
    text = (APP / "services" / "knowledge.py").read_text(encoding="utf-8")
    assert "JsonVectorBackend" not in text
    assert "semantic_rank" not in text
    assert "rank_kb" in text and "fetch_chunks" in text


def test_registry_is_the_only_place_that_names_backends():
    """加后端只改 `BACKENDS`，不许在调用方写 if/else 分支。"""
    text = (APP / "services" / "vector_index.py").read_text(encoding="utf-8")
    assert re.search(r"^BACKENDS: dict\[str, VectorBackend\] = \{", text, re.M)
