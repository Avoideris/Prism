"""RAG answers must synthesize existing citations, never display fake tool calls."""
import json
import sys

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1.ai.uploads import ChatIn
from app.database import Base
from app.models.ai import ChatMessage, ChatSession, KBChunk, KBDocument, KnowledgeBase, LLMConfig
from app.models.system import User
from app.services.embedding import embed_text

import app.api.v1.ai.chat as _chat_import  # noqa: F401
chat_mod = sys.modules["app.api.v1.ai.chat"]

FAKE_CALL = '<｜｜DSML｜｜ invoke name="knowledge_search">query</｜｜DSML｜｜ invoke>'
ANSWER = 'HTTP assertions should check status and response content [1].'


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rag.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr('app.database.async_session_maker', maker)
    async with maker() as db:
        user = User(username='rag-user', email='rag@example.com', hashed_password='x')
        cfg = LLMConfig(name='fake', provider='openai', model='fake-model', api_key='key', base_url='https://example.com/v1', enabled=1, is_default=1)
        db.add_all([user, cfg])
        await db.flush()
        session = ChatSession(user_id=user.id, title='test', llm_config_id=cfg.id)
        kb = KnowledgeBase(name='API guide', embedding_model='local-hash')
        db.add_all([session, kb])
        await db.flush()
        doc = KBDocument(kb_id=kb.id, filename='guide.txt', file_path='/not-used', status='done')
        db.add(doc)
        await db.flush()
        content = 'HTTP request assertions should check status and response content'
        db.add(KBChunk(kb_id=kb.id, doc_id=doc.id, seq=0, content=content,
                       embedding=json.dumps(embed_text(content)), embedding_model='local-hash', embedding_dim=256))
        await db.commit()
    yield maker, user, session.id, kb.id, cfg
    await engine.dispose()


def _frames(chunks):
    frames=[]
    for chunk in chunks:
        data=chunk.removeprefix('data: ').strip()
        frames.append(data if data=='[DONE]' else json.loads(data))
    return frames


@pytest.mark.asyncio
async def test_stream_retries_fake_tool_call_before_any_answer_is_visible(env, monkeypatch):
    maker, user, session_id, kb_id, cfg = env
    async with maker() as db:
        db.add(ChatMessage(session_id=session_id, role='user', content='HTTP assertions'))
        await db.commit()
    prompts=[]
    async def fake_stream(db, model, messages, diag, *, fallback_on_all_failed=True):
        prompts.append(messages[0]['content'])
        diag.update({'succeeded':'fake','model':'fake-model','attempts':[{'ok':True}]})
        if len(prompts)==1:
            yield 'I will search again.'
            yield FAKE_CALL
        else:
            yield ANSWER
    monkeypatch.setattr(chat_mod,'_call_llm_stream_failover',fake_stream)
    payload=ChatIn(session_id=session_id,content='HTTP assertions',ref_kbs=[kb_id],stream=True)
    frames=_frames([x async for x in chat_mod._stream_chat(session_id=session_id,cfg=cfg,payload=payload,user_id=user.id)])
    visible=''.join(f['txt'] for f in frames if isinstance(f,dict) and 'txt' in f)
    assert visible==ANSWER
    assert len(prompts)==2
    assert 'no tools' in prompts[0].lower()
    assert 'knowledge_search' not in visible
    assert any('citations' in f and f['citations'] for f in frames if isinstance(f,dict))
    async with maker() as db:
        saved=(await db.execute(select(ChatMessage).where(ChatMessage.session_id==session_id,ChatMessage.role=='assistant'))).scalars().all()
        assert saved[-1].content==ANSWER


@pytest.mark.asyncio
async def test_nonstream_retries_and_persists_synthesized_reply(env, monkeypatch):
    maker, user, session_id, kb_id, cfg = env
    prompts=[]
    async def fake_call(db, model, messages, diag):
        prompts.append(messages[0]['content'])
        diag.update({'succeeded':'fake','model':'fake-model','attempts':[{'ok':True}]})
        return ('Thinking... '+FAKE_CALL if len(prompts)==1 else ANSWER), cfg
    monkeypatch.setattr(chat_mod,'_call_llm_failover',fake_call)
    async with maker() as db:
        response=await chat_mod.chat(ChatIn(session_id=session_id,content='HTTP assertions',ref_kbs=[kb_id],stream=False),current=user,db=db)
    assert response['data']['reply']==ANSWER
    assert len(prompts)==2
    async with maker() as db:
        saved=(await db.execute(select(ChatMessage).where(ChatMessage.session_id==session_id,ChatMessage.role=='assistant'))).scalars().all()
        assert saved[-1].content==ANSWER


@pytest.mark.asyncio
async def test_two_fake_tool_replies_become_explicit_failure_not_saved_markup(env, monkeypatch):
    maker,user,session_id,kb_id,cfg=env
    async def fake_call(db,model,messages,diag):
        diag.update({'succeeded':'fake','model':'fake-model','attempts':[{'ok':True}]})
        return FAKE_CALL,cfg
    monkeypatch.setattr(chat_mod,'_call_llm_failover',fake_call)
    async with maker() as db:
        result=await chat_mod.chat(ChatIn(session_id=session_id,content='HTTP assertions',ref_kbs=[kb_id],stream=False),current=user,db=db)
    assert 'knowledge_search' not in result['data']['reply']
    assert 'unable to synthesize' in result['data']['reply'].lower()
    async with maker() as db:
        session=await db.get(ChatSession,session_id)
        assert session.generation_status=='failed'


@pytest.mark.asyncio
async def test_invalid_old_assistant_markup_not_replayed_to_model(env):
    maker,user,session_id,kb_id,cfg=env
    async with maker() as db:
        db.add(ChatMessage(session_id=session_id,role='assistant',content=FAKE_CALL))
        await db.commit()
        messages,citations=await chat_mod._build_chat_messages(db,session_id,content='HTTP assertions',ref_skills=[],files=[],ref_kbs=[kb_id],top_k=2)
    assert citations
    assert not any('knowledge_search' in m['content'] for m in messages)


@pytest.mark.asyncio
async def test_stream_repeated_fake_tool_call_is_explicit_failure(env, monkeypatch):
    maker,user,session_id,kb_id,cfg=env
    async with maker() as db:
        db.add(ChatMessage(session_id=session_id,role='user',content='HTTP assertions'))
        await db.commit()
    attempts=[]
    async def fake_stream(db,model,messages,diag,*,fallback_on_all_failed=True):
        attempts.append(1)
        diag.update({'succeeded':'fake','model':'fake-model','attempts':[{'ok':True}]})
        yield FAKE_CALL
    monkeypatch.setattr(chat_mod,'_call_llm_stream_failover',fake_stream)
    frames=_frames([x async for x in chat_mod._stream_chat(
        session_id=session_id,cfg=cfg,user_id=user.id,
        payload=ChatIn(session_id=session_id,content='HTTP assertions',ref_kbs=[kb_id],stream=True),
    )])
    visible=''.join(f['txt'] for f in frames if isinstance(f,dict) and 'txt' in f)
    assert len(attempts)==2
    assert 'unable to synthesize' in visible.lower()
    assert 'knowledge_search' not in visible
    async with maker() as db:
        session=await db.get(ChatSession,session_id)
        assert session.generation_status=='failed'
        saved=(await db.execute(select(ChatMessage).where(ChatMessage.session_id==session_id,ChatMessage.role=='assistant'))).scalars().all()
        assert saved[-1].content==visible
