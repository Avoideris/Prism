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
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
