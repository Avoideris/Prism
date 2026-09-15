"""audit_logs: 操作审计流水账（§1.12b · PRD `OBS-01`）

改动前全仓**没有审计表**（36 张表里一张都没有）、没有写入钩子、没有查询接口：
"谁在什么时候改了权限 / 轮换了 CI token / 登录失败了"在库里查不到，只能翻文本日志，
而文本日志没有保留期、没有归属维度、也没有查询面。

三个设计决定写在这里，改表前先读：

1. **append-only 流水账**：一条操作一行，不更新、不级联删除。因此 `actor_id` /
   `target_id` **刻意不加外键** —— 删掉一个用户不该把"他当初做过什么"一起抹掉，
   那正是审计要保住的东西（与 0016 给 `notifications.source_id` 不加外键同源）。
   只有 `created_at`，没有 `updated_at`：那一列在流水账里永远是噪声。
2. **`outcome` 是派生列**：由 `status_code` 推出（`core/audit.outcome_of`），存下来
   只为让"有没有人在越权试探"变成一句 `WHERE outcome = 'denied'`。派生关系由
   `tests/test_audit.py` 钉住，不构成第二份事实来源。
3. **`detail` 是脱敏后的 JSON 文本，绝不落请求体**。落报文等于把口令与 API Key
   写进一张长期留存的表；`core/audit.redact_detail` 还会按键名再兜一层。

五个索引各自对应一句真实查询：按时间倒序（列表默认序 + 保留期清理扫描）、
"某人最近做了什么"、"谁改过权限"、"谁动过这条资源"、"有没有越权试探"。

`actor_name` 存的是**当时的**名字快照（不是外键 join 出来的现值）：用户改名或删号
之后，`actor_id` 还是那个稳定主键，而这一列让那条记录仍读得懂。

开发库由 `create_all` 长出来、不带 `alembic_version`，本迁移因此以 `has_table` 守卫，
`main.lifespan` 的启动流程不需要额外回填（新表没有存量行）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table

revision: str = "0036_audit_logs"
down_revision: Union[str, None] = "0035_ci_callback_url"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("audit_logs"):
        # 目标已就位：create_all 长出来的开发库，或 0000_initial 建的空库。
        return

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        # 无 server_default：时间戳一律由 Python 侧 `mixins.utcnow()` 生成。
        # 交给数据库会踩 mixins.py 记的那个坑（SQLite 的 CURRENT_TIMESTAMP 是 UTC、
        # MySQL 的 NOW() 是会话时区，两边都"看着像对的"却差 8 小时）。
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("actor_name", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=True),
        sa.Column("target_type", sa.String(length=64), nullable=True),
        sa.Column("target_id", sa.String(length=64), nullable=True),
        sa.Column("method", sa.String(length=8), nullable=False),
        sa.Column("path", sa.String(length=512), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.String(length=255), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_id", "audit_logs", ["id"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])
    op.create_index("ix_audit_logs_actor", "audit_logs", ["actor_type", "actor_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_target", "audit_logs", ["target_type", "target_id"])
    op.create_index("ix_audit_logs_outcome", "audit_logs", ["outcome"])


def downgrade() -> None:
    # 审计数据的删除是**不可逆**的（这正是审计存在的意义）。
    # 这里如实提供删表，但在文档里写清楚：一旦 downgrade，历史操作记录就没了。
    op.drop_index("ix_audit_logs_outcome", table_name="audit_logs")
    op.drop_index("ix_audit_logs_target", table_name="audit_logs")
    op.drop_index("ix_audit_logs_action", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor", table_name="audit_logs")
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_id", table_name="audit_logs")
    op.drop_table("audit_logs")
