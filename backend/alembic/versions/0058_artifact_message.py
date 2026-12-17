"""Link generated artifacts to their assistant reply.

Revision ID: 0058_artifact_message
Revises: 0057_ai_memories
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0058_artifact_message"
down_revision: Union[str, None] = "0057_ai_memories"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "message_id" not in {c["name"] for c in inspector.get_columns("skill_artifacts")}:
        with op.batch_alter_table("skill_artifacts") as batch:
            batch.add_column(sa.Column("message_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(
                "fk_skill_artifacts_message_id_chat_messages",
                "chat_messages", ["message_id"], ["id"], ondelete="SET NULL",
            )
            batch.create_index("ix_skill_artifacts_message_id", ["message_id"])


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
