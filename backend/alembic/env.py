"""Alembic 迁移环境配置（同步引擎，autogenerate 用）。"""
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import settings
from app.database import Base
import app.models  # noqa: F401  确保所有模型被注册到 metadata

config = context.config

# 用应用配置覆盖 URL：迁移走同步驱动，把异步驱动换成对应的同步驱动。
# aiosqlite 也要换——否则 SQLite 开发库上根本跑不了迁移链（alembic 用的是同步引擎），
# 迁移只能在 MySQL 上验证，缺迁移的问题就会一直被开发期的运行时补列掩盖。
sync_url = (
    settings.DATABASE_URL
    .replace("+aiomysql", "+pymysql")
    .replace("+aiosqlite", "+pysqlite")
)
config.set_main_option("sqlalchemy.url", sync_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _widen_version_table(connection) -> None:
    """把 alembic_version.version_num 放宽到 VARCHAR(64)，仅 MySQL 需要。

    alembic 1.13 在建版本表时把这一列**硬编码**成 String(32)（没有配置项），而本仓库
    存在 34 字符的 revision id：0011_recorded_scripts_skill_reason。SQLite 不校验
    VARCHAR 长度，所以开发库一路正常；MySQL 在把 0011 写进版本表的那一刻报
    1406 Data too long for column 'version_num'，迁移链在 0011 断掉、后端永远起不来。

    alembic 建版本表用的是 checkfirst，这里先按 64 建好（或把已存在的列改宽），
    它就会直接复用，不会再按 32 重建。放在迁移事务里执行，与其它 DDL 迁移一致。
    """
    if connection.dialect.name not in ("mysql", "mariadb"):
        return
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS alembic_version ("
        " version_num VARCHAR(64) NOT NULL,"
        " CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
    )
    connection.exec_driver_sql(
        "ALTER TABLE alembic_version MODIFY version_num VARCHAR(64) NOT NULL"
    )


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            _widen_version_table(connection)
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
