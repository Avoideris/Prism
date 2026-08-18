"""AI 生态模型：大模型配置、对话会话/消息、知识库、Skills、产物。"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class LLMConfig(IDMixin, TimestampMixin, Base):
    """大模型配置：OpenAI / Claude / DeepSeek。"""
    __tablename__ = "llm_configs"

    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32))  # openai / claude / deepseek
    model: Mapped[str] = mapped_column(String(128))
    api_key: Mapped[str] = mapped_column(String(512))  # 生产加密
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    usage_query_enabled: Mapped[int] = mapped_column(Integer, default=0)
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    # 故障转移顺序：数字小的先试（默认 100，留出前后插入空间）。
    # 与 is_default 是两件事：is_default 决定"没指定时用谁"，priority 决定"它挂了之后按什么顺序退"。
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100")


class ChatSession(IDMixin, TimestampMixin, Base):
    __tablename__ = "chat_sessions"

    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255), default="新会话")
    llm_config_id: Mapped[int | None] = mapped_column(ForeignKey("llm_configs.id"), nullable=True)
    generation_status: Mapped[str] = mapped_column(String(16), default="idle")
    generation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="session", cascade="all, delete-orphan", lazy="selectin"
    )


class ChatMessage(IDMixin, TimestampMixin, Base):
    __tablename__ = "chat_messages"

    session_id: Mapped[int] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # user / assistant / system
    content: Mapped[str] = mapped_column(Text)
    # 附件/引用来源 JSON: {"files":[],"kb":[],"skills":[]}
    meta: Mapped[str | None] = mapped_column(Text, nullable=True)

    session: Mapped["ChatSession"] = relationship(back_populates="messages")


class KnowledgeBase(IDMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_bases"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(128), default="text-embedding-3-small")

    documents: Mapped[list["KBDocument"]] = relationship(
        back_populates="kb", cascade="all, delete-orphan", lazy="selectin"
    )


class KBDocument(IDMixin, TimestampMixin, Base):
    __tablename__ = "kb_documents"

    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(512))
    file_path: Mapped[str] = mapped_column(String(1024))
    # 切片与向量化状态: pending / done / failed
    status: Mapped[str] = mapped_column(String(16), default="pending")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)

    kb: Mapped["KnowledgeBase"] = relationship(back_populates="documents")


class KBChunk(IDMixin, TimestampMixin, Base):
    """知识库切片：存储切片文本与嵌入向量（JSON 序列化的 float 数组）。"""
    __tablename__ = "kb_chunks"

    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("kb_documents.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text)
    # 嵌入向量 JSON: [0.1, 0.2, ...]
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)


class Skill(IDMixin, TimestampMixin, Base):
    """Skills 技能（来自 GitHub / 本地导入）。"""
    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String(128), index=True)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="github")  # github / local
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    install_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="installed")
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class SkillArtifact(IDMixin, TimestampMixin, Base):
    """Skills 产物：生成物文件，可下载。

    session_id 与 ChatSession **解耦**：删会话时通过 ondelete=SET NULL 置空，
    不级联删除产物（产物归 Skills，与对话生命周期无关）。
    """
    __tablename__ = "skill_artifacts"

    skill_id: Mapped[int | None] = mapped_column(ForeignKey("skills.id"), nullable=True, index=True)
    # 删除会话后置空（SET NULL），而非删除产物——产物归 Skills，与对话生命周期解耦
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    filename: Mapped[str] = mapped_column(String(512))
    file_path: Mapped[str] = mapped_column(String(1024))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    generation_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
