"""notifications: 站内通知收件箱（右上角铃铛）

在此之前平台只有**站外**通知（`notify_configs` → 邮件/钉钉/飞书）：执行跑完、AI 对话
成功或失败，站内一条账都不留，右上角那个铃铛是纯装饰，红点写死在模板里永远亮着。
本表把这两类事件落成收件箱，铃铛才有东西可读、未读数才是真的。

三个设计决定写在这里，改表前先读：

1. **一个收件人一行**（`user_id` NOT NULL，扇出模型），不做"一条通知 + 一张已读关联表"。
   本平台的通知都是给具体人看的运行结果，没有"同一条内容给全员且要统计谁读了"的诉求。
   扇出之后未读数就是一句 count，不用联表；删用户随外键一起走干净。
2. **`source_id` 刻意没有外键**。它指向 `execution_records.id` 或 `chat_sessions.id`，
   但删掉一条执行记录不该把"它当初失败过"这段历史一起抹掉——站内通知是流水账而非投影。
   点进去按 id 取不到时，前端退化成"只标已读、不跳转"。
3. **`read_at` 可空即已读状态**（NULL = 未读），所以"点开就是已读"只是一次 UPDATE，
   不需要额外的布尔列去和时间戳互相校对。

两个复合索引各有明确的查询：`(user_id, read_at)` 给每 20 秒一轮的未读数统计；
`(user_id, category, source_id)` 给 AI 成功通知的"同会话只留最新一条"找旧条目。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table


revision: str = "0016_notifications"
down_revision: Union[str, None] = "0015_llm_import_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("notifications"):
        return  # 目标已就位：0000_initial 建的空库、或 create_all + 运行时补列长出来的老开发库

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("source_id", sa.Integer(), nullable=True),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_id", "notifications", ["id"])
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"])
    op.create_index("ix_notifications_user_read", "notifications", ["user_id", "read_at"])
    op.create_index(
        "ix_notifications_user_source",
        "notifications",
        ["user_id", "category", "source_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_notifications_user_source", table_name="notifications")
    op.drop_index("ix_notifications_user_read", table_name="notifications")
    op.drop_index("ix_notifications_user_id", table_name="notifications")
    op.drop_index("ix_notifications_id", table_name="notifications")
    op.drop_table("notifications")
