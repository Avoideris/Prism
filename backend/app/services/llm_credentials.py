"""LLM credential storage and boundary helpers.

Database rows created by older releases may contain plaintext keys. Reads are
therefore backward compatible, while every new write is Fernet encrypted using
the application's existing crypto primitive.
"""
from __future__ import annotations

from app.core.crypto import decrypt, encrypt


def read_api_key(value: str | None) -> str:
    """Return the usable key for an outbound provider request."""
    return decrypt((value or "").strip()).strip()


def has_api_key(value: str | None) -> bool:
    """Check whether a stored value resolves to a non-empty key."""
    return bool(read_api_key(value))


def store_api_key(value: str | None) -> str:
    """Encrypt a user-supplied key before persisting it."""
    return encrypt((value or "").strip())

