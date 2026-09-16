"""chat_messages: token 用量四列（§1.12c · PRD `OBS-02`）

在此之前 `chat_messages` 只有 `model` / `provider` / `duration_ms` —— 知道"谁答的、
花了多久"，但**答一次花了多少钱查不到**。全仓也从未读过 LLM 响应的 `usage` 字段
（唯一同名命中是 `llm_configs.usage_query_enabled`，那是另一件事；`builtins.py` 里的
`usage` 是技能参数的"调用写法"字符串）。

四列都是可空，**没有存量回填**：老数据确实没采过用量，补一个 0 或按字数估算出来的数
比留 NULL 更糟 —— 估算值混进真值后，这一列再也不能用来对账，而"对账"是它唯一的用途。
NULL 的语义由 `usage_note` 分开标注：

- `prompt_tokens IS NULL` + `usage_note IS NULL` → 这一轮**压根没连上模型**
  （正文是本地降级文案或技能原始输出），tokens 必然空，属正常；
- `prompt_tokens IS NULL` + `usage_note` 有值 → **连上了但上游没给 usage**，
  即计量有洞，要能一眼查出来（`WHERE usage_note IS NOT NULL`）。

不留一个裸 NULL 的原因就在这里：两种成因完全不同的情况挤在一个 NULL 里，
后者会被前者永久掩盖。

`usage_note` 取 String(64) 而不是布尔：将来要区分"上游不支持 stream_options"、
"上游回了 usage 但字段是空的"、"非流式响应体里没有 usage"这几种洞，得能写进去。
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0037_chat_message_usage"
down_revision: Union[str, None] = "0036_audit_logs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "chat_messages",
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("usage_note", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    # 删列即丢掉已采集的用量，**不可逆**（上游不会重发那些数字）。
    # 如实提供，但要清楚：downgrade 之后再 upgrade 回来，历史用量全是 NULL。
    from alembic import op

    with op.batch_alter_table("chat_messages", schema=None) as batch_op:
        batch_op.drop_column("usage_note")
        batch_op.drop_column("total_tokens")
        batch_op.drop_column("completion_tokens")
        batch_op.drop_column("prompt_tokens")
