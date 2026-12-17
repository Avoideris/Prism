"""Encrypted login credentials reusable by ordinary test cases."""
from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class TestCredential(IDMixin, TimestampMixin, Base):
    __tablename__ = "test_credentials"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(64), default="default", server_default="default")
    username_encrypted: Mapped[str] = mapped_column(Text)
    password_encrypted: Mapped[str] = mapped_column(Text)


class TestCaseCredential(IDMixin, Base):
    __tablename__ = "test_case_credentials"
    __table_args__ = (UniqueConstraint("case_id", name="uq_test_case_credentials_case_id"),)

    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"), index=True)
    credential_id: Mapped[int] = mapped_column(ForeignKey("test_credentials.id", ondelete="CASCADE"), index=True)
