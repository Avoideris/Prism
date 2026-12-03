"""安全与认证：密码哈希、JWT 签发与校验。"""
import hashlib
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.config import settings

MAX_BCRYPT_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    """使用 bcrypt 哈希密码。

    直接使用 bcrypt 库（而非 passlib），避免 passlib 1.7.x 与 bcrypt 5.x
    的版本检测兼容性问题。bcrypt 限制密码最长 72 字节，超出必须拒绝。
    """
    pwd_bytes = password.encode("utf-8")
    if len(pwd_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
        raise ValueError("password must be at most 72 UTF-8 bytes")
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(pwd_bytes, salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验密码。"""
    try:
        pwd_bytes = plain.encode("utf-8")
        if len(pwd_bytes) > MAX_BCRYPT_PASSWORD_BYTES:
            return False
        return bcrypt.checkpw(pwd_bytes, hashed.encode("utf-8"))
    except (UnicodeEncodeError, ValueError, TypeError):
        return False


def create_access_token(subject: str | int, extra: dict | None = None) -> str:
    """签发 JWT。subject 通常为 user_id。"""
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload: dict = {"sub": str(subject), "exp": expire}
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> dict | None:
    """解析 JWT，失败返回 None。"""
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except jwt.InvalidTokenError:
        return None


def password_fingerprint(hashed_password: str | None) -> str:
    """令牌里的「口令版本」：当前口令散列的短摘要。

    改密码 → 散列变 → 摘要变 → 改密码之前签发的令牌全部对不上，等效于立即吊销。
    不落库、不加列；校验时用户对象本来就查出来了，没有额外查询。
    """
    if not hashed_password:
        return ""
    return hashlib.sha256(hashed_password.encode("utf-8")).hexdigest()[:16]
