"""llm_configs: 导入来源痕迹（source / source_ref）

cc-switch 导入（§3.1）需要认出"这条配置是从哪导来的"，否则重复导入会在故障转移链上
凭空堆出一批同地址同 Key 的孪生配置——而故障转移的候选集是按 priority 遍历的，
重复节点意味着同一个挂掉的中转会被连着试好几次，把真正可用的下游挤到超时之后。

只按 name 去重不够：用户在 cc-switch 里给同一个中转改个备注名，再导一次就是新名字。
所以存来源侧的稳定键 source_ref = "{providers.id}@{app_type}"（cc-switch 的 providers
表主键就是这个二元组）。

两列都可空：存量配置是页面手工建的，source 为 NULL 即"手工"，不回填成 "manual"
——回填等于宣称"我知道这些是手工建的"，而 0007 之前的库里并没有这个信息。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns


revision: str = "0015_llm_import_source"
down_revision: Union[str, None] = "0014_kb_embedding_provider"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 纯 add_column（batch=False）：SQLite 上加可空列不需要重建表，llm_configs 被 chat_sessions
    # 和 knowledge_bases 的外键指着，能不重建就不重建（同 0007/0014 的判断）。
    add_missing_columns(
        "llm_configs",
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("source_ref", sa.String(length=128), nullable=True),
        batch=False,
    )


def downgrade() -> None:
    op.drop_column("llm_configs", "source_ref")
    op.drop_column("llm_configs", "source")
