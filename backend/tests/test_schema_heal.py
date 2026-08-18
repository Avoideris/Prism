"""SQLite 缺列自愈（`main._heal_missing_columns`）回归测试。

锁定的语义：本函数跑在 `engine.begin()` 托管的事务里，**不得就地 commit**。
历史 Bug：循环内每补一列就 `conn.commit()`，提交会关掉外层上下文管理器持有的
事务，下一张表的 `inspector.has_table` 立刻抛
`InvalidRequestError: Can't operate on closed transaction inside context manager`
→ **应用启动直接失败**。这属于"平时不发作、一旦模型加列且老库缺列就必炸"的类型，
只有真的造出缺列场景才能复现，故此处显式 DROP 列来构造。
"""
from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from app.database import Base
from app.main import _heal_missing_columns


def _make_legacy_db(tmp_path, drops: list[tuple[str, str]]):
    """建一个全量库后 DROP 掉指定列，模拟"模型加了字段、老库还没有"的开发库。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for table, col in drops:
            conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {col}"))
    return engine


def test_heal_adds_missing_columns_without_breaking_the_transaction(tmp_path):
    """跨两张表各缺一列 → 都补回来，且整个过程不炸事务。

    选两张**不同**的表是关键：补完第一列后若就地 commit，紧接着处理下一张表的
    `inspector.has_table` 就会撞上已关闭的事务。同一张表内补多列碰不到这条路径。
    """
    drops = [("apis", "pre_script"), ("perf_plans", "metrics_url")]
    engine = _make_legacy_db(tmp_path, drops)

    with engine.begin() as conn:
        _heal_missing_columns(conn)  # 修复前这里抛 InvalidRequestError

    insp = inspect(engine)
    for table, col in drops:
        assert col in {c["name"] for c in insp.get_columns(table)}, f"{table}.{col} 未补回"


def test_heal_commits_via_outer_begin(tmp_path):
    """补列由外层 `begin()` 统一提交——退出上下文后新开连接仍能看到该列。"""
    engine = _make_legacy_db(tmp_path, [("apis", "pre_script")])

    with engine.begin() as conn:
        _heal_missing_columns(conn)

    # 换一条新连接读，确认已落盘而非只在原事务内可见
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info('apis')"))}
    assert "pre_script" in cols


def test_heal_is_idempotent(tmp_path):
    """库已是全量时再跑一次不应有任何 ALTER，也不应报错（启动每次都会跑）。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'full.db'}")
    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        _heal_missing_columns(conn)
        _heal_missing_columns(conn)
