"""test_scripts: source 列（手写脚本 / 录制产物分流）

Revision ID: 0031_test_script_source
Revises: 0030_skill_export_settings
Create Date: 2026-09-10

前置条件面板的脚本库与 UI 录制产物同居 `test_scripts` 一张表，但用途不交：
面板要的是"能被前置条件引用的人写脚本"，录制落下的 codegen 正文只是存档。
没有来源标记时列表把两者一起摆出来，真正能引用的那几条被淡化。

`source` 默认 `manual`——旧行、新建脚本行为不变；只有录制写入点显式标 `recording`。

存量回填只在**本次真正补出该列**时执行（`add_missing_columns` 的返回值即判据），
按录制写入点的命名约定 `xxx（录制脚本）` 认定。已有该列的库不动：那说明来源
可能已被人工归类过，重放迁移不该把它冲掉。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0031_test_script_source"
down_revision: Union[str, None] = "0030_skill_export_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    added = add_missing_columns(
        "test_scripts",
        sa.Column(
            "source",
            sa.String(length=16),
            nullable=False,
            server_default="manual",
        ),
    )
    if "source" not in added:
        return
    # 回填：录制写入点固定用「（录制脚本）」后缀命名（见 api/v1/testdesign/recording.py
    # 的 _materialize_recording）。这是补列那一刻唯一能用的判据——列是新加的，
    # 库里不可能已有别的来源信息。
    op.execute(
        sa.text(
            "UPDATE test_scripts SET source = 'recording' "
            "WHERE name LIKE '%（录制脚本）'"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("test_scripts", schema=None) as batch_op:
        batch_op.drop_column("source")
