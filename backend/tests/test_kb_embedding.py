"""知识库向量化：来源解析 + 维度迁移 + 重新向量化的回归钉。

这一组用例锁的是**静默失效**，不是功能可用性：

1. `cosine_similarity` 对长度不等的向量直接返 0.0 —— 知识库换了向量模型之后，老切片
   不是"排名靠后"而是**永不命中**，且全链路无一处报错。所以维度不一致必须抛出可读错误。
2. 远端 embeddings 失败时若回退 local-hash，库里就混进 256 维向量，表面上"向量化成功"，
   一检索却零命中。所以任何"用不了"的通道都必须报错，不许悄悄降级成本地。
3. 重新向量化必须 all-or-nothing：中途失败还落库的话，留下的正是本轮要根治的半迁移索引。

因此下面既断言"报错了"，也断言"报错时库里一个字节都没变"。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.database import Base
from app.models.ai import KBChunk, KBDocument, KnowledgeBase, LLMConfig
from app.services import embedding as emb
from app.services.embedding import EMBED_DIM, EmbeddingError
from app.services.knowledge import (
    get_document_content,
    IndexGroup,
    kb_index_health,
    resolve_kb_provider,
    revectorize_kb,
    search_kb,
    update_document_content,
    summarize_index,
)

REMOTE_HOST = "emb.example.com"
REMOTE_BASE = f"https://{REMOTE_HOST}/v1"
EMBED_NAME = "text-embedding-3-small"
REMOTE_TAG = f"remote:{REMOTE_HOST}:{EMBED_NAME}"


@pytest_asyncio.fixture
async def maker(tmp_path):
    """文件库而非 :memory:。

    :memory: 在 aiosqlite 下走 StaticPool，所有 session 共用同一条连接，未提交的写入
    也彼此可见 —— 那样就测不出"上传失败到底有没有 commit"。文件库才有真事务隔离。
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'kb.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session


def _vec(dim: int, seed: int) -> list[float]:
    """one-hot 向量：与自己 cos=1，与别的 seed cos=0，命中判定一目了然。"""
    v = [0.0] * dim
    v[seed % dim] = 1.0
    return v


def _fake_remote(dim: int = 1536, fail_on_call: int | None = None):
    """替身远端 embeddings。calls['n'] 记调用次数，用来验证批次与 all-or-nothing。"""
    calls: dict = {"n": 0, "texts": []}

    def inner(provider, texts):
        calls["n"] += 1
        calls["texts"].extend(texts)
        if fail_on_call is not None and calls["n"] == fail_on_call:
            raise EmbeddingError("网关 500 Internal Server Error")
        return [_vec(dim, i) for i, _ in enumerate(texts)]

    return inner, calls


async def _mk_cfg(db, **kw) -> LLMConfig:
    cfg = LLMConfig(
        **{
            "name": "向量网关",
            "provider": "openai",
            "model": "gpt-4o",
            "api_key": "sk-test",
            "base_url": REMOTE_BASE,
            "enabled": 1,
            **kw,
        }
    )
    db.add(cfg)
    await db.flush()
    return cfg


async def _mk_kb(db, *, model: str = "local-hash", cfg_id: int | None = None) -> KnowledgeBase:
    kb = KnowledgeBase(name="研究规范", embedding_model=model, embedding_llm_config_id=cfg_id)
    db.add(kb)
    await db.flush()
    return kb


async def _mk_chunks(db, kb, specs: list[tuple[int, int, str | None]]) -> KBDocument:
    """specs: [(维度, seed, 来源指纹)]，直接按指定维度写向量，模拟换模型前后的库。"""
    doc = KBDocument(kb_id=kb.id, filename="规范.md", file_path="", status="done")
    db.add(doc)
    await db.flush()
    for seq, (dim, seed, tag) in enumerate(specs):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=f"切片{seq}",
                embedding=json.dumps(_vec(dim, seed)),
                embedding_model=tag,
                embedding_dim=dim,
            )
        )
    doc.chunk_count = len(specs)
    await db.flush()
    return doc


