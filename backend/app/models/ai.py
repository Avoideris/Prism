"""AI 生态模型：大模型配置、对话会话/消息、知识库、Skills、产物。"""
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class LLMConfig(IDMixin, TimestampMixin, Base):
    """大模型配置：OpenAI / Claude / DeepSeek。"""
    __tablename__ = "llm_configs"

    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32))  # openai / claude / deepseek
    model: Mapped[str] = mapped_column(String(128))
    # Fernet 密文比明文 Key 长，用 Text 兼容迁移期两种格式。
    api_key: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 用量查询已移除；库里残留的 usage_query_enabled 列不做 drop 迁移（SQLite 重建整表风险大）。
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    # 故障转移顺序：数字小的先试（默认 100）。is_default 决定默认用谁，priority 决定挂了后的退避顺序。
    priority: Mapped[int] = mapped_column(Integer, default=100, server_default="100")
    # 单轮生成上限。NULL = 未配置：Anthropic 仍用历史默认 2048（该协议必填）；
    # OpenAI 兼容路径不传该字段，沿用网关默认。长列表/长文把这里调到 8192/16384。
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 计价单价（每 100 万 token 的金额，货币无关的纯数字）：NULL = 没配价，用量统计里费用算 0。
    # 分输入/输出两档，与多数厂商计价口径一致（输入便宜、输出贵）。
    price_input: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_output: Mapped[float | None] = mapped_column(Float, nullable=True)

    # 归属：谁建的配置。NULL = 系统配置（所有人都可用不可改）；admin 可管全部。
    # 列表/编辑按它过滤：普通用户只看到自己的 + 系统配置；base_url 对非本人非 admin 脱敏。
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)

    # 来源：NULL/"manual" = 手工新增，"cc-switch" = 从 cc-switch 导入。
    # source_ref 存来源唯一键（cc-switch 为 "{providers.id}@{app_type}"），用于重复导入去重。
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
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # 附件/引用来源 JSON: {"files":[],"kb":[],"skills":[]}
    meta: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 这一轮真正答话的模型与耗时（只对 assistant 消息有值），落库以便事后查。
    # model 为 NULL 表示没有任何配置连上（本地降级或技能输出），绝不回落成试过的模型名。
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 这一轮上游报的 token 用量（§1.12c）。只在真连上且上游确实回了 usage 时才有值，
    # 拿不到留 NULL，绝不按字数估算（估算值混进真值就无法对账）。缺口靠 usage_note 标注。
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 计量缺口原因（NULL = 无缺口）。区分 prompt_tokens IS NULL 的两种成因：
    # 没连上模型（正常）与连上了但上游没给 usage（计量有洞）。
    usage_note: Mapped[str | None] = mapped_column(String(64), nullable=True)

    session: Mapped["ChatSession"] = relationship(back_populates="messages")


class KnowledgeBase(IDMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_bases"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str] = mapped_column(String(128), default="text-embedding-3-small")
    # 向量化用哪条 LLMConfig：为空 = 内置 local-hash（离线、256 维）；否则用它的 base_url+api_key 调 embeddings。
    # ondelete=SET NULL：配置删掉退回 local-hash 并标记索引过期，而非拿不存在的配置继续检索。
    embedding_llm_config_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_configs.id", ondelete="SET NULL"), nullable=True
    )
    # 当前索引的向量维度（首次向量化后写入）。与新模型维度不一致即需重新向量化，否则 cosine 静默返 0。
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)

    documents: Mapped[list["KBDocument"]] = relationship(
        back_populates="kb", cascade="all, delete-orphan", lazy="selectin"
    )


class KBDocument(IDMixin, TimestampMixin, Base):
    __tablename__ = "kb_documents"

    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(512))
    # 文本来源：上传时的原文，或编辑后被改写的 sidecar `.txt`
    # （见 services/knowledge._persist_edited_text）。
    file_path: Mapped[str] = mapped_column(String(1024))
    # 原始二进制路径，只在真有文件时存在（上传的 docx/xlsx/pdf）。**一次写入、永不改写**：
    # file_path 会在编辑后指向 sidecar，原始 docx 若不留这一列就再也没有引用了
    # ——日后切 OnlyOffice（必须就地编辑真 .docx）会找不回文件。
    source_file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # 文档类型: md / docx / xlsx（三个在线编辑器入口） / text（老纯文本、PDF、未识别）
    doc_type: Mapped[str] = mapped_column(String(16), default="text")
    # 来源: upload（上传文件） / created（在线新建）
    source: Mapped[str] = mapped_column(String(16), default="upload")
    # 编辑面: tiptap（自研 ProseMirror） / onlyoffice（容器，本期只留位）。
    # 是数据不是常量——切换时只改这一列 + 起容器，前端按它从编辑器注册表取。
    editor_kind: Mapped[str] = mapped_column(String(16), default="tiptap")
    # 编辑器真相源（ProseMirror doc JSON / workbook JSON）。检索仍只看 KBChunk.content，
    # 它由本列派生（services/docarchive）。
    content_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 乐观锁：PATCH 带 base_version，不匹配即 409，防「两人同编静默互相覆盖」。
    content_version: Mapped[int] = mapped_column(Integer, default=0)
    # 索引新鲜度: fresh（切片与正文一致） / stale（正文改了、还没重向量化） / failed。
    # 与下面的 status 是两件事：保存正文不动切片，此时 status 仍是 done 而这里是 stale。
    # 前端必须把两者都显示出来，否则用户看到"已向量化"却检索不到刚写的内容。
    index_status: Mapped[str] = mapped_column(String(16), default="fresh")
    # 切片与向量化状态: pending / done / failed
    status: Mapped[str] = mapped_column(String(16), default="pending")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    ingest_error: Mapped[str | None] = mapped_column(String(1024), nullable=True)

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
    # 这条向量的算法 tag（local-hash 或 remote:<host>:<model>）与维度。按切片存以便看出半迁移状态。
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
    # 版本基线用 commit sha 而非 version（version 从未被写过）：git rev-parse HEAD 是唯一可得的基线。
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 最近一次 git ls-remote 探到的远端 commit
    remote_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # 不存 update_available：它就是 commit_sha != remote_sha，API 响应里现算。
    # ---- 回复导出 ----
    # 技能级导出格式覆盖（JSON 数组；None = 跟随全局默认；空数组 = 禁用导出）。
    # 优先级 override > manifest > 全局默认（见 skill_runtime.resolve_export_formats）。
    export_override: Mapped[str | None] = mapped_column(Text, nullable=True)


