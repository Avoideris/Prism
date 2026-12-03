"""AI 对话的后台生成 run：把生成从 HTTP 请求的生命周期里剥出来。

生成放后台任务、活在本进程内存里，客户端来不来都照跑；订阅者（HTTP 响应）只从帧缓冲读、
断开只退订不取消 run。否则客户端一断开就抛 GeneratorExit、会话记 aborted，切个菜单就掐断生成。

并发粒度是会话：一个会话最多一个活跃 run（同会话再发由 API 层挡成 409）。帧缓冲存原样 SSE 字符串，
订阅端零反序列化，中途接入与一开始就听逐字节相同。

边界：注册表是单进程内存。`--reload` 重启/多 worker 都看不到这里的 run，重启会中断在跑的生成，
由 `app.main._sweep_stuck_generations` 在启动时把那些会话记成 failed。跨重启续跑不在本轮。
"""
from __future__ import annotations

import asyncio
from app.core.sse import sse
import time
import uuid
from dataclasses import dataclass, field
from typing import AsyncIterator

DONE_FRAME = "data: [DONE]\n\n"

# 单个 run 的帧缓冲上限。超限后只停缓冲不停生成：完整正文照样落库，数据库始终是唯一真相。
MAX_BUFFERED_CHARS = 2_000_000

# 终态 run 保留多久：够用户切回来看完尾巴和诊断，又不至于长期占着内存。
FINISHED_TTL_SECONDS = 600

# 订阅者干等多久发一次心跳（SSE 注释帧），别让反代把长时间无字节的连接当死连接掐掉。
_HEARTBEAT_SECONDS = 15.0




@dataclass
class ChatRun:
    """一个会话的后台生成任务及其帧缓冲。"""

    session_id: int
    run_id: str
    frames: list[str] = field(default_factory=list)
    # processing → 正在生成；done → 已终止（正常结束/出错/被停止都算）
    status: str = "processing"
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    stopped_by_user: bool = False
    truncated: bool = False
    task: asyncio.Task | None = None
    _chars: int = 0
    _waiters: list[asyncio.Future] = field(default_factory=list)

    @property
    def live(self) -> bool:
        return self.status == "processing"

    def append(self, frame: str) -> None:
        """写入一帧并唤醒所有订阅者。"""
        if self.truncated and frame != DONE_FRAME:
            return
        self.frames.append(frame)
        self._chars += len(frame)
        if self._chars > MAX_BUFFERED_CHARS and not self.truncated:
            self.truncated = True
            self.frames.append(
                sse(
                    {
                        "txt": "\n（输出过长，实时回放已截断；完整内容已保存在本条消息里，"
                        "刷新页面即可看到全文。）\n"
                    }
                )
            )
        self._wake()

    def finish(self) -> None:
        """标记终态。缺 `[DONE]` 就补一帧，订阅者永远等得到收尾。"""
        if self.status != "processing":
            return
        if not self.frames or self.frames[-1] != DONE_FRAME:
            self.frames.append(DONE_FRAME)
        self.status = "done"
        self.finished_at = time.monotonic()
        self._wake()

    def _wake(self) -> None:
        for fut in self._waiters:
            # 已取消的 future 也是 done，set_result 会抛 InvalidStateError，必须先判。
            if not fut.done():
                fut.set_result(None)
        self._waiters.clear()

    async def _wait_for_more(self) -> None:
        """等到有新帧或进入终态；超时则返回（由调用方发心跳后重试）。"""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._waiters.append(fut)
        try:
            await asyncio.wait_for(fut, timeout=_HEARTBEAT_SECONDS)
        except asyncio.TimeoutError:
            pass
        finally:
            if fut in self._waiters:
                self._waiters.remove(fut)


class RunAlreadyLive(RuntimeError):
    """该会话已有活跃 run。调用方应转成 409，而不是并排再起一条。"""


_runs: dict[int, ChatRun] = {}


def prune(now: float | None = None) -> None:
    """清掉过期的终态 run（在每次 start/subscribe 时顺手做，不另起定时器）。"""
    current = time.monotonic() if now is None else now
    for session_id, run in list(_runs.items()):
        if run.live or run.finished_at is None:
            continue
        if current - run.finished_at > FINISHED_TTL_SECONDS:
            _runs.pop(session_id, None)


