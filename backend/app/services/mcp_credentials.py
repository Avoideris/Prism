"""Encrypted MCP authentication headers."""
from __future__ import annotations

import json
import re

from app.core.crypto import decrypt, encrypt

_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


def normalize_headers(headers: dict[str, str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_name, raw_value in (headers or {}).items():
        name = str(raw_name).strip()
        value = str(raw_value).strip()
        if not name or not _HEADER_NAME.fullmatch(name):
            raise ValueError(f"非法认证 Header：{name or '<empty>'}")
        if "\r" in value or "\n" in value:
            raise ValueError(f"认证 Header {name} 包含非法换行")
        if value:
            result[name] = value
    return result


def store_headers(headers: dict[str, str] | None) -> str:
    payload = json.dumps(normalize_headers(headers), ensure_ascii=False, sort_keys=True)
    return encrypt(payload)


def read_headers(value: str | None) -> dict[str, str]:
    raw = decrypt((value or "").strip())
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return normalize_headers(parsed if isinstance(parsed, dict) else {})


def header_names(value: str | None) -> list[str]:
    return sorted(read_headers(value))
