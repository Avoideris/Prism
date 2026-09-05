"""迁移幂等判据：同一条 revision 可能面对「目标已经就位」的库。

**为什么放在 `app/` 而不是 `alembic/`**：alembic 的版本文件是按路径加载的（不是 import），
`alembic/` 目录也不是包；而 `from alembic import xxx` 会解析到**装在 site-packages 里的
alembic 库**上，报 ImportError。`alembic.ini` 里 `prepend_sys_path = .` 让 `backend/` 在
sys.path 上，所以版本文件里能 `from app.migration_guard import ...`——这是唯一 import 得到的位置。

本仓的库有三种来路，历史上只有第一种能跑迁移链：

1. 走 `alembic upgrade head` 的库；
2. 走 `app/main.py` lifespan 里 `Base.metadata.create_all` + `_heal_missing_columns` 长出来的
   开发库（本机 `atp_dev.db` 就是这种，`alembic_version` 表在但**一行都没有**）；
3. 新增的 `0000_initial` 建出来的空库——它按**当前** metadata 建表，所以 0001–0020 要加的列
   在它建完的那一刻就全都在了。

于是每条 delta 都必须能面对「这一步其实已经做过了」。判据统一放这里，别在 19 个文件里各写一遍
`try/except OperationalError`——吞异常会把"已经做过"和"真的失败了"混成一件事。

**判据必须逐项，不能整条 revision 一起判。** 一起判会踩到「列在、索引不在」：
`_heal_missing_columns` 只补列、**不补索引**，所以老开发库上 0013 的两个列都在、
`ix_test_cases_param_dataset_id` 却从来没建过；一起判就判成"没应用过"，重新 add_column，
炸在 `duplicate column name: param_dataset_id` 上。另一种同形的坑是**模型里没有、库里有**的列
（本仓唯一一处：`llm_configs.usage_query_enabled`），它让 0007 的两列在 `0000_initial` 建的库上
一个在一个不在。所以：列用 `add_missing_columns`，索引用 `create_index_if_missing`，
表用 `has_table`，约束按现状取（`fk_ondelete`）。

注意 `has_column` 这类查询必须在进入 `op.batch_alter_table(...)` **之前**做：batch 模式在
SQLite 上是"建新表-拷数据-换名"，进去之后反射看到的是过程中的副本，判据会失真。

判据够不够全由 `tests/test_migration_chain.py` 钉着：空库 / create_all 老库 / 真机 dev 库副本
三条路都要能升到 head，且升完的形状等于 `Base.metadata`。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


def _insp():
    return inspect(op.get_bind())


def has_table(table: str) -> bool:
    return _insp().has_table(table)


def has_column(table: str, column: str) -> bool:
    """表不存在时返回 False——但调用方要当成「跳过」，不是「去补」：
    往不存在的表上 add_column 一样会炸，而表不存在说明这库不是本链管的。
    """
    insp = _insp()
    if not insp.has_table(table):
        return False
    return column in {c["name"] for c in insp.get_columns(table)}


def needs_column(table: str, column: str) -> bool:
    """真的该加这一列：表在、列不在。加一列时用它，加多列用 `add_missing_columns`。"""
    insp = _insp()
    if not insp.has_table(table):
        return False
    return column not in {c["name"] for c in insp.get_columns(table)}


def add_missing_columns(table: str, *columns: sa.Column, batch: bool = True) -> tuple[str, ...]:
    """只加库里还没有的列，返回真加了哪些（一列都不缺就一句 DDL 都不发）。

    `batch=True` 走 `batch_alter_table`：SQLite 上只有 add_column/create_index 时
    alembic 不会重建表（见 `alembic/ddl/sqlite.py` 的 requires_recreate_in_batch），
    所以带 server_default 的列也能安全加。原本就写成裸 `op.add_column` 的那几条
    （0010/0012/0015/0020）传 `batch=False` 保持原样——那些表被外键指着，不重建更省事。

    表不在就整段跳过：往不存在的表上加列一样会炸，而表不在说明这库不是本链管的
    （`0000_initial` 之后不该出现这种情况）。
    """
    insp = _insp()
    if not insp.has_table(table):
        return ()
    have = {c["name"] for c in insp.get_columns(table)}
    todo = [c for c in columns if c.name not in have]
    if not todo:
        return ()
    if batch:
        with op.batch_alter_table(table, schema=None) as batch_op:
            for col in todo:
                batch_op.add_column(col)
    else:
        for col in todo:
            op.add_column(table, col)
    return tuple(c.name for c in todo)


def create_index_if_missing(name: str, table: str, columns: list[str], *, unique: bool = False) -> None:
    """索引单独判：老开发库上"列已补、索引没建"是常态（见模块 docstring）。"""
    insp = _insp()
    if not insp.has_table(table):
        return
    if name in {i["name"] for i in insp.get_indexes(table)}:
        return
    op.create_index(name, table, columns, unique=unique)


def fk_ondelete(table: str, column: str) -> str | None:
    """取该列外键的 ondelete 规则（大写）；没有外键或表不在时 None。

    0004 要把 `skill_artifacts.session_id` 的外键改成 SET NULL。在 `0000_initial`
    建出来的库上它一开始就是 SET NULL，不该再动一次——所以要按**现状**判，
    而不是按"这条迁移跑过没有"判。
    """
    insp = _insp()
    if not insp.has_table(table):
        return None
    for fk in insp.get_foreign_keys(table):
        if column in (fk.get("constrained_columns") or []):
            rule = (fk.get("options") or {}).get("ondelete")
            return str(rule).upper() if rule else None
    return None