def get_run(session_id: int) -> ChatRun | None:
    """取该会话的 run（含 TTL 内刚结束的，便于切回来补看尾巴）。"""
    prune()
    return _runs.get(session_id)


def live_run(session_id: int) -> ChatRun | None:
    run = get_run(session_id)
    return run if run is not None and run.live else None


def live_session_ids() -> set[int]:
    prune()
    return {sid for sid, run in _runs.items() if run.live}


def start_run(session_id: int, stream: AsyncIterator[str]) -> ChatRun:
    """把一条 SSE 生成器挂成后台 run。

    `stream` 通常就是 `ai._stream_chat(...)`：它自己管终态落库与中断语义，
    这里只负责"跑完它、把帧存下来、结束时叫醒订阅者"。
    """
    prune()
    existing = live_run(session_id)
    if existing is not None:
        raise RunAlreadyLive(f"会话 {session_id} 已有活跃生成 run={existing.run_id}")

    run = ChatRun(session_id=session_id, run_id=uuid.uuid4().hex[:12])
    _runs[session_id] = run

    async def _pump() -> None:
        try:
            async for frame in stream:
                run.append(frame)
        except asyncio.CancelledError:
            # "停止"走这条：取消传进 _stream_chat 的 CancelledError 分支，由它保留内容并记 aborted
            run.append(sse({"stopped": True, "reason": "生成已被停止"}))
            raise
        except Exception as exc:  # noqa: BLE001
            # _stream_chat 已把可预期错误变 error 帧；漏到这儿是它的 bug，绝不能静默（订阅者会一直等）
            run.append(sse({"error": f"后台生成任务异常：{type(exc).__name__}: {exc}"}))
        finally:
            run.finish()

    run.task = asyncio.get_running_loop().create_task(_pump())
    return run


def reserve(session_id: int) -> ChatRun:
    """给非流式生成占一个会话槽：它不挂 SSE run，但同样要独占会话。

    与 `start_run` 共用同一把锁（都写 `_runs`），流式与非流式之间也互斥。
    检查—占位在本函数内同步完成、中途不 await，对其它协程原子。
    """
    prune()
    existing = live_run(session_id)
    if existing is not None:
        raise RunAlreadyLive(f"会话 {session_id} 已有活跃生成 run={existing.run_id}")
    run = ChatRun(session_id=session_id, run_id=uuid.uuid4().hex[:12])
    _runs[session_id] = run
    return run


def release(session_id: int) -> None:
    """释放 `reserve` 占的槽。非流式没有订阅者，直接移除、不留 TTL 回放。

    只动 `reserve` 起的占位（`task is None`），不误删 start_run 的流式 run。
    """
    run = _runs.get(session_id)
    if run is not None and run.task is None:
        _runs.pop(session_id, None)


async def subscribe(session_id: int, from_index: int = 0) -> AsyncIterator[str]:
    """订阅某会话的 run：先重放 `frames[from_index:]`，再跟随新帧。

    断开只退订：本函数**不碰** `run.task`，所以关标签页/切页面不会中断生成。
    """
    run = get_run(session_id)
    if run is None:
        # 明确回一帧"没在跑"，前端才能把"没有生成"和"生成中"分开，而不是靠超时猜。
        yield sse({"live": False, "session_id": session_id})
        yield DONE_FRAME
        return

    index = max(0, from_index)
    while True:
        if index < len(run.frames):
            frame = run.frames[index]
            index += 1
            yield frame
            if frame == DONE_FRAME:
                return
            continue
        if not run.live:
            # 终态且缓冲已排空（finish 一定补过 [DONE]，正常走不到这）
            return
        await run._wait_for_more()
        if index >= len(run.frames) and run.live:
            yield ": keep-alive\n\n"


def cancel(session_id: int) -> ChatRun | None:
    """真停止：取消后台任务。返回被停的 run，没有活跃 run 则 None。"""
    run = live_run(session_id)
    if run is None:
        return None
    run.stopped_by_user = True
    if run.task is not None and not run.task.done():
        run.task.cancel()
    return run


def reset_for_tests() -> None:
    """测试隔离用：清空注册表（生产代码不要调用）。"""
    for run in _runs.values():
        if run.task is not None and not run.task.done():
            run.task.cancel()
    _runs.clear()
