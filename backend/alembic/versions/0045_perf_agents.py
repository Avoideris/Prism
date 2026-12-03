"""perf_agents: 压测机群（PPA）注册表

新建一张表，无存量数据、无回填。

**为什么是独立表而不是复用 `perf_results` 的某个字段**：机群是**长期实体**
（一台机器注册一次、心跳几个月），运行是**短命事件**；把机器身份塞进运行表
等于每次运行都重新描述一遍机器，"这台还在不在"就变成了"最近一次运行是谁跑的"，
掉线的机器会被上一次成功运行永远"证明"为在线。

**判据用 `has_table` 而不是 `try/except`**（见 `app/migration_guard.py` 模块 docstring：
"别各写 try/except 吞异常"）。`0000_initial` 走的是 `metadata.create_all(checkfirst=True)`，
所以：
- 空库 / 开发库（`create_all` 长出来的）→ 表已按当前 metadata 建好，这里整段跳过；
- 存量生产库（真 Alembic 链、表还不存在）→ 这里真正建表。
两种来路收敛到同一形状，由 `tests/test_migration_chain.py` 的"逐表逐列逐索引对齐"钉着。

**时间戳一律无 `server_default`**：与 `0036_audit_logs` 同一决定 —— 交给数据库会踩
`app/models/mixins.py` 记的那个坑（SQLite 的 `CURRENT_TIMESTAMP` 是 UTC、
MySQL 的 `NOW()` 是会话时区，两边都"看着像对的"却差 8 小时）。`created_at` /
`updated_at` 由 Python 侧 `mixins.utcnow()` 生成，走 ORM 的路径一律如此。

**索引**：`ix_perf_agents_id`（`IDMixin` 的 `index=True`，与 0036 同款）、
`ix_perf_agents_name`（唯一，令牌绑在它上面）、`ix_perf_agents_status`
（"在线机器有哪几台"）、`ix_perf_agents_last_heartbeat_at`（清扫循环判掉线，全表最热查询）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table

revision: str = "0045_perf_agents"
down_revision: Union[str, None] = "0044_role_data_scope"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("perf_agents"):
        # 目标已就位：create_all 长出来的开发库，或 0000_initial 建的空库。
        return

    op.create_table(
        "perf_agents",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        # 机器别名。唯一：令牌绑在它上面（见模型 docstring 第 1 条）。
        sa.Column("name", sa.String(length=128), nullable=False),
        # 只存哈希，绝不存明文令牌。
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        # online / busy / offline。无 server_default，默认值走 Python 侧。
        sa.Column("status", sa.String(length=16), nullable=False),
        # JSON 文本：{"http","db","max_users"}
        sa.Column("capabilities", sa.Text(), nullable=True),
        # JSON 文本：{"hostname","ip","cpu_count","mem_mb","version"}
        sa.Column("host_info", sa.Text(), nullable=True),
        # 掉线判定唯一依据。NULL = 从未上报。
        sa.Column("last_heartbeat_at", sa.DateTime(), nullable=True),
        # 瞬时指针，不加外键（理由见模型 docstring 第 4 条）。
        sa.Column("current_run_id", sa.Integer(), nullable=True),
        sa.Column("total_runs", sa.Integer(), nullable=False),
        sa.Column("total_requests", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_perf_agents_id", "perf_agents", ["id"])
    op.create_index("ix_perf_agents_name", "perf_agents", ["name"], unique=True)
    op.create_index("ix_perf_agents_status", "perf_agents", ["status"])
    op.create_index(
        "ix_perf_agents_last_heartbeat_at", "perf_agents", ["last_heartbeat_at"]
    )


def downgrade() -> None:
    if not has_table("perf_agents"):
        return
    op.drop_index("ix_perf_agents_last_heartbeat_at", table_name="perf_agents")
    op.drop_index("ix_perf_agents_status", table_name="perf_agents")
    op.drop_index("ix_perf_agents_name", table_name="perf_agents")
    op.drop_index("ix_perf_agents_id", table_name="perf_agents")
    op.drop_table("perf_agents")
