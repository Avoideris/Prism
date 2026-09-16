"""敏感字段对称加密（基于 Fernet）。

用于 DBConnection.password、LLMConfig.api_key 等敏感配置落库加密。密钥由
settings.SECRET_KEY 经 PBKDF2-HMAC-SHA256 派生（与 JWT 签名密钥同源但用途隔离，
加固定 salt 派生）。

对应审计偏离「DB 密码明文存储」：原 password 直接落库为明文。

对外四件套的分工（别混用）：

- :func:`encrypt` —— 写入前加密。
- :func:`decrypt` —— 读取用，**兼容旧明文**（解不开就原样返回），所以它永远不抛错。
- :func:`decrypt_or_none` —— 需要区分"解开了"和"没解开"时用（存量迁移就是这种场景）。
- :func:`looks_encrypted` —— 纯**结构**判定，不依赖当前密钥，用来把"明文"与
  "密钥轮换导致解不开的密文"分开（见该函数 docstring 的论证）。
"""
from __future__ import annotations

import base64
import hashlib
import re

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


def decrypt_or_none(token: str | None) -> str | None:
    """解密成功返回明文，失败返回 ``None``。

    **为什么需要它**：`decrypt` 的兼容语义（解不开就原样返回）把"解开了"和"没解开"
    抹成了同一个结果，而存量迁移恰恰要靠这个区分来判断一行到底是明文还是密文。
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


# Fernet token 的最小字节数：1(version) + 8(timestamp) + 16(IV) + 16(密文) + 32(HMAC)
# 明文再短也会被 PKCS7 补齐到一个 AES 块（16 字节），所以 73 是**下界且可达**
# （实测 1~15 字节的明文都产出 73 字节）。
_FERNET_MIN_BYTES = 73
# 73 字节的 urlsafe base64 正好 100 字符（Fernet **保留** '=' 填充，不剥）。
# 长度粗筛与字节判据互为冗余：前者省一次解码，后者才是真判据。
_FERNET_MIN_CHARS = 100
# 只允许 urlsafe base64 字母表 + 尾部填充。
# **必须显式挡掉其它字符**：`base64.urlsafe_b64decode` 默认会静默丢弃字母表外的字符，
# 于是一段长明文（如 `sk-...`）也可能"解码成功"并凑够字节数——那是假阳性，
# 后果是把明文当密文跳过、迁移漏做。用正则先卡住，再解码就没有这种空间了。
_FERNET_ALPHABET = re.compile(r"^[A-Za-z0-9_\-]+={0,2}$")


def looks_encrypted(token: str | None) -> bool:
    """**结构**判定：这个值看起来是不是 Fernet 密文（不依赖能否用当前密钥解开）。

    为什么不能拿 `decrypt` 成不成功当判据：``SECRET_KEY`` 换过之后旧密文解不开，
    `decrypt` 会原样返回；若把"解不开"当成"是明文"去重新加密，就会把一段密文**再包
    一层**（双重加密）——从此连原密钥也解不回来，而且新值结构合法，后续再也看不出异常。

    结构判定能把三种状态分开：
      1. 密文且本密钥可解 → 已迁移，跳过；
      2. 密文但本密钥不可解 → **密钥轮换**问题，不能动（正确处置是让用户重填一次 Key）；
      3. 明文 → 该迁移的就是它。

    判据（与 Fernet 格式一一对应）：只含 urlsafe base64 字符 → 可解码 → 字节数 ≥ 73
    → 首字节为 0x80（Fernet 的版本字节）。HMAC 不参与判定（那需要密钥，正是要避开的
    循环依赖），所以判据是"像密文"而非"是密文"——对本用途（决定要不要再加密一次）
    这正是需要的粒度。
    """
    raw = (token or "").strip()
    if len(raw) < _FERNET_MIN_CHARS or not _FERNET_ALPHABET.match(raw):
        return False
    try:
        blob = base64.urlsafe_b64decode(raw)
    except (ValueError, TypeError):  # binascii.Error 是 ValueError 的子类
        return False
    return len(blob) >= _FERNET_MIN_BYTES and blob[0] == 0x80
