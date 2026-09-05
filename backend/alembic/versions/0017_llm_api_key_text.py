"""Allow encrypted LLM credentials to exceed the legacy 512-byte column."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0017_llm_api_key_text"
down_revision: Union[str, None] = "0016_notifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.alter_column(
            "api_key",
            existing_type=sa.String(length=512),
            type_=sa.Text(),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.alter_column(
            "api_key",
            existing_type=sa.Text(),
            type_=sa.String(length=512),
            existing_nullable=False,
        )

