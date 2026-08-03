"""AI 生态 API：大模型配置 CRUD + 会话/消息 + 对话调用。"""
import json
import os
import uuid

import httpx
from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.ai import ChatMessage, ChatSession, LLMConfig
from app.models.system import User
from app.services.knowledge import build_rag_context, search_kb

router = APIRouter(prefix="/ai", tags=["AI 生态"])


# ==================== 供应商预设 ====================
# protocol 决定走哪条调用分支：
# - "openai"    → /chat/completions（OpenAI 兼容，绝大多数国内外供应商与本地推理都属于这类）
# - "anthropic" → /v1/messages
# 新增 OpenAI 兼容供应商只需在此追加一条，_call_llm / _call_llm_stream 无需改动。
LLM_PROVIDER_PRESETS: list[dict] = [
    {
        "value": "openai",
        "label": "OpenAI",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "model_example": "gpt-4o",
        "requires_key": True,
    },
    {
        "value": "claude",
        "label": "Claude（Anthropic）",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model_example": "claude-sonnet-4-20250514",
        "requires_key": True,
    },
    {
        "value": "deepseek",
        "label": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model_example": "deepseek-chat",
        "requires_key": True,
    },
    {
        "value": "qwen",
        "label": "通义千问（阿里云百炼）",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_example": "qwen-plus",
        "requires_key": True,
    },
    {
        "value": "kimi",
        "label": "Kimi（Moonshot）",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "model_example": "moonshot-v1-8k",
        "requires_key": True,
    },
    {
        "value": "glm",
        "label": "智谱 GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_example": "glm-4-plus",
        "requires_key": True,
    },
    {
        "value": "doubao",
        "label": "豆包（火山方舟）",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model_example": "doubao-pro-32k（或接入点 ep-xxx）",
        "requires_key": True,
    },
    {
        "value": "siliconflow",
        "label": "硅基流动",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "model_example": "Qwen/Qwen2.5-7B-Instruct",
        "requires_key": True,
    },
    {
        "value": "openrouter",
        "label": "OpenRouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "model_example": "openai/gpt-4o",
        "requires_key": True,
    },
    {
        "value": "ollama",
        "label": "Ollama（本地）",
        "protocol": "openai",
        "base_url": "http://localhost:11434/v1",
        "model_example": "qwen2.5:7b",
        "requires_key": False,
    },
    {
        "value": "custom",
        "label": "自定义 OpenAI 兼容网关",
        "protocol": "openai",
        "base_url": "",
        "model_example": "填网关支持的模型名",
        "requires_key": False,
    },
]

_PRESETS_BY_VALUE = {p["value"]: p for p in LLM_PROVIDER_PRESETS}


def _preset(cfg: LLMConfig | None) -> dict:
    """按 provider 取预设，未登记的 provider 视为 OpenAI 兼容。"""
    return _PRESETS_BY_VALUE.get((cfg.provider or "").lower() if cfg else "", {})


def _resolve_base_url(cfg: LLMConfig, fallback: str) -> str:
    """base_url 解析：配置里填了就用，否则取供应商预设，最后兜底官方地址。"""
    return (cfg.base_url or _preset(cfg).get("base_url") or fallback).rstrip("/")


def _requires_key(cfg: LLMConfig) -> bool:
    """本地推理/自建网关通常无需 api_key，缺 key 时不应误入降级模式。"""
    return _preset(cfg).get("requires_key", True)


# ==================== 大模型配置 ====================
class LLMConfigIn(BaseModel):
    name: str
    provider: str  # openai / claude / deepseek
    model: str
    api_key: str | None = None
    base_url: str | None = None
    enabled: bool = True
    is_default: bool = False


class LLMConfigOut(BaseModel):
    id: int
    name: str
    provider: str
    model: str
    base_url: str | None
    enabled: bool
    is_default: bool
    # 安全：不返回明文 key，只返回是否已配置
    has_key: bool = False

    class Config:
        from_attributes = True