# ==================== 来源解析：宁可报错不许降级 ====================
@pytest.mark.asyncio
async def test_no_config_means_local_provider(db):
    kb = await _mk_kb(db)
    provider = await resolve_kb_provider(db, kb)
    assert provider.kind == "local"
    assert provider.tag == "local-hash"


@pytest.mark.asyncio
async def test_bound_config_builds_remote_provider_from_db_credentials(db):
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    provider = await resolve_kb_provider(db, kb)
    assert provider.kind == "remote"
    # 用的是库里那条配置的 base_url + api_key，而不是 .env
    assert provider.base_url == REMOTE_BASE
    assert provider.api_key == "sk-test"
    # 指纹带主机名：同名模型换了网关就是另一个向量空间，必须算"变了"
    assert provider.tag == REMOTE_TAG
    assert "向量网关" in provider.label


@pytest.mark.asyncio
async def test_deleted_config_errors_instead_of_silently_going_local(db):
    """绑的配置没了，绝不能默默退回 local-hash（退回=悄悄换向量空间）。"""
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=99999)
    with pytest.raises(EmbeddingError) as ei:
        await resolve_kb_provider(db, kb)
    assert "已不存在" in str(ei.value)


@pytest.mark.asyncio
async def test_disabled_config_errors(db):
    cfg = await _mk_cfg(db, enabled=0)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    with pytest.raises(EmbeddingError) as ei:
        await resolve_kb_provider(db, kb)
    assert "已停用" in str(ei.value)


@pytest.mark.asyncio
async def test_anthropic_config_rejected(db):
    """Anthropic 只有 /v1/messages，没有 embeddings；放进来只会在远端 404。"""
    cfg = await _mk_cfg(db, name="Claude", provider="claude", base_url="")
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    with pytest.raises(EmbeddingError) as ei:
        await resolve_kb_provider(db, kb)
    assert "embeddings" in str(ei.value)


@pytest.mark.asyncio
async def test_bound_config_with_local_model_name_rejected(db):
    """绑了远端配置却把模型名留成 local-hash：自相矛盾，必须让用户填真模型名。"""
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model="local-hash", cfg_id=cfg.id)
    with pytest.raises(EmbeddingError) as ei:
        await resolve_kb_provider(db, kb)
    assert "embeddings 模型名" in str(ei.value)


@pytest.mark.asyncio
async def test_missing_key_rejected_for_key_required_provider(db):
    cfg = await _mk_cfg(db, api_key="")
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    with pytest.raises(EmbeddingError) as ei:
        await resolve_kb_provider(db, kb)
    assert "api_key" in str(ei.value)


@pytest.mark.asyncio
async def test_remote_failure_does_not_fall_back_to_local(db, monkeypatch):
    """远端挂了就抛错。旧实现在这里回退 local-hash，等于往索引里掺 256 维脏向量。"""
    fake, _ = _fake_remote(fail_on_call=1)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    provider = await resolve_kb_provider(db, kb)
    with pytest.raises(EmbeddingError):
        emb.embed_batch(provider, ["随便一句"])


# ==================== 维度迁移：换模型必须响亮地失败 ====================
@pytest.mark.asyncio
async def test_dimension_mismatch_raises_instead_of_returning_empty(db, monkeypatch):
    """全库都是老维度：这不是"没搜到"，是索引整体失效，必须报"重新向量化"。"""
    fake, _ = _fake_remote(dim=1536)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash"), (EMBED_DIM, 2, "local-hash")])

    with pytest.raises(EmbeddingError) as ei:
        await search_kb(db, kb.id, "最大回撤口径", mode="semantic")
    msg = str(ei.value)
    assert "重新向量化" in msg
    # 报错要能自证：说清老切片多少维、当前模型多少维
    assert "256" in msg and "1536" in msg


