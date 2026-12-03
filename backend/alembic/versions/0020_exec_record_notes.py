"""persist plan notes on execution_records

Revision ID: 0020_exec_record_notes
Revises: 0019_api_fixtures
Create Date: 2026-08-22

计划期提示（`ExecPlan.notes`）此前只出现在 `/execution/run` 的即时响应里：跑完那一刻
的弹窗能看到，事后从记录列表或铃铛深链点开同一条记录就没了——`GET /execution/records/{id}`
是从 `execution_records` 读的，而这张表压根没存过这些话。

这批提示恰恰是**事后**最需要的：
  - "本次执行装载 N 个接口夹具（会话级 x、用例级 y）" —— 把"夹具没装载"和"装载了但
    没生效"分成两种可区分的症状（§5.39）；
  - "参数化展开 N 条" / "数据集超过上限已截断" —— 解释为什么执行项数和用例数不一致；
  - "套件启用了失败即停止，本次执行已自动切换为串行" —— 解释 workers 为什么没生效。

故补一列 JSON 数组文本。纯新增可空列，无回填：老记录该列为 NULL，接口回空数组，
前端那块提示区本来就是"有才渲染"，因此对存量数据完全无感。

开发库由 main.py 的 _heal_missing_columns 在重启时自动补出同一列，本迁移是生产口径。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns


revision: str = "0020_exec_record_notes"
down_revision: Union[str, None] = "0019_api_fixtures"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "execution_records", sa.Column("notes", sa.Text(), nullable=True), batch=False
    )


def downgrade() -> None:
    op.drop_column("execution_records", "notes")
