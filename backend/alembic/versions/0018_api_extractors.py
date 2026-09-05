"""move response extractors onto api assets (single source)

Revision ID: 0018_api_extractors
Revises: 0017_llm_api_key_text
Create Date: 2026-08-21

「提取变量」改为**只在接口资产上维护**（需求 §5.35）：
- `apis.extractors`：新增，JSON 数组，每元素 {name, source, expr, scope}。
- `test_cases.extractors`：删除。

为什么不是两处都留：用户原话「二个地方都有提取标量，系统很难判断去哪个」。两个源
必然要定优先级，而优先级只存在于代码里、界面上看不见——用例里配了一条却被接口那条
盖掉时，现场只会看到"变量没生效"。所以用例侧整列摘掉，不留读不到的死字段。

存量数据：用例级提取器**会被丢弃**（不可恢复），所以 upgrade 先把非空的行数与
用例 id 打印出来，再删列——让执行迁移的人看见丢的是哪几条，而不是默认它们不存在。
迁回（downgrade）只恢复列，恢复不了内容。

开发库走 main.py 的 _heal_missing_columns 运行时补列，它只补不删：老开发库里
test_cases.extractors 会作为一个谁都不读的空列留着（nullable，不影响写入）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_column, needs_column


revision: str = "0018_api_extractors"
down_revision: Union[str, None] = "0017_llm_api_key_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if needs_column("apis", "extractors"):
        with op.batch_alter_table("apis", schema=None) as batch_op:
            batch_op.add_column(sa.Column("extractors", sa.Text(), nullable=True))

    # 这条是本链里唯一**删列**的，判据方向也就反过来：列已经不在就整段跳过。
    # `0000_initial` 按当前 metadata 建库，`test_cases.extractors` 从一开始就不存在——
    # 不判的话下面那条 SELECT 会先炸在 "no such column: extractors" 上（还不是炸在 drop 上，
    # 报出来的名字对不上真正的原因）。
    if not has_column("test_cases", "extractors"):
        return

    # 删列前先报事实：哪些用例真配过提取器，删掉就没了。
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, name FROM test_cases "
            "WHERE extractors IS NOT NULL AND extractors <> '' AND extractors <> '[]'"
        )
    ).fetchall()
    if rows:
        listed = "; ".join(f"#{r[0]} {r[1]}" for r in rows)
        print(
            f"[0018_api_extractors] 以下 {len(rows)} 条用例的用例级提取器将被丢弃，"
            f"请到「接口管理 → 提取变量」重建：{listed}"
        )

    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.drop_column("extractors")


def downgrade() -> None:
    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("extractors", sa.Text(), nullable=True))

    with op.batch_alter_table("apis", schema=None) as batch_op:
        batch_op.drop_column("extractors")
