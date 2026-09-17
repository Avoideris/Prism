"""LLM 凭证的存储与边界。

数据库里由**旧版本**写入的行可能还是明文 Key。因此读取一律向后兼容（`decrypt`
解不开就原样返回），而**每一次写入**都经本系统的 Fernet 加密。

边界三件事，别绕开：

- :func:`read_api_key` —— 出网前取用（唯一解密点）。
- :func:`store_api_key` —— 落库前加密（新建 / 更新 / cc-switch 导入都必须走它）。
- :func:`migrate_plaintext_keys` —— **存量明文迁移**（§1.4）。旧行能被读取，所以
  看起来"没问题"，直到有人 dump 一次库。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt, decrypt_or_none, encrypt, looks_encrypted
from app.models.ai import LLMConfig


def read_api_key(value: str | None) -> str:
    """Return the usable key for an outbound provider request."""
    return decrypt((value or "").strip()).strip()


def has_api_key(value: str | None) -> bool:
    """Check whether a stored value resolves to a non-empty key."""
    return bool(read_api_key(value))


def store_api_key(value: str | None) -> str:
    """Encrypt a user-supplied key before persisting it."""
    return encrypt((value or "").strip())


def is_encrypted(value: str | None) -> bool:
    """该列值是否**结构上**已是密文（见 `core.crypto.looks_encrypted`）。"""
    return looks_encrypted(value)


async def migrate_plaintext_keys(db: AsyncSession) -> dict[str, int]:
    """把 `llm_configs.api_key` 里仍是明文的行**就地加密**（§1.4 存量迁移）。

    返回 ``{"encrypted": n, "already": n, "unreadable": n}``。

    **幂等**：结构上已是密文的一律跳过。这一点不能省——本函数同时被 Alembic 数据迁移与
    `main.lifespan` 的启动回填调用，而开发库由 `create_all` + `_heal_missing_columns`
    长出来、`alembic_version` 里一行都没有，**永远不跑 alembic**；两边都会在每次启动时
    碰一遍这张表。

    **`unreadable` 必须与明文分开处理**：它表示"看着是密文，但当前 `SECRET_KEY` 解不开"
    （密钥轮换过）。这类行**绝不能**再加密一次——那会把一段密文再包一层，从此连原密钥
    也解不回来，而且新值结构合法、后续再也看不出异常。正确处置是让用户重新填一次 Key，
    所以这里只报数、交给启动日志提示。

    刻意只提交一次（有改动时）：每次启动都发一个空事务在 SQLite 上要抢写锁，而绝大多数
    启动一行都不需要改。
    """
    rows = (await db.execute(select(LLMConfig))).scalars().all()
    encrypted = already = unreadable = 0

    for cfg in rows:
        raw = (cfg.api_key or "").strip()
        if not raw:
            # 空值（如走代理的配置，requires_key=False）没什么可加密的
            continue
        if looks_encrypted(raw):
            if decrypt_or_none(raw) is None:
                unreadable += 1
            else:
                already += 1
            continue
        cfg.api_key = encrypt(raw)
        encrypted += 1

    if encrypted:
        await db.commit()
    return {"encrypted": encrypted, "already": already, "unreadable": unreadable}
