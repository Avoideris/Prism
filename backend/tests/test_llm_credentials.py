"""LLM 凭证边界：落库加密、出网解密、旧明文兼容、**存量明文迁移**（§1.4）。

这一组钉三件事：

1. **新写入必须加密**，且能原样读回；
2. **旧明文必须继续可用**（读侧兼容是"迁移没跑完也不宕"的保险）；
3. **存量明文必须能被迁走，且迁移本身绝不出错**——尤其是"结构判定"这条：
   把密钥轮换后解不开的密文当成明文再加密一次，会得到一段双重密文，从此连原密钥
   也解不回来（`crypto.looks_encrypted` 的 docstring 有完整论证）。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.core import crypto
from app.database import Base
from app.models.ai import LLMConfig
from app.services.llm_credentials import (
    has_api_key,
    is_encrypted,
    migrate_plaintext_keys,
    read_api_key,
    store_api_key,
)

# ==================== 既有行为（回归锁）====================


def test_new_credentials_are_encrypted_and_round_trip():
    stored = store_api_key("sk-live-secret")
    assert stored != "sk-live-secret"
    assert stored.startswith("gAAAA")
    assert read_api_key(stored) == "sk-live-secret"
    assert has_api_key(stored)


def test_legacy_plaintext_credentials_remain_usable():
    assert read_api_key("sk-legacy-secret") == "sk-legacy-secret"
    assert has_api_key("sk-legacy-secret")
    assert not has_api_key("")
    assert read_api_key(None) == ""


def test_whitespace_is_not_a_usable_credential():
    assert store_api_key("   ") == ""
    assert not has_api_key("   ")


# ==================== 结构判定（迁移的判据）====================


def _ciphertext_from_another_key() -> str:
    """用另一把密钥造一段**结构合法但本系统解不开**的密文（模拟 SECRET_KEY 轮换过）。"""
    return Fernet(Fernet.generate_key()).encrypt(b"y" * 10).decode()


def test_plaintext_is_never_mistaken_for_ciphertext():
    """明文一律不许被判成密文——判错就把明文留在库里了（迁移漏做，且没有告警）。"""
    for plain in (
        "sk-live-secret",
        "sk-" + "A" * 120,
        "x" * 300,
        "a" * 101,
        # 含非 base64 字母表的字符：`urlsafe_b64decode` 会**静默丢弃**它们并凑够长度，
        # 只看"解码成不成功"就会在这里假阳性（这正是要显式挡掉的形态）
        "sk-" + "A" * 90 + "." + "B" * 20,
        # 长得像 Fernet 开头，但结构不合法
        "gAAAAA" + "b" * 200,
    ):
        assert not crypto.looks_encrypted(plain), f"{plain[:16]}… 被判成了密文"


def test_real_ciphertext_of_any_length_is_detected():
    """密文一律不许被判成明文——判错会把密文再包一层（双重加密，不可逆）。"""
    for n in range(1, 80):
        token = crypto.encrypt("k" * n)
        assert crypto.looks_encrypted(token), f"{n} 字节明文产出的密文未被识别"


def test_empty_values_are_not_ciphertext():
    assert not crypto.looks_encrypted("")
    assert not crypto.looks_encrypted(None)
    assert not is_encrypted("   ")


def test_ciphertext_from_a_rotated_key_still_looks_encrypted():
    """**关键区分**：密钥轮换后的密文结构上仍是密文，绝不能按明文处理。"""
    rotated = _ciphertext_from_another_key()
    assert crypto.looks_encrypted(rotated)
    # 但当前密钥解不开 —— 两个信号必须分开，迁移才有依据
    assert crypto.decrypt_or_none(rotated) is None


def test_decrypt_keeps_its_compat_semantics():
    """`decrypt` 的对外契约不能变：解不开就原样返回，永不抛错。"""
    assert crypto.decrypt("") == ""
    assert crypto.decrypt("sk-legacy") == "sk-legacy"
    encrypted = crypto.encrypt("sk-live")
    assert crypto.decrypt(encrypted) == "sk-live"


def test_decrypt_or_none_separates_success_from_failure():
    assert crypto.decrypt_or_none(crypto.encrypt("sk-live")) == "sk-live"
    assert crypto.decrypt_or_none("sk-legacy") is None
    assert crypto.decrypt_or_none("") is None
    assert crypto.decrypt_or_none(None) is None


# ==================== 存量迁移 ====================


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。

    同时替换 `app.database.async_session_maker`：`main._encrypt_legacy_llm_keys` 是
    自己开会话的（lifespan 里没有请求会话可用），不替换就会写到开发库 `atp_dev.db`。
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'creds.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    async with maker() as session:
        yield session
    await engine.dispose()


async def _add_config(db, api_key: str, name: str = "配置") -> int:
    cfg = LLMConfig(name=name, provider="openai", model="gpt-4o", api_key=api_key)
    db.add(cfg)
    await db.commit()
    return cfg.id


async def _stored(db, config_id: int) -> str:
    await db.rollback()
    db.expire_all()
    return (await db.execute(select(LLMConfig.api_key).where(LLMConfig.id == config_id))).scalar_one()


async def test_migration_encrypts_plaintext_rows_and_keeps_them_readable(db):
    """迁移的核心承诺：明文变密文，而且**读出来的还是原来那把 Key**。"""
    legacy = await _add_config(db, "sk-legacy-plain", name="历史配置")
    # 先把密文**存成变量**：Fernet 带随机 IV，`store_api_key` 每次调用产出的密文都不同，
    # 拿两次调用结果做相等比较会必然失败（这不是断言该有的样子）。
    fresh_cipher = store_api_key("sk-already")
    fresh = await _add_config(db, fresh_cipher, name="新配置")

    counts = await migrate_plaintext_keys(db)

    assert counts == {"encrypted": 1, "already": 1, "unreadable": 0}
    after = await _stored(db, legacy)
    assert crypto.looks_encrypted(after), "明文行没有被加密"
    assert read_api_key(after) == "sk-legacy-plain", "加密后读不回来了，等于把用户的 Key 弄丢"

    # 已加密的行必须**字节不变**：重新加密会让同一把 Key 在库里有两个不同密文，
    # 也会把"迁移跑过没有"这个事实搅浑
    assert await _stored(db, fresh) == fresh_cipher


async def test_migration_is_idempotent(db):
    """幂等是硬要求：迁移与启动回填都会反复碰这张表。"""
    await _add_config(db, "sk-legacy-plain")

    first = await migrate_plaintext_keys(db)
    second = await migrate_plaintext_keys(db)

    assert first["encrypted"] == 1
    assert second == {"encrypted": 0, "already": 1, "unreadable": 0}


async def test_migration_leaves_empty_keys_alone(db):
    """走代理的配置 `requires_key=False`，api_key 本就是空串，没什么可加密的。"""
    empty = await _add_config(db, "", name="代理配置")

    counts = await migrate_plaintext_keys(db)

    assert counts == {"encrypted": 0, "already": 0, "unreadable": 0}
    assert await _stored(db, empty) == ""


async def test_migration_never_re_encrypts_an_undecryptable_ciphertext(db):
    """**最关键的一条**：密钥轮换后解不开的密文只报数、不动它。

    若把它当明文再加密一次，就会得到"密文外面再套一层密文"——从此连原密钥也解不回来，
    而且新值结构合法，后续再也看不出异常。
    """
    rotated_cipher = _ciphertext_from_another_key()
    rotated = await _add_config(db, rotated_cipher, name="轮换前加密的")

    counts = await migrate_plaintext_keys(db)

    assert counts == {"encrypted": 0, "already": 0, "unreadable": 1}
    # 值本身一个字符都不能变（重新加密过一次，这里就对不上了）
    assert await _stored(db, rotated) == rotated_cipher
    assert crypto.decrypt_or_none(await _stored(db, rotated)) is None, "被重新加密了"


async def test_migration_mixes_all_three_shapes_in_one_pass(db):
    """三种形态混在一张表里也必须各归各位（真实升级现场就是这个样子）。"""
    plain = await _add_config(db, "sk-plain", name="明文")
    encrypted = await _add_config(db, store_api_key("sk-enc"), name="密文")
    rotated = await _add_config(db, _ciphertext_from_another_key(), name="异钥密文")
    empty = await _add_config(db, "", name="空")

    counts = await migrate_plaintext_keys(db)

    assert counts == {"encrypted": 1, "already": 1, "unreadable": 1}
    assert read_api_key(await _stored(db, plain)) == "sk-plain"
    assert read_api_key(await _stored(db, encrypted)) == "sk-enc"
    assert crypto.decrypt_or_none(await _stored(db, rotated)) is None
    assert await _stored(db, empty) == ""


async def test_startup_backfill_wires_the_migration_in(db):
    """lifespan 的回填真的接到了迁移上（防"写了函数但没人调"）。

    开发库由 create_all 长出来、**永远不跑 alembic**，所以这条启动路径才是开发环境
    唯一的收口点——它没接线的话，本机那些明文行永远不会被加密。
    """
    from app.main import _encrypt_legacy_llm_keys

    legacy = await _add_config(db, "sk-legacy-plain")

    await _encrypt_legacy_llm_keys()

    after = await _stored(db, legacy)
    assert crypto.looks_encrypted(after)
    assert read_api_key(after) == "sk-legacy-plain"


async def test_startup_backfill_never_breaks_boot(db, monkeypatch):
    """回填失败不许阻断启动（与 `_sweep_*` / `_backfill_*` 同一纪律）。"""
    from app import main

    async def boom(*_a, **_kw):
        raise RuntimeError("库还没建好")

    monkeypatch.setattr(
        "app.services.llm_credentials.migrate_plaintext_keys", boom
    )
    # 不应抛错
    await main._encrypt_legacy_llm_keys()


def test_pytest_asyncio_is_in_auto_mode():
    """这组里的 async 用例没有 `@pytest.mark.asyncio`——靠 `asyncio_mode = auto`。

    显式读 `pytest.ini` 断一下，免得哪天有人把它改成 strict 之后这批用例**静默地不被
    执行**（pytest 对无标记的 async 函数只发一个 warning，很容易漏看）。
    """
    import configparser
    from pathlib import Path

    ini = Path(__file__).resolve().parents[1] / "pytest.ini"
    parser = configparser.ConfigParser()
    parser.read(ini, encoding="utf-8")

    assert parser.get("pytest", "asyncio_mode", fallback="strict") == "auto"
