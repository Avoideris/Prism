"""Completed execution streams must not wait on an empty in-memory bus."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.api.v1.execution import stream_record
from app.services import exec_stream


class _DB:
    def __init__(self, record):
        self.record = record

    async def get(self, _model, _record_id):
        return self.record


@pytest.mark.asyncio
async def test_completed_record_immediately_emits_done_after_process_restart():
    record_id = 987654
    exec_stream._buses.pop(record_id, None)
    record = SimpleNamespace(
        status="passed",
        total=2,
        passed=2,
        failed=0,
        skipped=0,
        duration_ms=123,
    )

    response = await stream_record(record_id, SimpleNamespace(), _DB(record))
    iterator = response.body_iterator.__aiter__()
    frame = await iterator.__anext__()
    payload = json.loads(frame.removeprefix("data: ").strip())

    assert payload["event"] == "done"
    assert payload["record_id"] == record_id
    assert payload["status"] == "passed"
    with pytest.raises(StopAsyncIteration):
        await iterator.__anext__()
    exec_stream._buses.pop(record_id, None)
