"""PPA（Prism Perf Agent）服务端协议服务：注册 / 令牌 / 心跳 / 长轮询领任务 / 跨机聚合。

## 为什么是「出站长轮询」而不是「后端连施压机」

施压机常在 NAT 后面、也没开端口。让**施压机出站**长轮询后端领任务，防火墙规则不用为
压测单独开口子；后端只需记住「谁在等活」。这是本模块存在的前提，不是实现细节。

## 状态分两处放，不是随意的

* **落库**（`perf_agents` 表）：身份、令牌哈希、状态、心跳时间、累计计数。这些必须
  活过后端重启——否则重启一次就要把每台施压机重新注册一遍。
* **内存**（本模块 `_slots` / `_runs`）：长轮询的待领任务、每一秒的 tick、各机的终帧。
  这些与**某一次运行**同生命周期；后端一重启，运行本身就已经死了（与
  `perf_runs._runs` 同款理由），把半截协调态写进库只会留下永远对不上号的垃圾行。

## 聚合凭什么成立

各机上报的是 `{桶键: 计数}`，桶键由 :func:`app.services.perf_histogram.bucket_key`
**纯数值决定**，所以逐键相加与「把各机样本拼起来再桶化」**逐字节相等**（见该模块的合并律）。
本模块只做「合并 + 把合并后的直方图喂给纯函数」，不自己实现任何分位/均值数学。

对照：既有的 `locust_runner._build_histogram` 桶边界由 `[min, max]` 数据依赖导出，
各机不同 → **物理上不可相加**，这正是分布式 locust 路径拿不到跨机合并直方图的原因。

## 三条跨线程/跨机约束，改代码前先读

1. **心跳必须与压测解耦**。施压机被 CPU 压满时心跳仍要跳得动，否则会被误判掉线——
   这正是 `docs/性能测试_任务清单.md:76` 否决「worker 代理采样」的同一条理由。
   所以心跳走独立的 HTTP 端点，不夹在 tick 里，也不由压测线程代发。
2. **引擎线程轮询终帧，事件循环线程写终帧**。`perf_runs._run_engine` 是**同步**函数
   （跑在线程池里），而 agent 的 HTTP 上报落在事件循环线程。因此 `AgentRun` 的
   可变状态由一把 `threading.Lock` 护住，并对外暴露 :func:`pending_agents` 供引擎线程
   轮询——语义与 `locust_runner` 里父进程轮询子进程 stdout 完全一致。
3. **JSON 往返会把直方图键变成字符串**。`{490: 3}` 经 `json.dumps/loads` 回来是
   `{"490": 3}`，若不转回 int，`Counter.update` 会把它与 `{490: 3}` 当成两个桶——
   合并结果静默翻倍且不报错。故入库/入内存前一律 :func:`_coerce_hist` 归一。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mixins import utcnow
from app.models.perf_agents import (
    STATUS_BUSY,
    STATUS_OFFLINE,
    STATUS_ONLINE,
    PerfAgent,
)
from app.services.perf_histogram import (
    avg_from_hist,
    hist_to_display_buckets,
    merge_histograms,
    percentiles_from_hist,
    total_from_hist,
)
from app.services.perf_scenario import ERR_SAMPLES_MAX, REQUEST_SAMPLES_CAP

#: 本引擎的 `metrics.engine` 取值。前端/报告按它区分是谁跑的，不要改字面量。
ENGINE_NAME = "prism-agent"

#: 长轮询挂多久。必须**小于**后端判定掉线的心跳阈值，否则 agent 在正常等活时就会被判离线。
DEFAULT_HOLD_SEC = 25.0

#: 心跳超时阈值。取 3 倍 hold_sec 的余量，容忍一次网络抖动 + 一次长轮询往返。
DEFAULT_HEARTBEAT_TIMEOUT_SEC = 90.0

#: 令牌熵。`token_urlsafe(32)` ≈ 256 bit，够撑住「令牌即机器身份」这个强度。
TOKEN_BYTES = 32

#: 聚合后错误榜/请求样本的上限，与既有引擎同口径（`perf_scenario` 的常量）。
TOP_ERRORS_LIMIT = 5

__all__ = [
    "ENGINE_NAME",
    "DEFAULT_HOLD_SEC",
    "DEFAULT_HEARTBEAT_TIMEOUT_SEC",
    "AgentRun",
    "WorkerShortError",
    "new_agent_token",
    "hash_agent_token",
    "register_agent",
    "find_agent_by_token",
    "heartbeat",
    "list_agents",
    "sweep_offline",
    "agent_to_dict",
    "load_json",
    "push_task",
    "dispatch_task",
    "clear_task",
    "drop_slot",
    "await_next_task",
    "open_run",
    "close_run",
    "get_run",
    "claim",
    "ingest_tick",
    "ingest_final",
    "mark_lost",
    "on_agent_offline",
    "pending_agents",
    "merge_tick_frames",
    "build_timeline",
    "aggregate",
    "require_workers",
]


# ==================== 令牌 ====================


def new_agent_token() -> str:
    """生成一个新令牌（明文）。只在注册响应里回一次，此后库中只有哈希。"""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_agent_token(token: str) -> str:
    """令牌 → 落库哈希。

    用裸 sha256 而非 bcrypt（`core/security.py:hash_password`）：令牌是 256 bit 的
    高熵随机串，不存在字典攻击面，不需要加盐 + 慢哈希；而心跳/每次上报都要校验一次
    令牌，bcrypt 的刻意慢在这里是纯负担。**与人类口令的取舍不同，不要混用。**
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ==================== JSON 文本列 ====================