class AppSetting(IDMixin, TimestampMixin, Base):
    """应用级键值设置（运行时可改、落库持久）。

    目前只放 skills.export_default_formats。用 TEXT 存 JSON 字符串，沿用项目 JSON 列惯例。
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)


class SkillRun(IDMixin, TimestampMixin, Base):
    """持久化的一次 Skill 脚本执行及有界输出。"""
    __tablename__ = "skill_runs"

    skill_id: Mapped[int | None] = mapped_column(ForeignKey("skills.id", ondelete="SET NULL"), nullable=True, index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="running")
    input_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class SkillArtifact(IDMixin, TimestampMixin, Base):
    """Skills 产物：生成物文件，可下载。

    session_id 与 ChatSession 解耦：删会话时 SET NULL 置空，不级联删产物。
    """
    __tablename__ = "skill_artifacts"

    skill_id: Mapped[int | None] = mapped_column(ForeignKey("skills.id"), nullable=True, index=True)
    # 删会话后 SET NULL 置空，不删产物（产物归 Skills）
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version_of_id: Mapped[int | None] = mapped_column(ForeignKey("skill_artifacts.id", ondelete="SET NULL"), nullable=True, index=True)
    version_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    filename: Mapped[str] = mapped_column(String(512))
    file_path: Mapped[str] = mapped_column(String(1024))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    generation_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class PromptPreset(IDMixin, TimestampMixin, Base):
    """AI 对话预设提示词：选中后注入到本轮 system prompt。"""

    __tablename__ = "prompt_presets"

    name: Mapped[str] = mapped_column(String(128))
    content: Mapped[str] = mapped_column(Text)
    # 默认预设：发送时未指定则自动采用。整数存布尔，沿用项目惯例。
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    # 归属：只返回创建者自己的预设（与 LLMConfig.created_by 同构）。
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)


class AIExpert(IDMixin, TimestampMixin, Base):
    """AI 领域专家：系统提示词 + 技能/知识库/模型偏好的组合体，一键选用。"""

    __tablename__ = "ai_experts"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    system_prompt: Mapped[str] = mapped_column(Text)
    # JSON 数组字符串：技能名清单（ChatIn.ref_skills 同域）。
    skill_names: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON 数组字符串：知识库 id 清单。
    kb_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 专家偏好的模型配置（请求与会话都没指定时兜底）。
    llm_config_id: Mapped[int | None] = mapped_column(ForeignKey("llm_configs.id"), nullable=True)
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)


class AIChatTask(IDMixin, TimestampMixin, Base):
    """AI 任务式对话：目标 → 计划 → 逐步执行 → 可验收成果（后台跑，SSE 看进度）。"""

    __tablename__ = "ai_chat_tasks"

    session_id: Mapped[int | None] = mapped_column(ForeignKey("chat_sessions.id"), nullable=True, index=True)
    expert_id: Mapped[int | None] = mapped_column(ForeignKey("ai_experts.id"), nullable=True)
    goal: Mapped[str] = mapped_column(Text)
    # JSON：{"steps":[{"index":1,"title":"…","status":"pending|done","output":…}]}
    plan_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="planning")
    current_step: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    # 协同项目空间：任务可挂进 AIProject 聚合看板；flow_id 标记它由哪个流程模板发起。
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    flow_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_flows.id", ondelete="SET NULL"), nullable=True, index=True
    )


class AIProject(IDMixin, TimestampMixin, Base):
    """AI 协同项目：把多个多专家任务聚到一个目标下，看板式汇总进度。"""

    __tablename__ = "ai_projects"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # active / archived：归档后不在默认列表出现，任务记录保留。
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)


class AIFlow(IDMixin, TimestampMixin, Base):
    """AI 流程模板：把跑成功的任务计划（步骤 + 每步专家分工 + 并行组）沉淀成可复用模板。"""

    __tablename__ = "ai_flows"

    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON：{"steps":[{"index":1,"title":"…","expert_id":null,"parallel_group":null}]}
    steps_json: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)


class UserMemory(IDMixin, TimestampMixin, Base):
    """AI 跨会话记忆：从对话历史自动提取或用户手动添加的偏好/事实条目。"""

    __tablename__ = "user_memories"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text)
    # 1 = 用户手动添加（每晚自动提取不覆盖），0 = 自动提取（每晚整体替换）。
    is_manual: Mapped[int] = mapped_column(Integer, default=0)
