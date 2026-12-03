"""敏感字段对称加密（基于 Fernet）。

用于 DBConnection.password、LLMConfig.api_key 等落库加密。密钥由 SECRET_KEY 经
PBKDF2-HMAC-SHA256 + 固定 salt 派生（与 JWT 同源但用途隔离）。

四件套分工：encrypt 写入前加密；decrypt 读取用、兼容旧明文（解不开原样返回，永不抛错）；
decrypt_or_none 需区分"解开了/没解开"时用（存量迁移）；looks_encrypted 纯结构判定、不依赖当前密钥。
"""
from __future__ import annotations

import base64
import hashlib
import re

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

# 固定 salt 让派生密钥稳定（同一 SECRET_KEY 派生同一 Fernet 密钥）；仅为与 JWT 用途隔离。
_SALT = b"atp-db-secret-field-v1"


def _derive_key() -> bytes:
    """从 SECRET_KEY 派生 32 字节 Fernet 密钥（urlsafe base64）。"""
    raw = hashlib.pbkdf2_hmac(
        "sha256", settings.SECRET_KEY.encode("utf-8"), _SALT, iterations=100_000, dklen=32
    )
    return base64.urlsafe_b64encode(raw)


def _fernet() -> Fernet:
    return Fernet(_derive_key())


def encrypt(plaintext: str) -> str:
    """加密并返回可落库的字符串。空串透传。"""
    if not plaintext:
        return plaintext
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_or_none(token: str | None) -> str | None:
    """解密成功返回明文，失败返回 None。

    decrypt 的兼容语义把"解开了/没解开"抹成同一结果，存量迁移要靠本函数区分明文/密文。
    """
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def decrypt(token: str) -> str:
    """解密；若非本系统加密（旧明文数据）则原样返回，向后兼容。"""
    if not token:
        return token
    plain = decrypt_or_none(token)
    return token if plain is None else plain


# Fernet token 最小字节数：1+8+16+16+32=73（明文补齐到一个 AES 块，73 是下界且可达）。
_FERNET_MIN_BYTES = 73
# 73 字节 urlsafe base64 正好 100 字符（Fernet 保留 '=' 填充）。长度粗筛省一次解码，字节判据才是真判据。
_FERNET_MIN_CHARS = 100
# 只允许 urlsafe base64 字母表 + 尾部填充：urlsafe_b64decode 会静默丢弃字母表外字符，
# 一段长明文也可能"解码成功"凑够字节数（假阳性→迁移漏做）。用正则先卡住。
_FERNET_ALPHABET = re.compile(r"^[A-Za-z0-9_\-]+={0,2}$")


def looks_encrypted(token: str | None) -> bool:
    """结构判定：这个值看起来是不是 Fernet 密文（不依赖能否用当前密钥解开）。

    不能拿 decrypt 成不成功当判据：SECRET_KEY 换过后旧密文解不开，把"解不开"当明文重新加密
    会双重加密、连原密钥也解不回。结构判定把三态分开：可解密文（跳过）、不可解密文（密钥轮换，
    不动）、明文（该迁移）。判据：只含 urlsafe base64 → 可解码 → 字节数 ≥ 73 → 首字节 0x80。
    HMAC 不参与（需密钥，正是要避开的循环依赖），故判据是"像密文"而非"是密文"。
    """
    raw = (token or "").strip()
    if len(raw) < _FERNET_MIN_CHARS or not _FERNET_ALPHABET.match(raw):
        return False
    try:
        blob = base64.urlsafe_b64decode(raw)
    except (ValueError, TypeError):  # binascii.Error 是 ValueError 的子类
        return False
    return len(blob) >= _FERNET_MIN_BYTES and blob[0] == 0x80
