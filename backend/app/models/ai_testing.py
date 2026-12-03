"""AI 测试工坊：生成任务、输入来源、需求点与用例草稿。"""
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


LONG_TEXT = Text().with_variant(LONGTEXT(), "mysql")


class AITestJob(IDMixin, TimestampMixin, Base):
    """一次从资料到正式用例的 AI 生成任务。"""

    __tablename__ = "ai_test_jobs"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    llm_config_id: Mapped[int | None] = mapped_column(
        ForeignKey("llm_configs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    scope: Mapped[str] = mapped_column(String(16), default="all")  # api/ui/all
    coverage: Mapped[str] = mapped_column(String(16), default="core")
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    stage: Mapped[str] = mapped_column(String(32), default="draft")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    project_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    test_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    workflow_mode: Mapped[str] = mapped_column(String(16), default="legacy", server_default="legacy")
    phase: Mapped[str] = mapped_column(String(16), default="legacy", server_default="legacy")
    smoke_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("execution_records.id", ondelete="SET NULL"), nullable=True, index=True
    )
    skill_names: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON string[]
    options_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_summary: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    usage_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    cancel_requested: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class AITestSource(IDMixin, TimestampMixin, Base):
    """任务输入来源。解析文本落库，原文件落 uploads。"""

    __tablename__ = "ai_test_sources"

    job_id: Mapped[int] = mapped_column(
        ForeignKey("ai_test_jobs.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[str] = mapped_column(String(24), default="file")
    name: Mapped[str] = mapped_column(String(512))
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    content: Mapped[str] = mapped_column(LONG_TEXT)
    content_sha256: Mapped[str] = mapped_column(String(64), index=True)
    parser: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class AITestRequirement(IDMixin, TimestampMixin, Base):
    """Agent 从来源中提取的可追溯需求点。"""

    __tablename__ = "ai_test_requirements"

    job_id: Mapped[int] = mapped_column(
        ForeignKey("ai_test_jobs.id", ondelete="CASCADE"), index=True
    )
    requirement_key: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    priority: Mapped[str] = mapped_column(String(16), default="P1")
    source_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    rules_json: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class AITestCaseDraft(IDMixin, TimestampMixin, Base):
    """经结构校验、等待人工审核的用例草稿。"""

    __tablename__ = "ai_test_case_drafts"

    job_id: Mapped[int] = mapped_column(
        ForeignKey("ai_test_jobs.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255), index=True)
    case_type: Mapped[str] = mapped_column(String(16), default="api", index=True)
    phase: Mapped[str] = mapped_column(String(16), default="legacy", server_default="legacy", index=True)
    role_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    module_name: Mapped[str] = mapped_column(String(128), default="通用", server_default="通用")
    review_status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    requirement_keys: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    payload_json: Mapped[str] = mapped_column(LONG_TEXT)
    source_refs: Mapped[str | None] = mapped_column(LONG_TEXT, nullable=True)
    validation_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_case_id: Mapped[int | None] = mapped_column(
        ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True, index=True
    )


class AITestCredential(IDMixin, TimestampMixin, Base):
    """Project-scoped encrypted login retained after a job is deleted."""

    __tablename__ = "ai_test_credentials"
    __table_args__ = (Index("uq_ai_test_credentials_job_label", "job_id", "label", unique=True),)

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("ai_test_jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    label: Mapped[str] = mapped_column(String(64), default="default", server_default="default")
    username_encrypted: Mapped[str] = mapped_column(Text)
    password_encrypted: Mapped[str] = mapped_column(Text)


class AITestCaseCredential(IDMixin, Base):
    """Only linked cases can resolve a job's login credentials."""

    __tablename__ = "ai_test_case_credentials"
    __table_args__ = (UniqueConstraint("case_id", name="uq_ai_test_case_credentials_case_id"),)

    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True)
    credential_id: Mapped[int] = mapped_column(
        ForeignKey("ai_test_credentials.id", ondelete="CASCADE"), index=True
    )
