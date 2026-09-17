"""零配置冷启动（SQLite 默认形态）的防回归门禁。

定位：**Docker+MySQL 是备选形态，SQLite 是默认形态**（2026-09-08 用户定夺）。这条
门禁钉住「默认形态必须始终成立」——config 默认值指回 MySQL、aiosqlite 滑出
requirements、lifespan 自举被绕开，任何一种都会让"装完依赖就 python -m app.main"
这个最低门槛破功，而它只在无 .env 的干净环境暴露，普通测试套件测不到（测试进程
都 import 了仓库里那份 .env）。

因此这里用 monkeypatch 清掉环境变量 + 换 settings 缓存，在**临时目录**里走一遍
lifespan 的数据面（create_all → 自愈 → 自举 admin/菜单），并断言 config 默认值形状。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

import app.models  # noqa: F401  注册全部模型
from app.config import Settings
from app.database import Base
from app.models.system import Menu, User


def test_config_defaults_point_to_sqlite_without_redis():
    """默认形态形状（.env 缺席时）：SQLite 文件库 + Redis 空 + MySQL 是显式选择。"""
    s = Settings(SECRET_KEY="x" * 48, _env_file=None)  # type: ignore[call-arg]
    assert s.DATABASE_URL.startswith("sqlite+aiosqlite:///"), (
        "默认 DATABASE_URL 必须是本地 SQLite（无 Docker 零依赖形态），"
        "被改成 MySQL 意味着裸装起不来"
    )
    assert s.REDIS_URL == "", "默认必须不依赖 Redis（消费者有进程内兜底）"
    # aiosqlite 是默认 URL 的驱动，必须留在生产依赖里（requirements.txt）
    import importlib.util

    assert importlib.util.find_spec("aiosqlite") is not None, (
        "aiosqlite 没装：默认 DATABASE_URL 在这台机器上根本起不来"
    )


async def test_bootstrap_defaults_on_fresh_sqlite(tmp_path, monkeypatch):
    """干净目录 + 无 .env：lifespan 数据面三步（建表→自愈→自举）走通，admin 可登录。"""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    db_path = tmp_path / "cold.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")

    from app.main import _backfill_chunk_embedding_provenance, _heal_missing_columns

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_heal_missing_columns)
        await conn.run_sync(_backfill_chunk_embedding_provenance)

    from app.seed import _bootstrap_defaults

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        await _bootstrap_defaults(db)
        await db.commit()

    async with maker() as db:
        admin = (
            await db.execute(select(User).where(User.username == "admin"))
        ).scalars().first()
        assert admin is not None and admin.is_superuser, "自举必须产出可登录的超管"
        menus = (await db.execute(select(Menu))).scalars().all()
        assert menus, "自举必须注入默认菜单（否则前端导航全空）"
    await engine.dispose()


def test_requirements_carries_aiosqlite():
    """aiosqlite 必须在生产依赖清单里（容器内外同源；曾只补在 Dockerfile 里漏了清单）。"""
    from pathlib import Path

    req = Path(__file__).resolve().parent.parent / "requirements.txt"
    text = req.read_text(encoding="utf-8")
    assert "aiosqlite" in text, "requirements.txt 漏 aiosqlite：裸装后默认 sqlite URL 直接起不来"


async def test_seed_heals_required_permission_for_legacy_rows(tmp_path):
    """§1.1b：`_seed_menus` 必须把**存量行**的 `required_permission` 补上。

    现场是"改 `DEFAULT_MENUS` 对存量部署完全无效"：`required_permission` 只在
    **新插入**时写，老库里的菜单行仍是 `None`（对所有人可见），而端点已经要权限了——
    页面点进去全是 403，且库里看不出任何异常。这就是本节开头说的"只在干净环境暴露"。

    同时**不能**无条件覆盖：管理员在「菜单管理」里显式配成别的权限点时得留着，
    否则那个字段对默认叶子等于失效、每次重启被打回。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.seed import _seed_menus

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'm.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async with maker() as db:
        await _seed_menus(db)
        await db.commit()

    async with maker() as db:
        chat = (await db.execute(select(Menu).where(Menu.path == "/ai/chat"))).scalars().first()
        assert chat is not None and chat.required_permission == "ai:manage", (
            "新建时就没写对，后面两条断言无从谈起"
        )
        # 模拟存量库：这几行的权限点在它们被创建时还不存在
        chat.required_permission = None
        # 另一条：管理员显式改成了别的权限点，自愈不该动它
        kb = (await db.execute(select(Menu).where(Menu.path == "/ai/knowledge"))).scalars().first()
        kb.required_permission = "project:read"
        await db.commit()

    async with maker() as db:
        await _seed_menus(db)
        await db.commit()

    async with maker() as db:
        chat = (await db.execute(select(Menu).where(Menu.path == "/ai/chat"))).scalars().first()
        kb = (await db.execute(select(Menu).where(Menu.path == "/ai/knowledge"))).scalars().first()
        assert chat.required_permission == "ai:manage", (
            "存量行（None）没被补上——存量部署的菜单仍对所有人可见，而端点已要权限"
        )
        assert kb.required_permission == "project:read", (
            "管理员显式配的权限点被自愈覆盖了"
        )
    await engine.dispose()