def _dump_json(value: Mapping[str, Any] | None) -> str | None:
    """`capabilities` / `host_info` 是 Text + json.dumps（理由见 `models/perf_agents.py` 第 2 条）。"""
    return None if value is None else json.dumps(dict(value), ensure_ascii=False)


def load_json(raw: str | None) -> dict[str, Any]:
    """把 JSON 文本列读回 dict。坏数据/非对象退化成 `{}`——这两列只做展示，不值得为它抛异常。"""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}




# ==================== 注册 / 心跳 / 掉线（落库部分） ====================


async def register_agent(
    db: AsyncSession,
    name: str,
    *,
    capabilities: Mapping[str, Any] | None = None,
    host_info: Mapping[str, Any] | None = None,
) -> tuple[PerfAgent, str]:
    """按机器别名幂等注册，返回 ``(agent, 明文令牌)``。

    同名即同一台机器：复用该行并**轮换令牌**（旧令牌立即失效），不新建行。这样
    「重装/重启后重新注册」与「有人拿旧令牌冒充」是同一个动作的两种结果——轮换即撤销。

    状态处理：正在跑压测的机器（`busy`）重连时**保留 busy**，不因为重注册就假装空闲；
    其余情况置 `online`（注册成功本身就是一次存活性证明）。

    本函数同时算一次心跳（刷新 `last_heartbeat_at`）。`capabilities` / `host_info` **只在显式
    传入时覆盖**——不传就保留上一次登记值，这样「只换令牌」不会顺手抹掉机器信息。
    """
    token = new_agent_token()
    agent = (
        await db.execute(select(PerfAgent).where(PerfAgent.name == name))
    ).scalar_one_or_none()
    if agent is None:
        agent = PerfAgent(name=name, token_hash=hash_agent_token(token), status=STATUS_ONLINE)
        db.add(agent)
    else:
        agent.token_hash = hash_agent_token(token)
        if agent.status != STATUS_BUSY:
            agent.status = STATUS_ONLINE
    # 只在显式提供时覆盖：`register_agent(db, name)` 是纯粹的「换令牌 / 确保存在」，
    # 不该顺手把上一次登记的能力与主机信息抹成空。
    if capabilities is not None:
        agent.capabilities = _dump_json(capabilities)
    if host_info is not None:
        agent.host_info = _dump_json(host_info)
    agent.last_heartbeat_at = utcnow()
    await db.flush()
    return agent, token


async def find_agent_by_token(db: AsyncSession, token: str) -> PerfAgent | None:
    """按令牌认证 agent。只比对哈希，明文从不参与查询（也就从不落库/落日志）。"""
    if not token:
        return None
    digest = hash_agent_token(token)
    return (
        await db.execute(select(PerfAgent).where(PerfAgent.token_hash == digest))
    ).scalar_one_or_none()


