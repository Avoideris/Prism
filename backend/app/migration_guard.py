"""迁移幂等判据：同一条 revision 可能面对「目标已经就位」的库。

放在 app/ 而非 alembic/：alembic/ 不是包，from alembic import 会解析到 site-packages；
alembic.ini 的 prepend_sys_path=. 让版本文件能 from app.migration_guard import。

库有三种来路：alembic upgrade head、create_all + _heal_missing_columns 长出的开发库
（alembic_version 空表）、0000_initial 建的空库（按当前 metadata，后续列一开始就全在）。
所以每条 delta 都要能面对「这步已做过」，判据统一放这里，别各写 try/except 吞异常。

判据必须逐项，不能整条 revision 一起判：_heal_missing_columns 只补列不补索引，会踩到
「列在、索引不在」；模型里没有、库里有的列（llm_configs.usage_query_enabled）也同形。
故列用 add_missing_columns、索引用 create_index_if_missing、表用 has_table、约束用 fk_ondelete。
has_column 这类查询必须在进入 op.batch_alter_table 之前做（batch 模式下反射看到的是副本）。
判据够不够全由 tests/test_migration_chain.py 钉着。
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
    """只加库里还没有的列，返回真加了哪些（不缺就不发 DDL）。

    batch=True 走 batch_alter_table（SQLite 上只加列/索引时不重建表，带 server_default 也安全）；
    被外键指着的表传 batch=False（0010/0012/0015/0020）。表不在就整段跳过。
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

    0004 改 skill_artifacts.session_id 为 SET NULL；0000_initial 建的库上它本就是 SET NULL，
    故按现状判而非按迁移跑过没有判。
    """
    insp = _insp()
    if not insp.has_table(table):
        return None
    for fk in insp.get_foreign_keys(table):
        if column in (fk.get("constrained_columns") or []):
            rule = (fk.get("options") or {}).get("ondelete")
            return str(rule).upper() if rule else None
    return None