@pytest.mark.asyncio
async def test_half_migrated_index_returns_hits_plus_warning(db, monkeypatch):
    """一半新一半旧：新的照常命中，旧的跳过并显式告警，不能装作索引是完整的。"""
    fake, _ = _fake_remote(dim=8)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    # 替身对单条 query 返回 _vec(8, 0)，所以 seed=0 的那条 8 维切片才是真命中
    await _mk_chunks(
        db,
        kb,
        [(8, 0, REMOTE_TAG), (8, 3, REMOTE_TAG), (EMBED_DIM, 1, "local-hash")],
    )

    res = await search_kb(db, kb.id, "最大回撤口径", min_score=0.5)
    assert [h["seq"] for h in res.hits] == [0]
    assert res.scanned == 3
    assert res.stale_count == 1
    assert "半迁移" in res.warning
    assert res.query_dim == 8


@pytest.mark.asyncio
async def test_local_kb_search_still_works(db):
    """没绑配置的老知识库照旧可用（本轮不许把存量库改坏）。"""
    kb = await _mk_kb(db)
    doc = KBDocument(kb_id=kb.id, filename="规范.md", file_path="", status="done")
    db.add(doc)
    await db.flush()
    for seq, text in enumerate(["最大回撤统计口径以复权净值为准", "接口鉴权用 Bearer Token"]):
        db.add(
            KBChunk(
                kb_id=kb.id,
                doc_id=doc.id,
                seq=seq,
                content=text,
                embedding=json.dumps(emb.embed_text(text, model="local-hash")),
                embedding_model="local-hash",
                embedding_dim=EMBED_DIM,
            )
        )
    await db.flush()

    res = await search_kb(db, kb.id, "最大回撤口径", top_k=1)
    assert res.hits and "最大回撤" in res.hits[0]["content"]
    assert res.stale_count == 0 and res.warning == ""


# ==================== 索引健康度 ====================
def test_summarize_index_flags_unknown_source_as_stale():
    """迁移前的老行（指纹 NULL）不能算"同源"——无从证明它同源。"""
    out = summarize_index([IndexGroup(model=None, dim=256, count=4)], provider_tag="local-hash")
    assert out["stale_count"] == 4
    assert out["needs_revectorize"] is True
    assert "零命中" in out["warning"]


def test_summarize_index_same_dim_different_model_still_stale():
    """维度相同但模型不同（都是 1536 维）向量空间照样不通用，只比维度会漏判。"""
    out = summarize_index(
        [IndexGroup(model="remote:a.com:m1", dim=1536, count=3)],
        provider_tag="remote:b.com:m1",
        provider_dim=1536,
    )
    assert out["needs_revectorize"] is True


def test_summarize_index_clean_and_mixed():
    clean = summarize_index([IndexGroup(model="local-hash", dim=256, count=5)], "local-hash", 256)
    assert clean["needs_revectorize"] is False and clean["warning"] == ""

    mixed = summarize_index(
        [IndexGroup(model="local-hash", dim=256, count=2), IndexGroup(model=REMOTE_TAG, dim=8, count=3)],
        REMOTE_TAG,
        8,
    )
    assert mixed["mixed"] is True
    assert mixed["stale_count"] == 2
    assert "半迁移" in mixed["warning"]


@pytest.mark.asyncio
async def test_index_health_reports_provider_error_without_raising(db):
    """列表页要能显示"这个库坏在哪"：解析失败也得返回，不能抛（抛了整页打不开）。"""
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=99999)
    await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")])
    health = await kb_index_health(db, kb)
    assert health["provider_error"] and "已不存在" in health["provider_error"]
    assert health["needs_revectorize"] is True


# ==================== 重新向量化：all-or-nothing ====================
@pytest.mark.asyncio
async def test_revectorize_rewrites_every_chunk_and_kb_dim(db, monkeypatch):
    fake, calls = _fake_remote(dim=8)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")] * 3)

    stats = await revectorize_kb(db, kb.id)
    assert stats["chunk_count"] == 3 and stats["dim"] == 8

    rows = (await db.execute(select(KBChunk).where(KBChunk.kb_id == kb.id))).scalars().all()
    assert {r.embedding_dim for r in rows} == {8}
    assert {r.embedding_model for r in rows} == {REMOTE_TAG}
    assert all(len(json.loads(r.embedding)) == 8 for r in rows)
    assert kb.embedding_dim == 8
    # 重算完索引就该判"干净"，否则界面上告警永远消不掉
    health = await kb_index_health(db, kb)
    assert health["needs_revectorize"] is False


