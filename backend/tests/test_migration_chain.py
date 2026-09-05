"""迁移链门禁：空库能不能一条命令升到 head，升完的形状对不对。

本轮发现的缺口就是"没人跑过一次空库升级"：0001 的 `down_revision` 是 None，而它第一句
就往 `execution_records` 上加列 —— 空库上 `alembic upgrade head` 死在第一条 revision。
本机看不出来是因为 dev 库由 `main.py` lifespan 的 `create_all` + `_heal_missing_columns`
长出来的，`alembic_version` 表在、里面一行都没有。

所以这里断的不是"命令没报错"（那句话在补 `0000_initial` 之前也能靠"根本没人跑"成立），
而是**升完的库与 `Base.metadata` 逐表逐列逐索引对得上**；再加一条 head→base→head 的回滚往返。

会红的情形（这才是门禁的价值）：
- 新增 revision 没加幂等判据 → `0000_initial` 建完就已经在了，再加一次炸在 duplicate column；
- 新增 revision 加的列不在模型里 → 落到 `_EXTRA_OK` 之外，要作者显式登记；
- downgrade 只在纸面上成立（本轮就抓到两条）→ 往返那条会红；
- 新增模型表/列没人建 → 这条门禁**测不出来**（`0000_initial` 走的就是 create_all，
  与模型天然同形）。它测的是"delta 们能不能在已就位的库上安全重放"。
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.config import settings
from app.database import Base
import app.models  # noqa: F401  让全部模型注册到 metadata


BACKEND = Path(__file__).resolve().parents[1]
ALEMBIC_DIR = BACKEND / "alembic"

# 库里有、模型里没有的列。唯一一处：模型撤了声明、SQLite 删列要整表重建所以留着
# （见 `app/models/ai.py` 的注释）。新增条目要连同"为什么模型里没有"一起写在这儿——
# 否则就是漏声明。
_EXTRA_OK = {("llm_configs", "usage_query_enabled")}


def _alembic_config(db_path: Path) -> Config:
    # 刻意不传 alembic.ini：env.py 里的 `fileConfig(config.config_file_name)` 会重配
    # 全局 logging（disable_existing_loggers 默认 True），跑在 pytest 进程里会顺手
    # 掐掉别的测试的日志。config_file_name 为 None 时那段就不执行。
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    # 占位：env.py 会用 settings.DATABASE_URL 覆盖它，但 get_section 必须先有这个键。
    cfg.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{db_path.as_posix()}")
    return cfg


def _head_revision() -> str:
    return ScriptDirectory.from_config(_alembic_config(Path("unused.db"))).get_current_head()


def _upgrade_head(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    command.upgrade(_alembic_config(db_path), "head")


def _downgrade(db_path: Path, target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    command.downgrade(_alembic_config(db_path), target)


def _sync_engine(db_path: Path):
    return create_engine(f"sqlite+pysqlite:///{db_path.as_posix()}", future=True)


def _stamped_version(db_path: Path) -> str | None:
    engine = _sync_engine(db_path)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    finally:
        engine.dispose()
    assert len(rows) <= 1, f"alembic_version 有 {len(rows)} 行，迁移链分叉了"
    return rows[0][0] if rows else None


def test_upgrade_head_on_empty_db_matches_metadata(tmp_path, monkeypatch):
    """空库 → `alembic upgrade head` → 形状等于 Base.metadata。"""
    db_path = tmp_path / "fresh.db"
    _upgrade_head(db_path, monkeypatch)

    assert _stamped_version(db_path) == _head_revision()

    engine = _sync_engine(db_path)
    try:
        insp = inspect(engine)
        actual_tables = set(insp.get_table_names()) - {"alembic_version"}
        expected_tables = set(Base.metadata.tables)
        assert actual_tables == expected_tables, (
            f"少建的表={sorted(expected_tables - actual_tables)} "
            f"多出来的表={sorted(actual_tables - expected_tables)}"
        )

        missing: list[str] = []
        extra: list[str] = []
        idx_missing: list[str] = []
        for name, table in Base.metadata.tables.items():
            actual_cols = {c["name"] for c in insp.get_columns(name)}
            expected_cols = set(table.columns.keys())
            missing += [f"{name}.{c}" for c in sorted(expected_cols - actual_cols)]
            extra += [
                f"{name}.{c}"
                for c in sorted(actual_cols - expected_cols)
                if (name, c) not in _EXTRA_OK
            ]
            actual_idx = {i["name"] for i in insp.get_indexes(name)}
            expected_idx = {i.name for i in table.indexes}
            idx_missing += sorted(expected_idx - actual_idx)

        assert not missing, f"库里缺这些列：{missing}"
        assert not extra, f"库里多出这些列（模型没声明，也不在 _EXTRA_OK 里）：{extra}"
        assert not idx_missing, f"库里缺这些索引：{idx_missing}"
    finally:
        engine.dispose()


def test_upgrade_head_on_create_all_db(tmp_path, monkeypatch):
    """老开发库（create_all + 运行时补列长出来的、`alembic_version` 空）能升到 head。

    这是本机 `atp_dev.db` 的真实形态。额外还原一处补列痕迹：`_heal_missing_columns`
    只补不删，所以老库上 0018 摘掉的 `test_cases.extractors` 还在——顺带把 0018 那条
    **反方向**判据（列还在就照旧删）压到。
    """
    db_path = tmp_path / "legacy.db"
    engine = _sync_engine(db_path)
    try:
        Base.metadata.create_all(bind=engine)
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE test_cases ADD COLUMN extractors TEXT"))
            # 造一条**配过提取器**的用例：0018 删列前会把它打印出来（丢的是哪几条要让人看见），
            # 空表的话那段 print 分支根本不走。非空列都得显式给值——python 侧 default 走 ORM，
            # 这里是裸 SQL。
            conn.execute(
                text(
                    "INSERT INTO test_cases (project_id, name, case_type, pre_language,"
                    " post_language, extractors) VALUES"
                    " (1, '老用例', 'api', 'python', 'python', '[{\"name\":\"tok\"}]')"
                )
            )
        assert "extractors" in {c["name"] for c in inspect(engine).get_columns("test_cases")}
    finally:
        engine.dispose()

    _upgrade_head(db_path, monkeypatch)

    assert _stamped_version(db_path) == _head_revision()
    engine = _sync_engine(db_path)
    try:
        cols = {c["name"] for c in inspect(engine).get_columns("test_cases")}
        assert "extractors" not in cols, "0018 没把用例级 extractors 列摘掉"
    finally:
        engine.dispose()


def test_dev_db_copy_upgrades_to_head(tmp_path, monkeypatch):
    """真机 dev 库的**副本**能升到 head（原库一个字节都不碰）。

    造数造不出用户库里攒了几个月的形状，所以直接拷一份来跑；库不在就跳过
    （CI / 别人的机器上没有它，这不算失败）。
    """
    dev_db = BACKEND / "atp_dev.db"
    if not dev_db.exists():
        pytest.skip("本机没有 atp_dev.db")

    db_path = tmp_path / "dev_copy.db"
    shutil.copy2(dev_db, db_path)
    before = dev_db.stat()

    _upgrade_head(db_path, monkeypatch)
    assert _stamped_version(db_path) == _head_revision()

    after = dev_db.stat()
    assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns), "动到了真库"


def test_downgrade_base_round_trip(tmp_path, monkeypatch):
    """head → base → head 走得通，且回到 base 时表全清。

    `alembic downgrade` 这条路此前**从来没被跑过**（`alembic_version` 一直是空的，
    根本降不动），所以里面攒了两处只在纸面上成立的 downgrade：
    - 0014 用裸 `drop_column` 摘 `knowledge_bases.embedding_llm_config_id`，
      而模型上这列带外键，SQLite 直接拒绝（要走 batch 重建）；
    - 0004 按写死的名字 `drop_constraint`，SQLite 的外键没有名字。
    这条门禁就是防这两类东西再长回来——回滚是出事时才用的路，不能等到出事那天才发现它不通。
    """
    db_path = tmp_path / "round_trip.db"
    _upgrade_head(db_path, monkeypatch)

    _downgrade(db_path, "base", monkeypatch)
    engine = _sync_engine(db_path)
    try:
        left = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert not left, f"降到 base 之后还剩这些表：{sorted(left)}"
    finally:
        engine.dispose()
    assert _stamped_version(db_path) is None

    # 再升回去：证明降级留下的不是个升不动的半残库
    _upgrade_head(db_path, monkeypatch)
    assert _stamped_version(db_path) == _head_revision()
    engine = _sync_engine(db_path)
    try:
        assert set(inspect(engine).get_table_names()) - {"alembic_version"} == set(Base.metadata.tables)
    finally:
        engine.dispose()
