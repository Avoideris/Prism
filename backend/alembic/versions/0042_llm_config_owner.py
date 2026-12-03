"""llm_configs: 归属字段（created_by）+ 权限点拆分的存量角色升级

大模型配置此前是"公共资产"：所有人看到所有配置（含 base_url）、都能编辑删除。
加归属列后：普通用户只看到自己创建的 + 系统配置（created_by IS NULL），
base_url 对非本人非 admin 脱敏；admin 仍看全部、管全部。

权限点同步拆分（存量角色升级，seed 启动幂等执行）：
  ai:manage → ai:chat + ai:usage + llm:manage（老点保留不删，兼容期双认）
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0042_llm_config_owner"
down_revision: Union[str, None] = "0041_llm_config_price"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    added = add_missing_columns(
        "llm_configs",
        sa.Column("created_by", sa.Integer(), nullable=True),
    )
    # FK 约束单独建（add_missing_columns 只管列）：MySQL 支持 ADD CONSTRAINT，SQLite batch 表里建。
    if "created_by" in added:
        try:
            op_bind = sa.text("ALTER TABLE llm_configs ADD CONSTRAINT fk_llm_configs_created_by FOREIGN KEY (created_by) REFERENCES users (id)")
            from alembic import op
            op.execute(op_bind)
        except Exception:
            # SQLite / 约束已存在：列已加成功即可，FK 缺失不影响逻辑（应用层不用它做级联）
            pass

    # ---- 权限点拆分的存量升级：有 ai:manage 的角色补三个新点 ----
    from alembic import op
    upgrade_sql = sa.text(
        "UPDATE roles SET permissions = REPLACE(CONCAT(permissions, ',ai:chat,ai:usage,llm:manage'), ',,', ',') "
        "WHERE permissions IS NOT NULL AND permissions != '' AND FIND_IN_SET('ai:manage', permissions) > 0 "
        "AND (FIND_IN_SET('ai:chat', permissions) = 0 OR FIND_IN_SET('llm:manage', permissions) = 0)"
    )
    try:
        op.execute(upgrade_sql)
    except Exception:
        pass


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.drop_column("created_by")