@pytest.mark.asyncio
async def test_revectorize_midway_failure_leaves_index_untouched(db, monkeypatch):
    """第二批挂掉：一条都不许落库。

    逐条算逐条写的实现会留下"前 32 条新维度 + 其余老维度"的半迁移索引 —— 而半迁移
    索引恰恰是本轮要根治的病，所以这里按 40 条（跨两批）来卡。
    """
    fake, calls = _fake_remote(dim=8, fail_on_call=2)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")] * 40)
    before = {
        r.id: (r.embedding, r.embedding_model, r.embedding_dim)
        for r in (await db.execute(select(KBChunk).where(KBChunk.kb_id == kb.id))).scalars().all()
    }

    with pytest.raises(EmbeddingError):
        await revectorize_kb(db, kb.id)

    assert calls["n"] == 2  # 真的跨了两批，不是第一批就挂
    after = {
        r.id: (r.embedding, r.embedding_model, r.embedding_dim)
        for r in (await db.execute(select(KBChunk).where(KBChunk.kb_id == kb.id))).scalars().all()
    }
    assert after == before
    assert kb.embedding_dim is None


@pytest.mark.asyncio
async def test_revectorize_recovers_failed_document_from_disk(db, tmp_path, monkeypatch):
    """上传时向量化失败的文档（0 切片）靠重新向量化补回，否则只能删了重传。"""
    fake, _ = _fake_remote(dim=8)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    src = tmp_path / "规范.md"
    src.write_text("最大回撤统计口径以复权净值为准\n\n基金经理任期回报需按季度年化", encoding="utf-8")
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    doc = KBDocument(
        kb_id=kb.id, filename="规范.md", file_path=str(src), status="failed", chunk_count=0
    )
    db.add(doc)
    await db.flush()

    stats = await revectorize_kb(db, kb.id)
    assert stats["recovered_docs"] == 1 and stats["chunk_count"] >= 1
    rows = (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all()
    assert rows and all(r.embedding_dim == 8 for r in rows)
    assert doc.status == "done" and doc.chunk_count == len(rows)


# ==================== 上传失败必须留痕 ====================
@pytest.mark.asyncio
async def test_upload_failure_persists_failed_doc(maker, tmp_path, monkeypatch):
    """Accepted upload stays visible after the background embedding fails."""
    import io

    from fastapi import UploadFile

    from app.api.v1.knowledge import upload_document
    from app.config import settings
    from app.services import kb_ingest

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(kb_ingest, "async_session_maker", maker)
    fake, _ = _fake_remote(fail_on_call=1)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)

    async with maker() as db:
        cfg = await _mk_cfg(db)
        kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
        await db.commit()
        kb_id = kb.id

    async with maker() as db:
        upload = UploadFile(filename="guide.md", file=io.BytesIO(b"indexed text"))
        response = await upload_document(kb_id, file=upload, _=None, db=db)
        assert response["data"]["status"] == "pending"
        doc_id = response["data"]["id"]

    async with maker() as db:
        assert await kb_ingest.claim_next(db) == doc_id
    await kb_ingest.process_document(doc_id)

    async with maker() as db:
        docs = (await db.execute(select(KBDocument).where(KBDocument.kb_id == kb_id))).scalars().all()
        assert len(docs) == 1
        assert docs[0].status == "failed"
        assert "500 Internal Server Error" in docs[0].ingest_error
        chunks = (await db.execute(select(KBChunk).where(KBChunk.kb_id == kb_id))).scalars().all()
        assert chunks == []