async def heartbeat(
    db: AsyncSession,
    agent: PerfAgent,
    *,
    status: str | None = None,
    capabilities: Mapping[str, Any] | None = None,
    host_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """刷新心跳，返回给 agent 的应答（含 `server_time` 与建议的 `hold_sec`）。

    不显式给 `status` 时按 `current_run_id` 推导：有活就是 `busy`，没活就是 `online`。
    让 agent 自己报状态会多一个说谎面（它可能忘了在开跑/收工时改状态），
    而「正在跑哪次压测」后端本来就知道。
    """
    now = utcnow()
    agent.last_heartbeat_at = now
    if status is not None:
        agent.status = status
    elif agent.current_run_id is not None:
        agent.status = STATUS_BUSY
    else:
        agent.status = STATUS_ONLINE
    if capabilities is not None:
        agent.capabilities = _dump_json(capabilities)
    if host_info is not None:
        agent.host_info = _dump_json(host_info)
    await db.flush()
    return {
        "agent_id": agent.id,
        "name": agent.name,
        "status": agent.status,
        "server_time": now.isoformat(),
        "hold_sec": DEFAULT_HOLD_SEC,
    }


async def list_agents(db: AsyncSession, *, status: str | None = None) -> list[PerfAgent]:
    """机器列表（按名字排序，便于前端稳定展示）。"""
    stmt = select(PerfAgent).order_by(PerfAgent.name)
    if status is not None:
        stmt = stmt.where(PerfAgent.status == status)
    return list((await db.execute(stmt)).scalars().all())


async def sweep_offline(
    db: AsyncSession, *, timeout_sec: float = DEFAULT_HEARTBEAT_TIMEOUT_SEC
) -> list[PerfAgent]:
    """把心跳超时的 agent 标 `offline`，返回被标掉的机器。

    `last_heartbeat_at IS NULL`（注册过但从未上报）**一并标掉**：模型 docstring 第 3 条
    定的口径是「NULL 按不在线处理」。反过来说，一台机器只要真的活着，注册后就会立刻
    心跳，没有理由长期停在 NULL——停在 NULL 的那些本来就是该被清扫的。

    只扫当前非 offline 的行：已经离线的机器每轮都重判一遍是白烧全表。
    """
    now = utcnow()
    rows = (
        await db.execute(select(PerfAgent).where(PerfAgent.status != STATUS_OFFLINE))
    ).scalars().all()
    stale: list[PerfAgent] = []
    for agent in rows:
        last = agent.last_heartbeat_at
        if last is None or (now - last).total_seconds() > timeout_sec:
            agent.status = STATUS_OFFLINE
            stale.append(agent)
    if stale:
        await db.flush()
    return stale


def agent_to_dict(agent: PerfAgent) -> dict[str, Any]:
    """把一行机器序列化成前端/agent 都能吃的 dict（JSON 文本列在这里解开）。"""
    return {
        "id": agent.id,
        "name": agent.name,
        "status": agent.status,
        "capabilities": load_json(agent.capabilities),
        "host_info": load_json(agent.host_info),
        "last_heartbeat_at": (
            agent.last_heartbeat_at.isoformat() if agent.last_heartbeat_at else None
        ),
        "current_run_id": agent.current_run_id,
        "total_runs": agent.total_runs,
        "total_requests": agent.total_requests,
    }


# ==================== 长轮询领任务（内存部分） ====================


@dataclass
class _AgentSlot:
    """一台 agent 的长轮询信箱。"""

    agent_id: int
    condition: asyncio.Condition
    #: 待领任务；`None` 表示没活。领走即清空——投递是一次性的，不做「重复领取」。
    pending: dict[str, Any] | None = None
    #: 该 agent 最近一次被唤醒/领活的时刻（monotonic，只用于诊断）。
    dispatched_at: float | None = None
    last_poll_at: float | None = None


_slots: dict[int, _AgentSlot] = {}


def agent_poll_ready(agent_id: int, *, since: float | None = None) -> bool:
    """A recent authenticated task poll proves the dispatch path is reachable."""
    slot = _slots.get(agent_id)
    last = slot.last_poll_at if slot else None
    return last is not None and time.monotonic() - last < 90 and (since is None or last >= since)


async def _slot(agent_id: int) -> _AgentSlot:
    """取（或懒建）某台 agent 的信箱。

    `asyncio.Condition()` 必须在**运行中的事件循环**里创建（3.10+ 首次使用即绑定 loop），
    所以本函数是 async 而不是在模块导入时预建。
    """
    slot = _slots.get(agent_id)
    if slot is None:
        slot = _AgentSlot(agent_id=agent_id, condition=asyncio.Condition())
        _slots[agent_id] = slot
    return slot


async def push_task(agent_id: int, task: Mapping[str, Any]) -> None:
    """把一份任务挂到某台 agent 的信箱上并唤醒它。

    投递方**不需要**知道有没有人在等：任务挂在那儿，下次长轮询立刻拿到。
    这个「先挂后等」的顺序正是长轮询不会丢任务的原因——反过来（先等后挂）就会。
    """
    slot = await _slot(agent_id)
    async with slot.condition:
        slot.pending = dict(task)
        slot.condition.notify_all()


async def dispatch_task(
    run_id: int, spec: Mapping[str, Any], agent_ids: Iterable[int]
) -> list[int]:
    """给一批 agent 投同一份任务（`spec` 里是本次运行的公共部分，`run_id` 自动带上）。

    每台机器分到的并发份额不同时，调用方对每台准备一份 spec 分别调 :func:`push_task`；
    本函数只覆盖「同一份配置广播给整队」这个常见形态。
    """
    sent: list[int] = []
    for agent_id in agent_ids:
        await push_task(agent_id, {**dict(spec), "run_id": run_id})
        sent.append(agent_id)
    return sent


async def clear_task(agent_id: int) -> None:
    """撤回尚未被领走的任务（运行被取消、或该机器刚被判掉线时用）。"""
    slot = _slots.get(agent_id)
    if slot is None:
        return
    async with slot.condition:
        slot.pending = None


def drop_slot(agent_id: int) -> None:
    """丢掉某台 agent 的信箱（机器被删除、或进程收尾时用）。

    等待中的协程不会被强杀：它会在 `hold_sec` 后自然超时返回 `None`，
    下次轮询重建信箱。**留一个可能被唤醒的空信箱比留一个永远醒不来的协程安全。**
    """
    _slots.pop(agent_id, None)


async def await_next_task(
    agent_id: int, hold_sec: float = DEFAULT_HOLD_SEC
) -> dict[str, Any] | None:
    """长轮询：等该 agent 的待领任务，最多 `hold_sec` 秒。超时返回 `None`（端点转 204）。

    无协程泄漏的关键在两处：

    * `pending` 的检查在**锁内**。若在锁外判、再进锁等，投递方可能在两者之间
      `notify_all()`，此后 `wait()` 永远等不到通知——任务挂着、协程挂着，双输。
    * `asyncio.wait_for` 超时会取消 `condition.wait()`，而 `Condition.wait` 的
      `finally` 负责释放锁；客户端断开触发的 `CancelledError` 走同一条路。
      因此无论超时、取消还是正常唤醒，锁都不会被泄漏出去。
    """
    slot = await _slot(agent_id)
    slot.last_poll_at = time.monotonic()
    async with slot.condition:
        if slot.pending is None:
            try:
                await asyncio.wait_for(slot.condition.wait(), timeout=hold_sec)
            except asyncio.TimeoutError:
                return None
        return _take(slot)


def _take(slot: _AgentSlot) -> dict[str, Any] | None:
    task = slot.pending
    slot.pending = None
    slot.dispatched_at = time.monotonic()
    return task


# ==================== 运行协调（内存部分） ====================


@dataclass
class AgentRun:
    """一次 `prism-agent` 压测的服务端协调态。

    `lock` 护住下面所有可变字段：写方是**事件循环线程**（HTTP 上报），读方是
    **引擎线程**（`_run_engine` 在线程池里轮询终帧）。这一条是本类存在的理由，
    去掉锁就等于把 `perf_runs.append()` 注释里警告的那类竞态重新引进来。
    """

    result_id: int
    #: 期望到齐的 agent id（D1 等齐判定的分母）。
    expected: list[int] = field(default_factory=list)
    #: 等不齐时是否允许降级（默认不允许——静默少打一半并发比直接失败更糟）。
    allow_short: bool = False
    #: 本次运行的配置总量，用于算 `configured_users` / `ramp_sec`。
    users: int = 0
    spawn_rate: int = 0
    duration_sec: int = 0
    stages: list[dict[str, Any]] = field(default_factory=list)
    engine_note: str = ""
    #: 实际认领的机器：agent_id -> 机器名。
    claimed: dict[int, str] = field(default_factory=dict)
    #: 逐机逐秒 tick：agent_id -> {sec: 帧}。
    ticks: dict[int, dict[int, dict[str, Any]]] = field(default_factory=dict)
    #: 逐机终帧：agent_id -> 载荷（含 `response_times`）。
    finals: dict[int, dict[str, Any]] = field(default_factory=dict)
    #: 掉线机明细（对外即 `metrics.agents_lost[]`）。
    lost: list[dict[str, Any]] = field(default_factory=list)
    lost_ids: set[int] = field(default_factory=set)
    #: D1 降级标记（对外即 `metrics.worker_short`）。
    worker_short: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


_runs: dict[int, AgentRun] = {}


def open_run(
    result_id: int,
    *,
    expected: Iterable[int] | None = None,
    allow_short: bool = False,
    users: int = 0,
    spawn_rate: int = 0,
    duration_sec: int = 0,
    stages: list[dict[str, Any]] | None = None,
    engine_note: str = "",
) -> AgentRun:
    """登记一次 prism-agent 运行。重复 `result_id` 会覆盖旧协调态（同一 result 只跑一次）。"""
    run = AgentRun(
        result_id=result_id,
        expected=list(expected or []),
        allow_short=allow_short,
        users=users,
        spawn_rate=spawn_rate,
        duration_sec=duration_sec,
        stages=list(stages or []),
        engine_note=engine_note,
        started_at=time.monotonic(),
    )
    _runs[result_id] = run
    return run


def get_run(result_id: int) -> AgentRun | None:
    return _runs.get(result_id)


def close_run(result_id: int) -> None:
    """摘掉运行协调态（引擎已聚合完、终帧已落库之后）。"""
    run = _runs.pop(result_id, None)
    if run is not None:
        run.finished_at = time.monotonic()


def claim(result_id: int, agent_id: int, name: str = "") -> None:
    """记录「这台机器认领了这次运行」（用于 D1 的到齐计数与 `agents[]` 名单）。"""
    run = _runs.get(result_id)
    if run is None:
        return
    with run.lock:
        run.claimed[agent_id] = name


def ingest_tick(result_id: int, agent_id: int, frame: Mapping[str, Any]) -> dict[str, Any] | None:
    """摄入一条逐秒 tick，并把**跨机合并后**的该秒帧推给实时曲线。

    推给前端的是合并帧而不是原始帧：前端只画一条曲线，各机分别画会让「整个机群
    此刻的 RPS」变成 N 条各说各话的线。合并口径见 :func:`merge_tick_frames`。

    :returns: 合并后的该秒帧；运行协调态不存在、或 `sec` 非法的帧返回 `None`（丢弃，不猜）。
    """
    run = _runs.get(result_id)
    if run is None:
        return None
    try:
        sec = int(frame.get("sec"))
    except (TypeError, ValueError):
        return None
    with run.lock:
        run.ticks.setdefault(agent_id, {})[sec] = dict(frame)
        frames = [per_sec[sec] for per_sec in run.ticks.values() if sec in per_sec]
    merged = merge_tick_frames(frames)
    if merged is None:
        return None
    _push_live_tick(result_id, merged)
    return merged


def _push_live_tick(result_id: int, tick: Mapping[str, Any]) -> None:
    """把合并帧送进既有 SSE 通道（懒导入：`perf_runs` 反向也要 import 本模块）。"""
    from app.core.sse import sse
    from app.services import perf_runs

    live = perf_runs.get_run(result_id)
    if live is not None:
        live.append(sse({"type": "tick", "tick": dict(tick)}))


def ingest_final(result_id: int, agent_id: int, payload: Mapping[str, Any]) -> bool:
    """摄入一台机器的终帧。`response_times` 的字符串键在这里归一成 int。

    :returns: 运行协调态不存在则 `False`（端点据此回 404）。同一台机器重复交终帧是覆盖写
        （仍返回 `True`）——agent 网络抖动后重发同一份数据是常态，把重试判成失败反而会
        逼出「重试到成功」的死循环。
    """
    run = _runs.get(result_id)
    if run is None:
        return False
    data = dict(payload)
    data["response_times"] = _coerce_hist(data.get("response_times"))
    with run.lock:
        run.finals[agent_id] = data
    return True


def _coerce_hist(raw: Any) -> dict[int, int]:
    """JSON 对象键是字符串，必须转回 int。

    不转的后果是静默的：`{"490": 3}` 与 `{490: 3}` 在 `Counter.update` 眼里是两个键，
    合并后的计数直接翻倍，而且**不会报任何错**。所以这里是硬边界，不是清洗。
    """
    if not isinstance(raw, Mapping):
        return {}
    out: dict[int, int] = {}
    for key, count in raw.items():
        try:
            bucket = int(key)
            amount = int(count)
        except (TypeError, ValueError):
            continue
        if amount:
            out[bucket] = out.get(bucket, 0) + amount
    return out


def mark_lost(result_id: int, agent_id: int, reason: str = "") -> None:
    """把一台机器记为掉线：它会进 `agents_lost[]`，并让整次运行标 `partial`。

    中途掉线**不重试、不找人替补**：重试会让「观测到的并发」与配置值对不上，
    而这次压测的数字已经不可信了——如实标 partial 比悄悄补一台更诚实。
    """
    run = _runs.get(result_id)
    if run is None:
        return
    with run.lock:
        if agent_id in run.lost_ids:
            return
        run.lost_ids.add(agent_id)
        run.lost.append(
            {
                "agent_id": agent_id,
                "name": run.claimed.get(agent_id, ""),
                "reason": reason or "心跳超时",
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )


def on_agent_offline(agent_ids: Iterable[int], reason: str = "") -> list[int]:
    """清扫循环判定某机掉线后调用：把它从**所有**正在跑的运行里记成 lost。

    清扫是按机器维度的（一台机器掉线就掉线了），而 lost 是按运行维度的，
    所以这里要做一次「机器的离线 → 各次运行的 partial」的传播。
    """
    hit: list[int] = []
    for agent_id in agent_ids:
        for run in list(_runs.values()):
            if agent_id in run.claimed and agent_id not in run.lost_ids:
                mark_lost(run.result_id, agent_id, reason)
                hit.append(run.result_id)
    return hit


def pending_agents(run: AgentRun) -> list[int]:
    """还没交终帧、也还没被判掉线的 agent id——**引擎线程**轮询用。

    加锁读，与 `ingest_final` / `mark_lost` 的写互斥；空列表即「可以聚合了」。
    """
    with run.lock:
        return [
            agent_id
            for agent_id in run.expected
            if agent_id not in run.finals and agent_id not in run.lost_ids
        ]


# ==================== tick 合并与 timeline ====================


def merge_tick_frames(frames: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """把同一秒里各机的 tick 合并成一帧（7 键，与 `locust_runner.TickAggregator` 同形）。

    * `rps` / `errors` / `users` / `total`：跨机**相加**。
    * `avg_rt_ms`：按各机该秒的 `rps` **加权**——不是各机均值的算术平均。各机每秒
      请求数天然不等，算术平均会让只打了 3 个请求的机器和打了 3000 个的机器等权。
    * `error_rate`：用合并后的累计 `errors/total` 重算，保持与 `total` 自洽。

    空输入返回 `None`（而不是零帧）：没有机器的秒不该被画成一个 0 的点。
    """
    rows = [f for f in frames if f]
    if not rows:
        return None
    rps = sum(_num(f.get("rps")) for f in rows)
    errors = sum(_num(f.get("errors")) for f in rows)
    users = sum(_num(f.get("users")) for f in rows)
    total = sum(_num(f.get("total")) for f in rows)
    weighted = sum(_num(f.get("rps")) * _num(f.get("avg_rt_ms")) for f in rows)
    return {
        "sec": _num(rows[0].get("sec")),
        "rps": rps,
        "avg_rt_ms": round(weighted / rps, 2) if rps else 0,
        "errors": errors,
        "users": users,
        "total": total,
        "error_rate": round(_cum_errors(rows) / total * 100, 2) if total else 0,
    }


def build_timeline(ticks: Mapping[int, Mapping[int, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """逐机逐秒 tick → `metrics.timeline`（**5 键**，与 `locust_runner._build_timeline` 同形）。

    刻意只出 5 个键：`metrics.timeline` 的既有消费者（前端图表、报告）吃的是
    `{sec, rps, avg_rt_ms, errors, users}`；实时曲线的 7 键帧走 SSE，两条通道的载荷
    形状本就是分开的，这里不合并它们（否则 `metrics` 的形状会随引擎而变）。
    """
    seconds = sorted({sec for per_sec in ticks.values() for sec in per_sec})
    out: list[dict[str, Any]] = []
    for sec in seconds:
        merged = merge_tick_frames(
            [per_sec[sec] for per_sec in ticks.values() if sec in per_sec]
        )
        if merged is None:
            continue
        out.append(
            {
                "sec": merged["sec"],
                "rps": merged["rps"],
                "avg_rt_ms": merged["avg_rt_ms"],
                "errors": merged["errors"],
                "users": merged["users"],
            }
        )
    return out


def _num(value: Any) -> int:
    """容忍 `None`/脏值的整数读取（帧来自网络，缺字段是常态而非异常）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _cum_errors(rows: list[Mapping[str, Any]]) -> int:
    """各机**累计**错误数之和。

    每机 `total` 是它自己的累计值，而 `errors` 在 `TickAggregator` 里是**当秒**错误数
    （`self._err.get(k, 0)`），只有 `error_rate` 是累计口径。两者不同源，所以累计错误
    不能用 `errors` 字段——只能用各机的 `total × error_rate` 反推。这是既有实现的口径，
    照它反推才不会造出第二套账。
    """
    acc = 0.0
    for f in rows:
        total = _num(f.get("total"))
        if total:
            acc += total * float(f.get("error_rate") or 0) / 100.0
    return int(round(acc))


# ==================== 跨机聚合 ====================


def aggregate(run: AgentRun) -> dict[str, Any]:
    """把各机终帧聚合成与既有引擎同形的完整 `metrics`。

    延迟类指标**一律**来自合并后的直方图（`merge_histograms` → `perf_histogram` 的纯函数），
    本函数不实现任何分位/均值数学；只负责组装、以及把「谁没到」如实标出来。

    退化情形（空输入 / 单机 / 多机 / 有机器掉线）全部走同一条路径，不抛异常：
    没样本时 `avg_from_hist` 给 `0.0`、`percentiles_from_hist` 给四档 0、
    `hist_to_display_buckets` 给 `[]`——与 `summarize` 的「诚实退化」同款。
    """
    with run.lock:
        finals = dict(run.finals)
        ticks = {aid: dict(frames) for aid, frames in run.ticks.items()}
        lost = list(run.lost)
        claimed = dict(run.claimed)

    hists = [_coerce_hist(f.get("response_times")) for f in finals.values()]
    merged = merge_histograms(hists)
    hist_total = total_from_hist(merged)

    # `total` 用各机自报的请求数之和：直方图只装「有延迟的样本」，全失败（无延迟）的请求
    # 不在里面，用 hist_total 当 total 会少报。
    total = sum(_num(f.get("total")) for f in finals.values())
    errors = sum(_num(f.get("errors")) for f in finals.values())
    timeline = build_timeline(ticks)

    # `percentiles_from_hist` 返回的是桶键（int，忠实于直方图算法，T2 的 oracle 据此
    # 与 locust 逐值相等）。但 `metrics.percentiles[].ms` 在另两个引擎里是 `round(x, 2)`
    # 的 float，这里做一次类型归一，让 `metrics` 的形状不随引擎而变。
    percentiles = [
        {"label": item["label"], "ms": round(float(item["ms"]), 2)}
        for item in percentiles_from_hist(merged)
    ]
    p95 = next((p["ms"] for p in percentiles if p["label"] == "P95"), 0)
    avg_rt = round(avg_from_hist(merged), 2)

    # 并发：优先取合并曲线上的峰值（各机峰值不同时出现，逐机峰相加会高估）；
    # 没有曲线（全部机器只交了终帧）才退回「逐机峰值之和」，并在 note 里说清。
    if timeline:
        concurrency = max(t["users"] for t in timeline)
    else:
        concurrency = sum(_num(f.get("concurrency")) for f in finals.values())

    elapsed = max((float(f.get("elapsed_sec") or 0) for f in finals.values()), default=0.0)
    if not elapsed:
        elapsed = float(run.duration_sec)
    ramp_sec = round(run.users / max(1, min(run.spawn_rate, run.users)), 2) if run.users else 0.0

    partial = bool(lost)
    note = run.engine_note
    if partial:
        names = "、".join(item.get("name") or str(item.get("agent_id")) for item in lost)
        lost_note = f"{len(lost)} 台施压机中途掉线（{names}），指标为剩余机器的部分数据"
        note = f"{note}；{lost_note}" if note else lost_note
    if run.worker_short and not note:
        note = "施压机未按期望数量到齐（allow_short 降级），并发低于配置值"

    return {
        # —— 与 locust/httpx 两个引擎逐键对齐的既有字段 ——
        "total": total,
        "tps": round(total / elapsed, 2) if elapsed else 0,
        "trans_per_sec": round(total / elapsed, 2) if elapsed else 0,
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": concurrency,
        "configured_users": run.users,
        "spawn_rate": run.spawn_rate,
        "ramp_sec": ramp_sec,
        "ramp_incomplete": ramp_sec > run.duration_sec,
        "elapsed_sec": round(elapsed, 2),
        "cpu_used": None,
        "engine": ENGINE_NAME,
        "timeline": timeline,
        "top_errors": _merge_top_errors(finals),
        "error_samples": _collect(finals, "error_samples", ERR_SAMPLES_MAX),
        "request_samples": _collect(finals, "request_samples", REQUEST_SAMPLES_CAP),
        "avg_rt_ms": avg_rt,
        "p95_ms": p95,
        "min_ms": _edge(finals, "min_ms", merged, lowest=True),
        "max_ms": _edge(finals, "max_ms", merged, lowest=False),
        "percentiles": percentiles,
        # 唯一消费者是 perf_report._distribution_charts：必须仍是 [{lo,hi,count}] 升序。
        "latency_hist": hist_to_display_buckets(merged),
        "per_api": _merge_per_api(finals),
        # —— T2 加的可合并直方图（跨机聚合成败的证据本体）——
        "response_times": merged,
        # —— PPA 专有：谁在打、谁掉线、数据完不完整 ——
        "agents": _agent_rows(finals, claimed),
        "agents_lost": lost,
        "partial": partial,
        "worker_short": run.worker_short,
        "latency_samples": hist_total,
        "engine_note": note,
    }


def _agent_rows(
    finals: Mapping[int, Mapping[str, Any]], claimed: Mapping[int, str]
) -> list[dict[str, Any]]:
    """`metrics.agents[]`：**交了终帧的**机器逐台明细。

    没交终帧的机器不进这里，而是进 `agents_lost[]`——两张表分别是「谁贡献了数据」与
    「谁没贡献」，把它们混在一张表里，前端就得靠 `status` 字段再判一次，
    而那个字段天生会与 `partial` 打架。
    """
    rows: list[dict[str, Any]] = []
    for agent_id in sorted(finals):
        f = finals[agent_id]
        host = f.get("host_info")
        rows.append(
            {
                "agent_id": agent_id,
                "name": claimed.get(agent_id, "") or str(f.get("name") or ""),
                "host": (host or {}).get("ip", "") if isinstance(host, Mapping) else "",
                "concurrency": _num(f.get("concurrency")),
                "total": _num(f.get("total")),
                "errors": _num(f.get("errors")),
                "error_rate": f.get("error_rate", 0),
                "avg_rt_ms": f.get("avg_rt_ms", 0),
                "p95_ms": f.get("p95_ms", 0),
                "elapsed_sec": f.get("elapsed_sec", 0),
            }
        )
    return rows


def _edge(
    finals: Mapping[int, Mapping[str, Any]],
    field_name: str,
    merged: Mapping[int, int],
    *,
    lowest: bool,
) -> float:
    """min/max 延迟：优先取各机自报的精确值（`summarize` 里是样本真值），
    取不到才退回合并后的桶键（那是舍入值，只能算下界/上界）。"""
    values = [float(f[field_name]) for f in finals.values() if f.get(field_name) is not None]
    if values:
        return round(min(values) if lowest else max(values), 2)
    keys = [k for k, c in merged.items() if c]
    if not keys:
        return 0
    return float(min(keys) if lowest else max(keys))


def _merge_top_errors(finals: Mapping[int, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """跨机合并高频错误榜：按 `msg` 归类求和（各机单独 Top5 拼起来会漏掉「各机都排第 6」的共性问题）。"""
    counts: dict[str, int] = {}
    for f in finals.values():
        for row in f.get("top_errors") or []:
            if not isinstance(row, Mapping):
                continue
            msg = str(row.get("msg") or "")
            if msg:
                counts[msg] = counts.get(msg, 0) + _num(row.get("count"))
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:TOP_ERRORS_LIMIT]
    return [{"msg": msg, "count": n} for msg, n in ranked]


def _merge_per_api(finals: Mapping[int, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """跨机合并逐接口明细（按 `name` 归类，`count` 降序）。

    `avg_rt_ms` 用**请求数加权**合并（各机样本数不等，直接平均会偏）。

    `p95_ms` 取各机该接口 p95 的**最大值**，是上界而**不是**池化分位：正确池化需要逐接口
    的直方图，而 agent 只上报整机一份 `response_times`。取 max 至少不会低估长尾；
    顶层的 `p95_ms` 由合并直方图精确给出，这一列只作展示。
    """
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for f in finals.values():
        for row in f.get("per_api") or []:
            if isinstance(row, Mapping) and row.get("name"):
                groups.setdefault(str(row["name"]), []).append(row)
    out: list[dict[str, Any]] = []
    for name, rows in groups.items():
        count = sum(_num(r.get("count")) for r in rows)
        errors = sum(_num(r.get("errors")) for r in rows)
        out.append(
            {
                "name": name,
                "count": count,
                "avg_rt_ms": round(
                    sum(_num(r.get("count")) * float(r.get("avg_rt_ms") or 0) for r in rows)
                    / count,
                    2,
                )
                if count
                else 0,
                "p95_ms": max((float(r.get("p95_ms") or 0) for r in rows), default=0),
                "errors": errors,
                "error_rate": round(errors / count * 100, 2) if count else 0,
            }
        )
    out.sort(key=lambda r: r["count"], reverse=True)
    return out


def _collect(
    finals: Mapping[int, Mapping[str, Any]], key: str, cap: int
) -> list[Any]:
    """把各机的 `error_samples` / `request_samples` 拼起来并封顶。

    上限由既有引擎的常量（`ERR_SAMPLES_MAX` / `REQUEST_SAMPLES_CAP`）决定，不另立一套：
    这些是给人在报告里看一眼的，不是取证数据，跨机拼接不该放大体量。
    """
    out: list[Any] = []
    for f in finals.values():
        for row in f.get(key) or []:
            if len(out) >= cap:
                return out
            out.append(row)
    return out


# ==================== 等齐判定（D1） ====================


class WorkerShortError(RuntimeError):
    """期望的施压机没到齐，且未允许降级。

    **绝不在等不齐时静默开跑**：按 1 台机器打出来的 TPS，会被当成 2 台的成绩上报，
    而报告里没有任何一个字段能暴露这件事——这比直接失败危险得多。
    """


def require_workers(run: AgentRun, ready: Iterable[int]) -> bool:
    """等齐判定（D1）：`ready` 为已到齐的 agent id。

    * 全到齐 → 返回 `False`（`worker_short` 不变）。
    * 缺 + `allow_short=False` → 抛 :class:`WorkerShortError`，原因里带 `worker_short` 字样。
    * 缺 + `allow_short=True` → 置 `worker_short=True` 并留 `engine_note`，返回 `True`。
    """
    ready_set = set(ready)
    missing = [agent_id for agent_id in run.expected if agent_id not in ready_set]
    if not missing:
        return False
    if not run.allow_short:
        raise WorkerShortError(
            f"worker_short：期望 {len(run.expected)} 台施压机，实际到齐 "
            f"{len(run.expected) - len(missing)} 台，缺少 {missing}；"
            "如需按现有机器降级运行，请显式传 allow_short=true"
        )
    run.worker_short = True
    note = (
        f"worker_short：按 allow_short 降级，期望 {len(run.expected)} 台、"
        f"实际 {len(run.expected) - len(missing)} 台，缺少 {missing}"
    )
    run.engine_note = f"{run.engine_note}；{note}" if run.engine_note else note
    return True
