"""recording sessions (浏览器录制会话落库)

Revision ID: 0023_recording_sessions
Revises: 0022_skill_update_check
Create Date: 2026-09-05

背景：录制会话此前只活在 `browser_recorder._recordings` 这个进程内字典里，存活判定
靠 `process.poll()`。这套做法只对**服务端录制**成立——浏览器是后端自己 Popen 起来的。
新增的**本机录制**（浏览器在用户自己电脑上，录完把 codegen 脚本 POST 回来）没有任何
服务端进程可 poll，而且时间跨度更长（用户慢慢点几分钟到几十分钟，期间后端很可能
--reload 或滚更重启一次），内存态一丢用户白录。本表就是这个状态机的落点。

三处刻意的建模选择：
  - 主键是 uuid hex 字符串而非自增整数：与 `browser_recorder.Recording.id` 同形，
    `/recordings/{id}` 这一组路径参数两种来源共用，不必按来源分流；
  - `token_hash` 存 sha256 而非明文：一次性回传 token 明文只在创建时回一次；
  - `user_id` 不带 ondelete：录制会话是过程数据，删用户不该级联删掉它（也不该
    因为它挡住删用户）——过期会话由懒清扫带走，见 `local_recording.sweep_expired_sessions`。

时间列用 `sa.DateTime()`：`UTCDateTime` 是 TypeDecorator，DDL 落下来就是 DATETIME，
与 `0021_schedule_tasks` 那批列同形（迁移链门禁按列类型比对）。

开发库由 main.py lifespan 的 create_all 直接长出同一张表，本迁移是生产口径。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table

revision: str = "0023_recording_sessions"
down_revision: Union[str, None] = "0022_skill_update_check"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("recording_sessions"):
        return  # 目标已就位：0000_initial 建的空库、或 create_all 长出来的老开发库

    op.create_table(
        "recording_sessions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("script", sa.Text(), nullable=True),
        sa.Column("client_version", sa.String(length=32), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_recording_sessions_project_id", "recording_sessions", ["project_id"])
    op.create_index("ix_recording_sessions_user_id", "recording_sessions", ["user_id"])
    op.create_index("ix_recording_sessions_status", "recording_sessions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_recording_sessions_status", table_name="recording_sessions")
    op.drop_index("ix_recording_sessions_user_id", table_name="recording_sessions")
    op.drop_index("ix_recording_sessions_project_id", table_name="recording_sessions")
    op.drop_table("recording_sessions")