@pytest.mark.asyncio
async def test_delete_base_removes_chunks(maker):
    """删知识库必须连切片一起删干净。

    留下孤儿切片不是"占点空间"这么轻：`KBChunk.kb_id` 只有 DB 级 ondelete=CASCADE，
    而 SQLite 默认不开 foreign_keys 约束，ORM 侧 KBChunk 也没挂 relationship —— 光
    `db.delete(kb)` 会把切片全留在库里。而 SQLite 的 id 是会复用的：下次新建的知识库
    拿到同一个 kb_id，就凭空继承了这批来源不明维度不明的向量。那正是本轮要根治的
    静默零命中，只不过换成了"没人动过配置也会中"的版本。

    本机实测过一次：取证脚本删掉知识库后，5 条 32 维切片还挂在 kb_id=1 上。
    """
    from app.api.v1.knowledge import delete_base

    async with maker() as db:
        kb = await _mk_kb(db)
        await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash"), (EMBED_DIM, 2, "local-hash")])
        await db.commit()
        kb_id = kb.id

    async with maker() as db:
        assert (await db.execute(select(KBChunk))).scalars().all() != []
        await delete_base(kb_id, _=None, db=db)
        await db.commit()

    async with maker() as db:
        assert (await db.execute(select(KnowledgeBase))).scalars().all() == []
        assert (await db.execute(select(KBDocument))).scalars().all() == []
        assert (await db.execute(select(KBChunk))).scalars().all() == []


# ==================== 文档查看 / 编辑 ====================
@pytest.mark.asyncio
async def test_get_document_prefers_disk_over_chunks(db, tmp_path):
    """磁盘原文在时不要用切片拼（切片 overlap 会重复）。"""
    src = tmp_path / "规范.md"
    src.write_text("磁盘上的完整正文", encoding="utf-8")
    kb = await _mk_kb(db)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash"), (EMBED_DIM, 2, "local-hash")])
    doc.file_path = str(src)
    await db.flush()

    out = await get_document_content(db, doc.id)
    assert out["content"] == "磁盘上的完整正文"
    assert out["source"] == "file"
    assert out["filename"] == "规范.md"



@pytest.mark.asyncio
async def test_get_document_falls_back_to_chunks(db):
    """文件没了才按 seq 拼接切片。"""
    kb = await _mk_kb(db)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash"), (EMBED_DIM, 2, "local-hash")])
    doc.file_path = ""
    await db.flush()

    out = await get_document_content(db, doc.id)
    assert out["source"] == "chunks"
    assert out["content"] == "切片0\n切片1"



@pytest.mark.asyncio
async def test_update_document_rewrites_chunks_and_plain_file(db, tmp_path):
    src = tmp_path / "规范.md"
    src.write_text("旧正文", encoding="utf-8")
    kb = await _mk_kb(db)
    doc = KBDocument(kb_id=kb.id, filename="规范.md", file_path=str(src), status="done", chunk_count=1)
    db.add(doc)
    await db.flush()
    db.add(
        KBChunk(
            kb_id=kb.id,
            doc_id=doc.id,
            seq=0,
            content="旧切片",
            embedding=json.dumps(_vec(EMBED_DIM, 1)),
            embedding_model="local-hash",
            embedding_dim=EMBED_DIM,
        )
    )
    await db.flush()

    out = await update_document_content(db, doc.id, "新的完整正文")
    assert out["status"] == "done"
    assert out["chunk_count"] >= 1
    assert src.read_text(encoding="utf-8") == "新的完整正文"
    rows = (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id).order_by(KBChunk.seq))).scalars().all()
    assert rows and all("新的完整正文" in r.content or r.content in "新的完整正文" for r in rows)
    assert all(r.embedding_model == "local-hash" for r in rows)



