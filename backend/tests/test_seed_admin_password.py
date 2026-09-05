"""默认 admin 的初始密码：不许再有固定弱口令兜底。

背景：`_seed_admin` 曾经写成 `os.getenv("ADMIN_INIT_PASSWORD", "").strip() or "admin123"`。
`backend/.env.example` 里那行注释一直宣称「留空则首次 seed 随机生成并在控制台打印一次」，
代码却从来没那么做过——文档与实现分叉，而分叉的那一侧正好是「全网都知道的超管口令」。
配上登录端点当时零限流，这就是一条从公网直达超管的路。

本文件钉住四件事：

1. 留空时生成的密码**不是** admin123，且 admin123 登不进去（防回归的正面反面各一条）。
2. 生成的密码必须能被取回：写进 `.secrets/admin_init_password` 且**同时**打到 stdout。
   只留一个出口都不够——文件写失败时容器里的人拿不到，日志轮转后文件也可能已被删。
3. 显式配了 `ADMIN_INIT_PASSWORD` 就一字不改地用它，且不落盘（用户自己知道密码）。
4. `_seed_admin` 的幂等性没被这次改动破坏：第二次调用不新建、不改哈希。

DB 用 tmp_path 下的真实 sqlite 文件而非 `:memory:` ——与本仓其余测试一致。
"""
from __future__ import annotations

import sys

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，create_all 才建得出 users 表
from app.core.security import verify_password
from app.database import Base
from app.models.system import User
from app.seed import _admin_password_path, _seed_admin

OLD_DEFAULT = "admin123"


@pytest_asyncio.fixture
async def session(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'seed.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def secrets_dir(tmp_path, monkeypatch):
    """把密码文件引到 tmp_path：_admin_password_path 读 SECRET_KEY_FILE 的父目录。"""
    key_file = tmp_path / "secrets" / "secret_key"
    monkeypatch.setenv("SECRET_KEY_FILE", str(key_file))
    return key_file.parent


async def _fetch_admin(session) -> User:
    return await session.scalar(select(User).where(User.username == "admin"))


@pytest.mark.asyncio
async def test_generated_password_is_never_the_old_default(
    session, secrets_dir, monkeypatch, capsys
):
    """留空 ADMIN_INIT_PASSWORD：随机生成，admin123 必须登不进。"""
    monkeypatch.delenv("ADMIN_INIT_PASSWORD", raising=False)
    await _seed_admin(session)

    admin = await _fetch_admin(session)
    assert admin is not None, "留空密码不该导致 admin 建不出来——零配置部署必须仍能登录"
    assert admin.is_superuser and admin.is_active

    # 反面：旧的固定口令彻底失效
    assert not verify_password(OLD_DEFAULT, admin.hashed_password)

    # 正面：落盘的那个密码真的能登
    pwd_file = _admin_password_path()
    assert pwd_file == secrets_dir / "admin_init_password"
    assert pwd_file.exists(), "生成的密码必须落盘，否则全新部署没人拿得到"
    written = pwd_file.read_text(encoding="utf-8").strip()
    assert written and written != OLD_DEFAULT
    assert verify_password(written, admin.hashed_password)

    # 第二个出口：日志里也要有，容器里的人只看得到 stdout
    assert written in capsys.readouterr().out


@pytest.mark.asyncio
async def test_generated_passwords_differ_between_deployments(
    session, secrets_dir, monkeypatch, tmp_path
):
    """两次全新自举不该拿到同一个密码（否则等于换了个写法的固定默认值）。"""
    monkeypatch.delenv("ADMIN_INIT_PASSWORD", raising=False)
    await _seed_admin(session)
    first = _admin_password_path().read_text(encoding="utf-8").strip()

    # 另起一个库 + 另一个 .secrets 目录，模拟第二台机器
    url = f"sqlite+aiosqlite:///{(tmp_path / 'seed2.db').as_posix()}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setenv("SECRET_KEY_FILE", str(tmp_path / "secrets2" / "secret_key"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s2:
        await _seed_admin(s2)
    second = _admin_password_path().read_text(encoding="utf-8").strip()
    await engine.dispose()

    assert first != second


@pytest.mark.asyncio
async def test_configured_password_is_used_verbatim(session, secrets_dir, monkeypatch):
    """显式配置优先且一字不改；用户自己知道密码，不必落盘。"""
    monkeypatch.setenv("ADMIN_INIT_PASSWORD", "  Str0ng-Ops-Choice!  ")
    await _seed_admin(session)

    admin = await _fetch_admin(session)
    # 两侧空白按既有行为 strip 掉，中间的内容原样保留
    assert verify_password("Str0ng-Ops-Choice!", admin.hashed_password)
    assert not verify_password(OLD_DEFAULT, admin.hashed_password)
    assert not (secrets_dir / "admin_init_password").exists()


@pytest.mark.asyncio
async def test_seed_admin_stays_idempotent(session, secrets_dir, monkeypatch):
    """第二次调用不新建、不改哈希——启动期每次都会跑到这里。"""
    monkeypatch.setenv("ADMIN_INIT_PASSWORD", "first-run-secret")
    await _seed_admin(session)
    before = (await _fetch_admin(session)).hashed_password

    monkeypatch.setenv("ADMIN_INIT_PASSWORD", "second-run-secret")
    await _seed_admin(session)

    assert await session.scalar(select(func.count()).select_from(User)) == 1
    after = (await _fetch_admin(session)).hashed_password
    assert after == before, "已存在的 admin 不许被启动期自举改密"
    assert verify_password("first-run-secret", after)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 上 POSIX 权限位无意义")
@pytest.mark.asyncio
async def test_password_file_is_owner_only(session, secrets_dir, monkeypatch):
    """密码文件等价于一把超管钥匙，同机其他用户不该读得到。"""
    monkeypatch.delenv("ADMIN_INIT_PASSWORD", raising=False)
    await _seed_admin(session)
    mode = (secrets_dir / "admin_init_password").stat().st_mode & 0o777
    assert mode == 0o600, f"期望 600，实际 {oct(mode)}"
