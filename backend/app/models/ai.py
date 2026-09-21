"""AI 生态模型：大模型配置、对话会话/消息、知识库、Skills、产物。"""
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class LLMConfig(IDMixin, TimestampMixin, Base):
    """大模型配置：OpenAI / Claude / DeepSeek。"""
    __tablename__ = "llm_configs"

    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32))  # openai / claude / deepseek
    model: Mapped[str] = mapped_column(String(128))
    # Fernet ciphertext is longer than the legacy plaintext key; Text keeps
    # both formats readable during the migration window.
    api_key: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 用量查询已于 2026-08-18 整条移除（供应商余额接口实际不可用）。0007 加的
    # usage_query_enabled 列刻意留在库里不做 drop 迁移：SQLite 只能靠 batch_alter_table
    # 重建 llm_configs，而 chat_sessions.llm_config_id 对它有外键，重建时外键引用
    # 被改写的风险远大于留一个没人读的列（NOT NULL DEFAULT 0，不映射也能正常 INSERT）。
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    # 故障转移顺序：数字小的先试（默认 100，留出前后插入空间）。
    # 与 is_default 是两件事：is_default 决定"没指定时用谁"，priority 决定"它挂了之后按什么顺序退"。
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100")
    # 单轮生成上限。NULL = 未配置：Anthropic 仍用历史默认 2048（该协议必填）；
    # OpenAI 兼容路径不传该字段，沿用网关默认。长列表/长文把这里调到 8192/16384。
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 这条配置从哪来：NULL/"manual" = 页面手工新增，"cc-switch" = 从 cc-switch 导入。
    # source_ref 存来源侧的唯一键（cc-switch 是 "{providers.id}@{app_type}"），
    # 用来做**重复导入的去重**——只按 name 去重不行，用户在 cc-switch 里改个备注名
    # 就会重新导进来一条同地址同 Key 的孪生配置，故障转移链上凭空多一个重复节点。
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)


class ChatSession(IDMixin, TimestampMixin, Base):
    __tablename__ = "chat_sessions"

    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(255), default="新会话")
    llm_config_id: Mapped[int | None] = mapped_column(ForeignKey("llm_configs.id"), nullable=True)
    generation_status: Mapped[str] = mapped_column(String(16), default="idle")
    generation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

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
    # 这一轮**真正答话**的模型与耗时（只对 assistant 消息有值）。
    # 落库而不是只发一帧 diag：诊断是内存态，刷新/切会话就没了，事后再想知道
    # "这条回复是谁答的、花了多久"就永远查不到了。
    # model 为 NULL 有明确含义：没有任何配置连上（正文是本地降级文案或技能原始输出），
    # 绝不回落成"试过的那个模型名"——那等于给一次没调模型的生成配张模型的凭证。
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # ── 这一轮**上游报的** token 用量（§1.12c）───────────────────────────────
    # 在此之前全仓从未读过 LLM 响应的 `usage` 字段：一张会话表只有"谁答的、多久"，
    # 答一次花了多少钱完全查不到。
    #
    # 与 model 同一条纪律：**只在真连上、且上游确实回了 usage 时才有值**。
    # 拿不到就留 NULL，绝不按字数估算充数 —— 估算值混进真值里，这一列就再也
    # 不能用来对账了（而"对账"正是它唯一的用途）。三条路径的缺口靠 `usage_note` 标注。
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 计量缺口的原因（NULL = 无缺口 / 无需说明）。
    # 存在的理由：`prompt_tokens IS NULL` 有两种完全不同的成因 —— "这轮压根没连上模型"
    # （正常，tokens 必然空）与"连上了但上游没给 usage"（**计量有洞**，要能查出来）。
    # 只留一个 NULL 的话，后者会被前者永久掩盖。
    usage_note: Mapped[str | None] = mapped_column(String(64), nullable=True)

    session: Mapped["ChatSession"] = relationship(back_populates="messages")


class KnowledgeBase(IDMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_bases"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(128), default="text-embedding-3-small")
    # 向量化走哪条大模型配置：为空 = 用内置 local-hash（离线、256 维）。
    # 指到某条 LLMConfig 时，用它的 base_url + api_key 调 OpenAI 兼容的 embeddings 接口。
    # ondelete=SET NULL：配置被删掉不该连带删知识库，但必须让它退回 local-hash 且
    # 因此显式变成"索引过期、需重新向量化"，而不是拿一个不存在的配置继续检索。
    embedding_llm_config_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_configs.id", ondelete="SET NULL"), nullable=True
    )
    # 当前索引的向量维度（首次向量化成功后写入）。换模型后与新模型维度不一致，
    # 就是"必须重新向量化"的判据 —— 不比这个的话 cosine 只会静默返 0。
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)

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
    # 这条向量是谁算的（EmbeddingProvider.tag：local-hash 或 remote:<host>:<model>）
    # 与算出来是多少维。**按切片存**而不是只存在知识库上：换模型时可能只重算了一部分
    # （远端中途失败、老文档没跟着迁），只有按切片留痕才看得出"索引是半迁移状态"。
    embedding_model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)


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
    # ---- 检查更新 ----
    # 版本基线用 commit sha 而不是 version：version 字段从来没被写过（导入流程不解析
    # frontmatter 的 version:，实测现有 SKILL.md 里也没这行），而 clone 下来的 .git
    # 一直留在磁盘上，git rev-parse HEAD 是唯一真实可得的基线。
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 最近一次 git ls-remote 探到的远端 commit
    remote_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # 刻意不存 update_available：它就是 commit_sha != remote_sha，存下来等于有两处
    # 真相，迟早一处忘更新。API 响应里现算。
    # ---- 回复导出 ----
    # 技能级导出格式覆盖（JSON 数组如 ["xlsx","xmind"]；None = 跟随全局默认；
    # 空数组 = 明确禁用导出）。与 manifest 里 export 声明的优先级在
    # skill_runtime.resolve_export_formats 里定：override > manifest > 全局默认。
    export_override: Mapped[str | None] = mapped_column(Text, nullable=True)


class AppSetting(IDMixin, TimestampMixin, Base):
    """应用级键值设置（运行时可改、落库持久）。

    目前只放 skills.export_default_formats（全局默认导出格式）。刻意用 TEXT 存
    JSON 字符串而不是新发明一张张配置表：项目里 JSON 列的既有惯例就是
    Text + json.dumps/loads（见 perf 的 stages/apis、testcase 的 ui_steps）。
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)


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