def _to_llm_out(c: LLMConfig) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "provider": c.provider,
        "model": c.model,
        "base_url": c.base_url,
        "enabled": c.enabled,
        "is_default": c.is_default,
        "has_key": bool(c.api_key),
    }


@router.get("/llm-providers")
async def list_llm_providers(_: User = Depends(get_current_user_dep)):
    """可选供应商预设：前端下拉选项 + 默认 base_url / 模型示例 / 是否必填 key。

    新增 OpenAI 兼容供应商只需改 LLM_PROVIDER_PRESETS，前端自动跟随。
    """
    return {"code": 200, "message": "success", "data": LLM_PROVIDER_PRESETS}


@router.get("/llm-configs")
async def list_llm_configs(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """大模型配置列表（不返回明文 api_key）。"""
    result = await db.execute(select(LLMConfig).order_by(LLMConfig.id.desc()))
    return {
        "code": 200,
        "message": "success",
        "data": [_to_llm_out(c) for c in result.scalars().all()],
    }


@router.post("/llm-configs")
async def create_llm_config(
    data: LLMConfigIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新增大模型配置。设为默认时会取消其他默认项。"""
    if data.is_default:
        rows = await db.execute(select(LLMConfig).where(LLMConfig.is_default.is_(True)))
        for c in rows.scalars().all():
            c.is_default = False

    cfg = LLMConfig(**data.model_dump())
    db.add(cfg)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已创建", "data": _to_llm_out(cfg)}


@router.put("/llm-configs/{cfg_id}")
async def update_llm_config(
    cfg_id: int,
    data: LLMConfigIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新大模型配置。api_key 传空则保留原值。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")

    if data.is_default:
        rows = await db.execute(
            select(LLMConfig).where(LLMConfig.is_default.is_(True), LLMConfig.id != cfg_id)
        )
        for c in rows.scalars().all():
            c.is_default = False

    payload = data.model_dump()
    if not payload.get("api_key"):
        payload.pop("api_key", None)  # 不覆盖已存的 key
    for k, v in payload.items():
        setattr(cfg, k, v)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已更新", "data": _to_llm_out(cfg)}


@router.delete("/llm-configs/{cfg_id}")
async def delete_llm_config(
    cfg_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除大模型配置。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    await db.delete(cfg)
    return {"code": 200, "message": "已删除", "data": {"id": cfg_id}}


# ==================== 会话 ====================
@router.get("/sessions")
async def list_sessions(
    current: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """当前用户的会话列表（含消息数）。"""
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == current.id)
        .order_by(ChatSession.id.desc())
    )
    sessions = result.scalars().all()
    out = []
    for s in sessions:
        cnt = await db.scalar(
            select(func.count(ChatMessage.id)).where(ChatMessage.session_id == s.id)
        )
        out.append(
            {
                "id": s.id,
                "title": s.title,
                "llm_config_id": s.llm_config_id,
                "message_count": cnt or 0,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


class SessionIn(BaseModel):
    title: str = "新对话"
    llm_config_id: int | None = None


@router.post("/sessions")
async def create_session(
    data: SessionIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建会话。"""
    s = ChatSession(title=data.title, user_id=current.id, llm_config_id=data.llm_config_id)
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return {
        "code": 200,
        "message": "已创建",
        "data": {"id": s.id, "title": s.title, "message_count": 0},
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除会话（级联删除消息）。"""
    s = await db.get(ChatSession, session_id)
    if not s:
        raise NotFoundError("会话不存在")
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": session_id}}


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """会话消息列表。"""
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    )
    out = []
    for m in result.scalars().all():
        # 模型字段为 meta（JSON: {"files":[],"kb":[],"skills":[]}）。
        # 同时回 meta（完整）与 attachments（仅 files 的 name，兼容旧前端类型）。
        meta_obj = json.loads(m.meta) if m.meta else None
        out.append(
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "attachments": (
                    [f.get("name") for f in (meta_obj.get("files") or [])]
                    if meta_obj
                    else []
                ),
                "meta": meta_obj,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


# ==================== 对话 ====================
class UploadedFileRef(BaseModel):
    """对话引用的文件附件元信息（文件本身已通过 /ai/upload 上传落盘）。"""
    name: str
    url: str  # 相对站点路径，如 /uploads/ai/xxx.bin
    content_type: str | None = None
    size: int = 0


class ChatIn(BaseModel):
    session_id: int | None = None
    content: str
    llm_config_id: int | None = None
    ref_skills: list[str] = []
    ref_kbs: list[int] = []
    files: list[UploadedFileRef] = []  # AI-02：引用已上传的图片/文件
    top_k: int = 5  # 每个引用知识库的检索条数
    stream: bool = False  # True 返回 SSE 流式


@router.post("/upload")
async def upload_chat_file(
    file: UploadFile,
    current: User = Depends(get_current_user_dep),
):
    """AI 对话上传图片/文件（最大 MAX_UPLOAD_SIZE_MB MB，默认 100MB）。

    落盘到 {UPLOAD_DIR}/ai/{uuid前缀}，返回相对 URL 供后续 chat 消息引用。
    大文件分块读取以校验大小，避免一次性 read 占内存。
    """
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    save_dir = os.path.join(settings.UPLOAD_DIR, "ai")
    os.makedirs(save_dir, exist_ok=True)

    # 生成稳定文件名，保留原始扩展名便于内容类型推断与下载
    ext = os.path.splitext(file.filename or "")[1]
    safe_name = f"{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(save_dir, safe_name)

    written = 0
    try:
        with open(save_path, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 1MB 块
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    f.close()
                    try:
                        os.remove(save_path)
                    except OSError:
                        pass
                    raise BadRequestError(
                        f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
                    )
                f.write(chunk)
    except BadRequestError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            os.remove(save_path)
        except OSError:
            pass
        raise BadRequestError(f"上传失败：{exc}")

    # 相对站点 URL（main.py 已把 UPLOAD_DIR 挂载到 /uploads）
    rel_url = f"{settings.UPLOAD_PUBLIC_PREFIX.rstrip('/')}/ai/{safe_name}"
    return {
        "code": 200,
        "message": "success",
        "data": {
            "name": file.filename or safe_name,
            "url": rel_url,
            "content_type": file.content_type,
            "size": written,
        },
    }


def _openai_headers(cfg: LLMConfig) -> dict:
    """OpenAI 兼容协议请求头。无 key 的本地推理（Ollama 等）不带 Authorization。"""
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    return headers


def _fallback_text(messages: list[dict]) -> str:
    """未配置可用 key 时的降级文案。"""
    last = messages[-1]["content"] if messages else ""
    return (
        "【本地降级模式】当前未配置可用的大模型 API Key，"
        "无法调用真实模型。\n\n"
        f"你刚才说：{last}\n\n"
        "请到「AI 生态 → Skills 市场 → 大模型配置」中添加 API Key 后重试。"
    )


async def _call_llm(cfg: LLMConfig, messages: list[dict]) -> str:
    """调用 LLM（非流式）。按预设的 protocol 分流：

    - protocol=openai：走 `/chat/completions`（OpenAI / DeepSeek / 通义 / Kimi / GLM /
      豆包 / 硅基流动 / OpenRouter / Ollama / 任意兼容网关，均共用这一分支）。
    - protocol=anthropic：走 Anthropic Messages API `/v1/messages`
      （system 单独传，max_tokens 必填）。

    需要 key 的供应商未配置 api_key 时返回本地降级回复，保证功能可用不报错。
    """
    if not cfg or (_requires_key(cfg) and not cfg.api_key):
        return _fallback_text(messages)

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            # Anthropic Messages API：把 OpenAI 风格的 system message 抽出来单独传
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = {
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            # system 为空时不传该字段
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
                # Anthropic 返回 {"content": [{"type":"text","text": "..."}]}
                return "".join(
                    blk.get("text", "")
                    for blk in data.get("content", [])
                    if blk.get("type") == "text"
                )
        else:
            # OpenAI 兼容协议
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": False}
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.post(url, headers=_openai_headers(cfg), json=body)
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        return f"【模型调用失败】{type(exc).__name__}: {exc}"


async def _call_llm_stream(cfg: LLMConfig, messages: list[dict]):
    """流式调用 LLM，逐 token yield 文本片段（非阻塞）。

    - protocol=openai：SSE `stream:true`，每行 `data: {..}`，
      取 `choices[0].delta.content`；末尾 `data: [DONE]`。
    - protocol=anthropic：Anthropic `stream:true`，事件 `content_block_delta`
      取 `delta.text`，`message_stop` 收尾。
    - 需要 key 但未配：走降级文案，按标点切片模拟流式，保证前端流式体验一致。

    yield 出去的每个 chunk 是纯文本增量；调用方负责 SSE 包装。
    """
    if not cfg or (_requires_key(cfg) and not cfg.api_key):
        for piece in _split_for_stream(_fallback_text(messages)):
            yield piece
        return

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = {
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "stream": True,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(timeout=120) as client:
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        if evt.get("type") == "content_block_delta":
                            delta = evt.get("delta", {})
                            if delta.get("type") == "text_delta":
                                yield delta.get("text", "")
        else:
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": True}
            async with httpx.AsyncClient(timeout=120) as client:
                async with client.stream(
                    "POST", url, headers=_openai_headers(cfg), json=body
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        choices = evt.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta", {})
                            piece = delta.get("content")
                            if piece:
                                yield piece
    except Exception as exc:  # noqa: BLE001
        yield f"\n【模型调用失败】{type(exc).__name__}: {exc}"


def _split_for_stream(text: str) -> list[str]:
    """把降级文案按句号/逗号切片，模拟流式节奏。增量大小可控避免刷屏。"""
    pieces: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "。.，,！!？?\n":
            pieces.append(buf)
            buf = ""
    if buf:
        pieces.append(buf)
    return pieces


@router.post("/chat")
async def chat(
    payload: ChatIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """发送消息并获取 AI 回复（非流式）。"""
    # 1) 确定会话（无则自动创建，标题取首句）
    if payload.session_id:
        session = await db.get(ChatSession, payload.session_id)
        if not session:
            raise NotFoundError("会话不存在")
    else:
        title = payload.content[:20] or "新对话"
        session = ChatSession(
            title=title, user_id=current.id, llm_config_id=payload.llm_config_id
        )
        db.add(session)
        await db.flush()
        await db.refresh(session)

    # 2) 存用户消息（含附件/引用来源 meta）
    meta = {
        "files": [f.model_dump() for f in payload.files],
        "kb": payload.ref_kbs,
        "skills": payload.ref_skills,
    }
    user_msg = ChatMessage(
        session_id=session.id,
        role="user",
        content=payload.content,
        meta=json.dumps(meta, ensure_ascii=False) if any(meta.values()) else None,
    )
    db.add(user_msg)
    await db.flush()

    # 3) 取模型配置（优先请求指定 → 会话绑定 → 默认）
    cfg = None
    cfg_id = payload.llm_config_id or session.llm_config_id
    if cfg_id:
        cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        cfg = await db.scalar(
            select(LLMConfig).where(
                LLMConfig.is_default.is_(True), LLMConfig.enabled.is_(True)
            )
        )
    if not cfg:
        cfg = await db.scalar(select(LLMConfig).where(LLMConfig.enabled.is_(True)))

    # 4) 组装历史上下文（最近 20 条）
    rows = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.id.desc())
        .limit(20)
    )
    history = list(reversed(rows.scalars().all()))

    system_prompt = "你是自动化测试平台的 AI 助手，擅长接口测试、UI 自动化、性能测试与测试用例设计。"
    if payload.ref_skills:
        system_prompt += f"\n已引用技能：{', '.join(payload.ref_skills)}"

    # AI-02：告知模型用户上传的文件附件清单（文件已落盘，模型可凭名称/类型理解意图；
    #        真多模态需 provider 视觉接口，此处先把"文件可见"打通，留言文字内容由模型解读）。
    if payload.files:
        file_lines = [
            f"- {f.name}（{f.content_type or '未知类型'}，{f.size} 字节，{f.url}）"
            for f in payload.files
        ]
        system_prompt += "\n用户随消息上传了以下文件附件，请理解并据此作答：\n" + "\n".join(file_lines)

    # RAG：真检索引用知识库命中片段，注入 system_prompt 作为上下文（AI-04）
    if payload.ref_kbs:
        rag_parts: list[str] = []
        for kb_id in payload.ref_kbs:
            try:
                hits = await search_kb(db, kb_id, payload.content, top_k=payload.top_k)
                ctx = build_rag_context(hits)
                if ctx:
                    rag_parts.append(f"【知识库 #{kb_id}】\n{ctx}")
            except Exception as exc:  # noqa: BLE001
                # 单库检索失败不阻断对话
                rag_parts.append(f"【知识库 #{kb_id} 检索失败】：{exc}")
        if rag_parts:
            system_prompt += "\n\n以下为引用知识库的检索上下文，请据此作答：\n" + "\n\n".join(
                rag_parts
            )
        else:
            system_prompt += "\n已引用知识库但未检索到相关内容。"

    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": m.role, "content": m.content} for m in history]

    # 5) 调用模型（流式 or 非流式）
    if payload.stream:
        return StreamingResponse(
            _stream_response(
                messages, cfg, session_id=session.id
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    reply = await _call_llm(cfg, messages)

    # 6) 存 AI 回复
    ai_msg = ChatMessage(session_id=session.id, role="assistant", content=reply)
    db.add(ai_msg)
    await db.flush()
    await db.refresh(ai_msg)

    return {
        "code": 200,
        "message": "success",
        "data": {
            "session_id": session.id,
            "session_title": session.title,
            "reply": reply,
            "message_id": ai_msg.id,
            "model": cfg.model if cfg else None,
            "provider": cfg.provider if cfg else None,
        },
    }


async def _stream_response(
    messages: list[dict], cfg: LLMConfig | None, session_id: int
):
    """SSE 流式包装：先发 session 头，逐 token 转发，结束后落库完整 reply。

    用独立 db session（请求 session 在 StreamingResponse 发送时已结束）。
    SSE 数据格式：``data: {"txt": "..."}\\n\\n``，结束发 ``data: [DONE]``。
    """
    from app.database import async_session_maker

    collected: list[str] = []
    # 先发会话上下文，前端可立即绑定消息归属
    yield _sse({"session_id": session_id, "model": cfg.model if cfg else None})

    try:
        async for piece in _call_llm_stream(cfg, messages):
            collected.append(piece)
            yield _sse({"txt": piece})
    except Exception as exc:  # noqa: BLE001
        yield _sse({"error": f"{type(exc).__name__}: {exc}"})

    # 结束标记
    yield "data: [DONE]\n\n"

    # 落库完整回复（独立事务，不阻塞 SSE 已发送的帧）
    full = "".join(collected)
    try:
        async with async_session_maker() as s:
            s.add(ChatMessage(session_id=session_id, role="assistant", content=full))
            await s.commit()
    except Exception:  # noqa: BLE001
        # 落库失败不向客户端暴露，SSE 已发完
        pass


def _sse(obj: dict) -> str:
    """把 dict 包成一条 SSE data 帧。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
