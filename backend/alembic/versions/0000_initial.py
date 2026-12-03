"""initial schema — build every base table from an empty database

Revision ID: 0000_initial
Revises:
Create Date: 2026-08-25

这一环此前**是缺的**：0001 的 `down_revision` 是 None，而它第一句就是
`batch_alter_table("execution_records")` —— 空库上 `alembic upgrade head` 在第一条 revision
就死在 `no such table: execution_records`。基线 §1 写的是「数据库 MySQL（开发期 SQLite 降级）」，
而 `app/main.py` 的 lifespan 注释写着「生产环境应改用 Alembic 迁移，不依赖 create_all」——
那句话在本文件出现之前是**不成立的**。本机永远看不出来：dev 库是 create_all + 运行时补列长出来的，
从来没跑过迁移链（`alembic_version` 表在、里面一行都没有）。
挂账见 `docs/prd/PRD-自动化测试平台.md` 第 9 条、`docs/需求覆盖审计_2026-08-15.md` 第 5 条、
`docs/需求覆盖审计_2026-08-20.md` 第 4 条 —— 三轮审计都记着，没人跑过一次空库升级。

**这里建的是「当前」形状，不是「0001 之前」的历史形状。**
手写 34 张表的历史快照既容易抄漏又没人验得动，所以走 `metadata.create_all(checkfirst=True)`：
- 空库 → 一次建到当前形状；后面 0001–0020 逐条发现"已经在了"就跳过（判据见 `app/migration_guard.py`）。
- 老库（create_all 长出来的、或停在链中间的 MySQL）→ 这里 checkfirst 全跳过，缺的那几条 delta 照旧执行。
两种来路都收敛到同一个形状，这是本文件唯一的承诺，由 `tests/test_migration_chain.py` 钉着。

**代价要说清**：这条链因此**不能重放历史中间态**（"0007 那天的库长什么样"在这里问不出来），
要那个去 git 看 0001–0020 的原始 diff。换来的是"空库一条命令能起来"——那才是部署要的东西。
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0000_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _metadata():
    # 在函数里 import：模块导入期就拉起 app.* 会让 `alembic history` 这类不连库的命令
    # 也去读 settings / 建 engine。
    from app.database import Base
    import app.models  # noqa: F401  让全部模型注册到 metadata（少一张表就少建一张）

    return Base.metadata


def upgrade() -> None:
    _metadata().create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    # 整库回到空。`alembic downgrade base` 的语义就是这个，不做半吊子保留。
    _metadata().drop_all(bind=op.get_bind(), checkfirst=True)
