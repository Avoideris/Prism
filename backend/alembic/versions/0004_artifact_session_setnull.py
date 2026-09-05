"""decouple skill artifacts session_id to SET NULL on session delete

Revision ID: 0004_artifact_session_setnull
Revises: 0003_perf_metrics_url
Create Date: 2026-08-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import fk_ondelete, has_table


revision: str = "0004_artifact_session_setnull"
down_revision: Union[str, None] = "0003_perf_metrics_url"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _reset_session_fk(ondelete: str | None) -> None:
    """把 `skill_artifacts.session_id` 的外键换成指定的 ondelete 规则。

    SQLite 与 MySQL 两条路差别很大，upgrade / downgrade 共用这一处，避免只改一边。
    """
    bind = op.get_bind()
    fk_name = None
    for fk in sa.inspect(bind).get_foreign_keys("skill_artifacts"):
        if "session_id" in (fk.get("constrained_columns") or []):
            fk_name = fk.get("name")
            break

    if bind.dialect.name == "sqlite":
        # **不能按名字删**：SQLite 的外键从来没有名字（`sqlite_master` 里就是裸的
        # `FOREIGN KEY(session_id) REFERENCES chat_sessions (id)`），
        # `drop_constraint("skill_artifacts_session_id_fkey")` 只会报 "No such constraint"。
        # 本机 create_all 长出来的老库正是这个形态——这条迁移在它上面一次都跑不过去。
        # 走整表重建：拿**反射**出来的表定义（不是模型的，历史迁移不该跟着模型漂），
        # 把那条外键换掉，再交给 batch 重建。
        # 反射的列上带的 ForeignKey 属于表级约束（`ForeignKey.constraint` 非空），
        # SQLAlchemy 复制列时会跳过它，所以从 constraints 里摘掉就是真摘掉了。
        table = sa.Table("skill_artifacts", sa.MetaData(), autoload_with=bind)
        for const in list(table.constraints):
            if isinstance(const, sa.ForeignKeyConstraint) and "session_id" in {
                c.name for c in const.columns
            }:
                table.constraints.discard(const)
        table.append_constraint(
            sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.id"], ondelete=ondelete)
        )
        # 不加任何 op：recreate="always" 让 batch 按 copy_from 的定义重建并搬数据。
        with op.batch_alter_table("skill_artifacts", copy_from=table, recreate="always"):
            pass
        return

    # MySQL：外键有名字，但叫什么取决于这张表当初是谁建的（迁移链建的叫
    # skill_artifacts_session_id_fkey，create_all 建的叫 skill_artifacts_ibfk_N），
    # 所以按反射到的名字删，不写死。
    if not fk_name:
        raise RuntimeError(
            "skill_artifacts.session_id 上没有外键约束；"
            "请先确认这张表是怎么建出来的（预期由 0000_initial 或 create_all 建）"
        )
    with op.batch_alter_table("skill_artifacts", schema=None) as batch_op:
        batch_op.drop_constraint(fk_name, type_="foreignkey")
        batch_op.create_foreign_key(
            "skill_artifacts_session_id_fkey",
            "chat_sessions",
            ["session_id"],
            ["id"],
            ondelete=ondelete,
        )


def upgrade() -> None:
    # 基线 §3.4：删除会话不影响 Skills 产物。把 session_id 外键改为 ondelete=SET NULL。
    #
    # 这条是本链里唯一改**约束**而不是加列的，判据也就不能按"列在不在"来。按现状取 ondelete：
    # 0000_initial 建出来的库一开始就是 SET NULL，不该再动一次。
    if not has_table("skill_artifacts"):
        return
    if fk_ondelete("skill_artifacts", "session_id") == "SET NULL":
        return  # 目标已就位
    _reset_session_fk("SET NULL")


def downgrade() -> None:
    if not has_table("skill_artifacts"):
        return
    if fk_ondelete("skill_artifacts", "session_id") is None:
        return  # 已经是"不带 ondelete"的形态
    _reset_session_fk(None)
