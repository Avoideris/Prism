"""敏感字段对称加密（基于 Fernet）。

用于 DBConnection.password 等敏感配置落库加密。密钥由 settings.SECRET_KEY
经 PBKDF2-HMAC-SHA256 派生（与 JWT 签名密钥同源但用途隔离，加固定 salt 派生）。

对应审计偏离「DB 密码明文存储」：原 password 直接落库为明文。
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

# 固定 salt 让派生密钥稳定（同一 SECRET_KEY 永远派生出同一 Fernet 密钥）。
# 这是密钥派生盐，非安全随机盐；目的仅是“与 JWT 用途隔离”。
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


def decrypt(token: str) -> str:
    """解密；若非本系统加密（旧明文数据）则原样返回，向后兼容。"""
    if not token:
        return token
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        # 兼容旧明文：解密失败即按明文处理，不中断功能
        return token
