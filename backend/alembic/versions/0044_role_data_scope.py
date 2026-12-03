"""roles 数据域：data_scope + dept_ids

给角色加"数据域"维度，与已有的「部门归属」正交：

- `data_scope`：角色能看到哪些项目。取值 all / dept / dept_and_sub / self / custom。
  与 P0.5 的 `_can_view`（单行可见性：超管 / owner / 同部门 / 公共 NULL）是**两层**：
  `data_scope` 只在列表上做**收窄**，与 `_can_view` 取交集，绝不放宽后者。
- `dept_ids`：`data_scope=custom` 时的部门白名单，JSON 数组文本（如 "[1,3]"）。

两列均 **nullable 向后兼容**：存量角色为 NULL，读取端按最保守的 `self` 兜底
（见 app/core/scope.py），因此加列不会让任何现有角色意外看到更多数据。

幂等：用 add_missing_columns（开发库经 create_all + _heal_missing_columns 可能已有该列）。
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0044_role_data_scope"
down_revision: Union[str, None] = "0043_departments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "roles",
        # 数据域：all / dept / dept_and_sub / self / custom。NULL = 存量角色，读端兜底为 self。
        sa.Column("data_scope", sa.String(32), nullable=True),
        # custom 的部门白名单（JSON 数组文本）。仅 data_scope=custom 时有意义。
        sa.Column("dept_ids", sa.String(1000), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("roles", schema=None) as batch_op:
        batch_op.drop_column("dept_ids")
        batch_op.drop_column("data_scope")
