"""User-confirmed quality feedback and acceptance coverage for published AI cases."""
from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin

class AiCaseFeedback(IDMixin, TimestampMixin, Base):
    __tablename__ = "ai_case_feedback"
    __table_args__ = (
        UniqueConstraint("case_id", "user_id", name="uq_ai_case_feedback_case_user"),
        CheckConstraint("verdict IN ('accepted','needs_revision','duplicate')", name="ck_ai_case_feedback_verdict"),
    )
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    verdict: Mapped[str] = mapped_column(String(24))
    covered_acceptance_json: Mapped[str] = mapped_column(Text, default="[]")
    note: Mapped[str] = mapped_column(Text, default="")
    duplicate_of_case_id: Mapped[int | None] = mapped_column(
        ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True
    )
