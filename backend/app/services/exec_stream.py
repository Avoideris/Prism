"""执行进度 SSE 总线（进程内复用 + Redis pub/sub 可选背板）。

为「执行记录实时日志推送」提供 per-record 的异步队列与事件追溯：

- 第一个连上 `/execution/records/{id}/stream` 的 SSE 客户端会订阅该 record 的队列。
- 执行侧每完成一条用例就 publish 一条 `{"event":"step","data":{...}}` 进度。
- 执行结束时 publish `{"event":"done", ...}`，SSE 随后关闭。
- 缓存近期已发布事件（capacity 条），让"执行已开始一小段后客户端才连上"也能补看开头。

Redis 背板（基线技术栈点名 Redis，原「配而未用」）：
- 若 `settings.REDIS_URL` 可连通，`publish`/`complete` 会把同一帧额外写入 Redis
  （pub/sub 通道 + 历史列表），使多进程/多实例订阅成为可能；连接失败/未配置时
  静默回退到纯进程内总线，单机 MVP 不受影响。
- 订阅侧默认使用进程内队列（同进程最实时）；后台 pump 把进程内帧同步到 Redis 供
  跨进程订阅使用。当 Redis 不可达时，整个链路退化到进程内，正确性不受影响。
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Any

from app.config import settings

# record_id → 总线句柄
_buses: dict[int, "_ExecBus"] = {}

# 历史缓存长度（Redis 列表尾部保留条数）
_HIST_CAP = 200

# 已完成总线的保留时长（秒）：给「执行刚结束、前端才点开详情」留补看历史的窗口
_BUS_RETENTION = 600.0

# 单例 Redis 客户端（不可达则为 None，后续不再重试，避免热路径抖动）
_redis: Any = None
_redis_checked = False


async def _get_redis() -> Any:
    """惰性获取 redis.asyncio 客户端；不可达返回 None。"""
    global _redis, _redis_checked
    if _redis_checked:
        return _redis
    _redis_checked = True
    url = getattr(settings, "REDIS_URL", "") or ""
    if not url:
        return None
    try:
        import redis.asyncio as aioredis  # noqa: WPS433

        client = aioredis.from_url(url, decode_responses=True)
        await client.ping()
        _redis = client
    except Exception:  # noqa: BLE001
        # Redis 不可达：回退到进程内，不阻断执行
        _redis = None
    return _redis


def _chan(record_id: int) -> str:
    return f"atp:exec:{record_id}"


def _hist_key(record_id: int) -> str:
    return f"atp:exec:{record_id}:hist"


class _ExecBus:
    """单个执行记录的总线：一个广播队列 + 近期事件缓存（+ 可选 Redis 背板）。"""

    def __init__(self, capacity: int = _HIST_CAP, record_id: int | None = None) -> None:
        self._capacity = capacity
        self._recent: deque[str] = deque(maxlen=capacity)
        self._subs: list[asyncio.Queue[str]] = []
        self._done = False
        self._done_at: float | None = None
        self._final: str | None = None
        self._record_id = record_id

    def publish(self, event: dict[str, Any]) -> None:
        """发布一条事件：缓存并广播给所有订阅者，并异步同步到 Redis。"""
        frame = _frame(event)
        self._recent.append(frame)
        for q in list(self._subs):
            try:
                q.put_nowait(frame)
            except asyncio.QueueFull:
                # 订阅太慢：丢弃，避免阻塞执行侧
                pass
        self._mirror_to_redis(frame)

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
        self._done_at = time.time()
        self._mirror_to_redis(self._final)

    def _mirror_to_redis(self, frame: str) -> None:
        """把帧异步写入 Redis pub/sub + 历史列表（fire-and-forget，失败忽略）。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # 无事件循环（如启动期测试），跳过
        rid = self._record_id
        if rid is None:
            return
        loop.create_task(_redis_publish(rid, frame))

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

    @property
    def done_at(self) -> float | None:
        """complete() 的时刻；未完成为 None。用于过期回收判定。"""
        return self._done_at

    @property
    def sub_count(self) -> int:
        return len(self._subs)


async def _redis_publish(record_id: int, frame: str) -> None:
    """写一帧到 Redis：RPUSH 历史 + PUBLISH 通道。失败静默（已有进程内广播兜底）。"""
    client = await _get_redis()
    if client is None:
        return
    try:
        pipe = client.pipeline()
        pipe.rpush(_hist_key(record_id), frame)
        pipe.ltrim(_hist_key(record_id), -_HIST_CAP, -1)  # 保留尾部 capacity 条
        pipe.publish(_chan(record_id), frame)
        await pipe.execute()
    except Exception:  # noqa: BLE001
        pass


def get_bus(record_id: int) -> _ExecBus:
    """取/建某执行记录的总线。执行侧创建后才会有事件流。"""
    if record_id not in _buses:
        # 建新总线时顺手扫一遍过期的：无需后台任务，回收随执行频率自然发生
        sweep_buses()
        _buses[record_id] = _ExecBus(record_id=record_id)
    return _buses[record_id]


def cleanup_bus(record_id: int) -> None:
    """执行完成且无订阅者后清理，防内存泄漏。

    由 SSE 端点在最后一个订阅者退场时调用（见 api/v1/execution.py）。
    """
    bus = _buses.get(record_id)
    if bus is not None and bus.done and bus.sub_count == 0:
        _buses.pop(record_id, None)


def sweep_buses(*, retention: float = _BUS_RETENTION) -> int:
    """回收「已完成 + 无订阅者 + 完成超过 retention 秒」的总线，返回回收条数。

    仅靠 cleanup_bus 收不干净：CI 触发的执行往往全程没有 SSE 客户端连上，
    unsubscribe 的 finally 分支根本不会走，那些总线会一直留在 _buses 里。
    保留 retention 秒是给「执行刚结束、前端才点开详情」留补看历史的窗口，
    与 _ExecBus._recent 的回放语义一致。
    """
    now = time.time()
    stale = [
        rid
        for rid, bus in _buses.items()
        if bus.done
        and bus.sub_count == 0
        and bus.done_at is not None
        and now - bus.done_at > retention
    ]
    for rid in stale:
        _buses.pop(rid, None)
    return len(stale)


def _frame(event: dict[str, Any]) -> str:
    """把事件 dict 包成 SSE data 帧（不带尾随空行，由发送方补）。"""
    event = {"ts": time.time(), **event}
    return f"data: {json.dumps(event, ensure_ascii=False)}"

