"""add api_fixtures (conftest-style shared setup/teardown)

Revision ID: 0019_api_fixtures
Revises: 0018_api_extractors
Create Date: 2026-08-22

接口夹具（需求 §5.39）：pytest `conftest.py` 那种「共享一份定义 + 装载后隐式生效 +
按作用域只跑一次 + 自动倒序收尾」的前后置。平台原有三层前后置（用例级 pre_*/post_*、
接口资产级 pre_script、脚本模板库）都不具备后两条，故新增独立表承载。

**为什么是独立表、不是 apis 上加 is_fixture 标记**：接口是资产、夹具是执行编排，同一
个接口可以既被夹具当 setup 用、又被普通用例当步骤引用。加标记会让两种身份共用一行、
"这次按哪种身份跑"只存在于代码里——同 0018 摘掉用例级提取器的那个理由。

纯新增表，不动任何存量列，因此 upgrade / downgrade 都是无损的。开发库另有
main.py 的 create_all + _heal_missing_columns 会在重启时自建此表，本迁移是生产口径。

外键刻意**不写 ondelete**（除 project_id）：SQLite 上 ondelete 默认不生效（PRAGMA
foreign_keys 关着），指望它做级联会静默失效。setup_api_id / teardown_api_id /
teardown_db_conn_id 的引用完整性靠应用层 409 守卫（delete_api / delete_db_connection），
删项目的级联靠 services/project_purge.py 的显式步骤表。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table


revision: str = "0019_api_fixtures"
down_revision: Union[str, None] = "0018_api_extractors"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("api_fixtures"):
        return  # 目标已就位：0000_initial 建的空库、或 create_all + 运行时补列长出来的老开发库

    op.create_table(
        "api_fixtures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        # session=整次执行只跑一次；case=每个执行项跑一次（参数化 N 行 = N 次）
        sa.Column("scope", sa.String(length=16), nullable=False, server_default="session"),
        sa.Column("setup_kind", sa.String(length=16), nullable=False, server_default="api"),
        sa.Column("setup_api_id", sa.Integer(), nullable=True),
        sa.Column("setup_language", sa.String(length=16), nullable=False, server_default="python"),
        sa.Column("setup_script", sa.Text(), nullable=True),
        # none / api / script / sql；sql 时 teardown_script 存 SQL 文本
        sa.Column("teardown_kind", sa.String(length=16), nullable=False, server_default="none"),
        sa.Column("teardown_api_id", sa.Integer(), nullable=True),
        sa.Column("teardown_language", sa.String(length=16), nullable=False, server_default="python"),
        sa.Column("teardown_script", sa.Text(), nullable=True),
        sa.Column("teardown_db_conn_id", sa.Integer(), nullable=True),
        # project=项目内任何执行都装载；suite=只在 suite_ids 里那些套件的执行里装载
        sa.Column("apply_to", sa.String(length=16), nullable=False, server_default="project"),
        sa.Column("suite_ids", sa.Text(), nullable=True),
        sa.Column("order_no", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["setup_api_id"], ["apis.id"]),
        sa.ForeignKeyConstraint(["teardown_api_id"], ["apis.id"]),
        sa.ForeignKeyConstraint(["teardown_db_conn_id"], ["db_connections.id"]),
    )
    op.create_index("ix_api_fixtures_project_id", "api_fixtures", ["project_id"])
    op.create_index("ix_api_fixtures_setup_api_id", "api_fixtures", ["setup_api_id"])
    op.create_index("ix_api_fixtures_teardown_api_id", "api_fixtures", ["teardown_api_id"])
    op.create_index(
        "ix_api_fixtures_teardown_db_conn_id", "api_fixtures", ["teardown_db_conn_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_api_fixtures_teardown_db_conn_id", table_name="api_fixtures")
    op.drop_index("ix_api_fixtures_teardown_api_id", table_name="api_fixtures")
    op.drop_index("ix_api_fixtures_setup_api_id", table_name="api_fixtures")
    op.drop_index("ix_api_fixtures_project_id", table_name="api_fixtures")
    op.drop_table("api_fixtures")
