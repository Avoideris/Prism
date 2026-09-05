"""Shared upload helpers with bounded memory usage."""
from __future__ import annotations

from fastapi import UploadFile


class UploadTooLargeError(ValueError):
    """Raised when an upload exceeds the configured byte limit."""


async def read_upload_limited(
    file: UploadFile, max_bytes: int, *, chunk_size: int = 1024 * 1024
) -> bytes:
    """Read an upload without ever consuming more than ``max_bytes``."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLargeError(f"upload exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)
