"""执行进度 SSE 总线（进程内、单机 MVP）。

为「执行记录实时日志推送」提供 per-record 的异步队列与事件追溯：

- 第一个连上 `/execution/records/{id}/stream` 的 SSE 客户端会订阅该 record 的队列。
- 执行侧每完成一条用例就 publish 一条 `{"event":"step","data":{...}}` 进度。
- 执行结束时 publish `{"event":"done", ...}`，SSE 随后关闭。
- 缓存近期已发布事件（capacity 条），让"执行已开始一小段后客户端才连上"也能补看开头。

生产规模化时把本模块换成 Redis pub/sub 即可，订阅/发布 API 保持不变。
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any

# record_id → 总线句柄
_buses: dict[int, "_ExecBus"] = {}


class _ExecBus:
    """单个执行记录的总线：一个广播队列 + 近期事件缓存。"""

    def __init__(self, capacity: int = 200) -> None:
        self._capacity = capacity
        self._recent: deque[str] = deque(maxlen=capacity)
        self._subs: list[asyncio.Queue[str]] = []
        self._done = False
        self._final: str | None = None

    def publish(self, event: dict[str, Any]) -> None:
        """发布一条事件：缓存并广播给所有订阅者。"""
        frame = _frame(event)
        self._recent.append(frame)
        for q in list(self._subs):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                # 订阅太慢：丢弃，避免阻塞执行侧
                pass

    def complete(self, final_event: dict[str, Any]) -> None:
        """标记执行完成，发最终事件；后续订阅者会立刻收到 done + final。"""
        self._final = _frame(final_event)
        self._recent.append(self._final)
        for q in list(self._subs):
            try:
                q.put_nowait(self._final)
            except asyncio.QueueFull:
                pass
        self._done = True

    async def subscribe(self, queue: asyncio.Queue[str]) -> None:
        """订阅：先把历史事件灌入，再加入活跃订阅列表。"""
        for frame in list(self._recent):
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                break
        self._subs.append(queue)

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        if queue in self._subs:
            self._subs.remove(queue)

    @property
    def done(self) -> bool:
        return self._done


def get_bus(record_id: int) -> _ExecBus:
    """取/建某执行记录的总线。执行侧创建后才会有事件流。"""
    if record_id not in _buses:
        _buses[record_id] = _ExecBus()
    return _buses[record_id]


def cleanup_bus(record_id: int) -> None:
    """执行完成且无订阅者后清理，防内存泄漏。"""
    bus = _buses.get(record_id)
    if bus is not None and bus.done and not bus._subs:
        _buses.pop(record_id, None)


def _frame(event: dict[str, Any]) -> str:
    """把事件 dict 包成 SSE data 帧（不带尾随空行，由发送方补）。"""
    event = {"ts": time.time(), **event}
    return f"data: {json.dumps(event, ensure_ascii=False)}"
