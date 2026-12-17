"""Persist the requirement metadata behind explicitly published AI test cases."""
from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin

class AiCaseRequirement(IDMixin, TimestampMixin, Base):
    __tablename__ = "ai_case_requirements"
    __table_args__ = (UniqueConstraint("project_id", "source_digest", "requirement_key", name="uq_ai_case_requirements_source_key"),)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    source_digest: Mapped[str] = mapped_column(String(64), index=True)
    requirement_key: Mapped[str] = mapped_column(String(64))
    module: Mapped[str] = mapped_column(String(128), default="通用")
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    acceptance_json: Mapped[str] = mapped_column(Text)
    evidence: Mapped[str] = mapped_column(Text)