@pytest.mark.asyncio
async def test_update_document_embed_failure_leaves_old_chunks(db, monkeypatch):
    from app.core.exceptions import BadRequestError

    fake, _ = _fake_remote(fail_on_call=1)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")])
    before = {
        r.id: (r.content, r.embedding, r.embedding_model)
        for r in (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all()
    }

    with pytest.raises(BadRequestError) as ei:
        await update_document_content(db, doc.id, "这段永远向量化不了")
    assert "原文未改" in str(ei.value)

    after = {
        r.id: (r.content, r.embedding, r.embedding_model)
        for r in (await db.execute(select(KBChunk).where(KBChunk.doc_id == doc.id))).scalars().all()
    }
    assert after == before



@pytest.mark.asyncio
async def test_update_document_pdf_writes_sidecar_not_original(db, tmp_path):
    pdf = tmp_path / "手册.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake-binary")
    kb = await _mk_kb(db)
    doc = KBDocument(kb_id=kb.id, filename="手册.pdf", file_path=str(pdf), status="done", chunk_count=0)
    db.add(doc)
    await db.flush()

    await update_document_content(db, doc.id, "编辑后的纯文本")
    assert pdf.read_bytes() == b"%PDF-1.4 fake-binary"
    sidecar = tmp_path / f"doc_{doc.id}_edited.txt"
    assert sidecar.is_file()
    assert sidecar.read_text(encoding="utf-8") == "编辑后的纯文本"
    assert doc.file_path == str(sidecar)
    assert doc.filename == "手册.pdf"

    viewed = await get_document_content(db, doc.id)
    assert viewed["source"] == "file"
    assert viewed["content"] == "编辑后的纯文本"
    assert viewed["filename"] == "手册.pdf"



@pytest.mark.asyncio
async def test_update_document_rejects_empty(db):
    from app.core.exceptions import BadRequestError

    kb = await _mk_kb(db)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")])
    with pytest.raises(BadRequestError):
        await update_document_content(db, doc.id, "   ")


@pytest.mark.asyncio
async def test_get_document_route_rejects_kb_mismatch(db):
    from app.api.v1.knowledge import get_document
    from app.core.exceptions import NotFoundError

    kb = await _mk_kb(db)
    other = await _mk_kb(db)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 1, "local-hash")])
    with pytest.raises(NotFoundError):
        await get_document(other.id, doc.id, _=None, db=db)


@pytest.mark.asyncio
@pytest.mark.parametrize("tags", [["remote:old.example.com:other"], [REMOTE_TAG, "remote:old.example.com:other", None]])
async def test_search_rejects_same_dimension_vectors_from_other_models(db, monkeypatch, tags):
    fake, _ = _fake_remote(dim=8)
    monkeypatch.setattr(emb, "_embed_remote_batch", fake)
    cfg = await _mk_cfg(db)
    kb = await _mk_kb(db, model=EMBED_NAME, cfg_id=cfg.id)
    await _mk_chunks(db, kb, [(8, 0, tag) for tag in tags])
    if REMOTE_TAG not in tags:
        with pytest.raises(EmbeddingError, match="重新向量化"):
            await search_kb(db, kb.id, "q", mode="semantic")
    else:
        result = await search_kb(db, kb.id, "q", mode="semantic")
        assert len(result.hits) == 1
        assert result.stale_count == 2
        assert result.scanned == 3
        assert "来源或维度" in result.warning


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["search", "revectorize", "update"])
async def test_async_knowledge_operations_run_embedding_off_event_loop(db, monkeypatch, operation):
    import threading
    import app.services.knowledge as service

    loop_thread = threading.get_ident()
    worker_threads = []
    original = service.embed_batch

    def record_thread(provider, texts):
        worker_threads.append(threading.get_ident())
        return original(provider, texts)

    monkeypatch.setattr(service, "embed_batch", record_thread)
    kb = await _mk_kb(db)
    doc = await _mk_chunks(db, kb, [(EMBED_DIM, 0, "local-hash")])
    if operation == "search":
        await search_kb(db, kb.id, "q", mode="semantic")
    elif operation == "revectorize":
        await revectorize_kb(db, kb.id)
    else:
        monkeypatch.setattr(service, "_persist_edited_text", lambda *args: None)
        await update_document_content(db, doc.id, "new content")
    assert worker_threads
    assert all(thread != loop_thread for thread in worker_threads)
