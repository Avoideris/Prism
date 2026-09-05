"""Upload limits shared by knowledge-base and Skills endpoints."""
from __future__ import annotations

import io

import pytest
from starlette.datastructures import UploadFile

from app.core.uploads import UploadTooLargeError, read_upload_limited


@pytest.mark.asyncio
async def test_read_upload_limited_accepts_file_at_limit():
    upload = UploadFile(filename="ok.bin", file=io.BytesIO(b"abcd"))
    assert await read_upload_limited(upload, 4, chunk_size=2) == b"abcd"


@pytest.mark.asyncio
async def test_read_upload_limited_rejects_before_reading_unbounded_input():
    upload = UploadFile(filename="large.bin", file=io.BytesIO(b"abcdef"))
    with pytest.raises(UploadTooLargeError):
        await read_upload_limited(upload, 4, chunk_size=2)
