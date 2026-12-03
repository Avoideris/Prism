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


@pytest.mark.asyncio
async def test_slow_subscriber_receives_done_when_queue_is_full():
    import asyncio

    bus = exec_stream._ExecBus()
    queue = asyncio.Queue(maxsize=2)
    await bus.subscribe(queue)
    bus.publish({"event": "progress", "seq": 1})
    bus.publish({"event": "progress", "seq": 2})
    bus.complete({"event": "done", "status": "passed"})

    frames = [json.loads(queue.get_nowait().removeprefix("data: ")) for _ in range(2)]
    assert [frame["event"] for frame in frames] == ["progress", "done"]
    assert frames[0]["seq"] == 2
    assert bus.done
    bus.unsubscribe(queue)
    assert bus.sub_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("capacity", [0, 1, 200])
@pytest.mark.parametrize("queue_size", [1, 2, 1024])
async def test_completed_history_always_replays_done_once(capacity, queue_size):
    import asyncio

    bus = exec_stream._ExecBus(capacity=capacity)
    for seq in range(4):
        bus.publish({"event": "progress", "seq": seq})
    bus.complete({"event": "done", "status": "passed"})
    queue = asyncio.Queue(maxsize=queue_size)
    await bus.subscribe(queue)

    frames = []
    while not queue.empty():
        frames.append(json.loads(queue.get_nowait().removeprefix("data: ")))
    assert frames[-1]["event"] == "done"
    assert sum(frame["event"] == "done" for frame in frames) == 1
    bus.unsubscribe(queue)
    assert bus.sub_count == 0


@pytest.mark.asyncio
async def test_full_stream_finishes_and_releases_subscription():
    import asyncio
    from app.api.v1.execution import _stream_record_events

    record_id = 987655
    bus = exec_stream.get_bus(record_id)
    iterator = _stream_record_events(record_id, bus)
    first = asyncio.create_task(iterator.__anext__())
    # Allow the generator to subscribe before publishing.
    await asyncio.sleep(0)
    assert bus.sub_count == 1
    bus.publish({"event": "progress", "seq": 0})
    await asyncio.wait_for(first, timeout=1)
    for seq in range(1024):
        bus.publish({"event": "progress", "seq": seq + 1})
    bus.complete({"event": "done", "status": "passed"})

    async def consume():
        return [json.loads(frame.removeprefix("data: ")) async for frame in iterator]

    frames = await asyncio.wait_for(consume(), timeout=1)
    assert len(frames) == 1024
    assert frames[-1]["event"] == "done"
    assert bus.sub_count == 0
    assert record_id not in exec_stream._buses


@pytest.mark.asyncio
async def test_disconnect_releases_subscription():
    import asyncio
    from app.api.v1.execution import _stream_record_events

    record_id = 987656
    bus = exec_stream.get_bus(record_id)
    bus.publish({"event": "progress"})
    iterator = _stream_record_events(record_id, bus)
    await iterator.__anext__()
    assert bus.sub_count == 1
    await iterator.aclose()
    assert bus.sub_count == 0
    exec_stream._buses.pop(record_id, None)
