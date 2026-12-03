"""PPA 施压机守护进程（容器入口，见 docker-compose 的 perf-agent 服务）。

生命周期：
    复用/登记令牌 → 独立协程周期发心跳 + 主循环长轮询领任务
    → 领到任务就本地 fork 出 locust standalone 打压（逐秒 tick 回传）
    → 交终帧 → 回到长轮询。后端不可用只退避重试，进程不退出。

## 为什么是「出站长轮询」

施压机常在 NAT 后面、也不开入站端口。让**施压机出站**长轮询后端领任务，防火墙不用为压测
单独开口子；后端只需记住「谁在等活」。长轮询而非短轮询，是为了「有活立刻开跑」。

## 为什么 locust 必须在子进程里跑（本进程一行 locust 都不能 import）

`import locust` 会执行 `gevent.monkey.patch_all()`，在已有第二个线程的进程里死锁。本进程
必然有第二个线程——心跳按 `docs/性能测试_任务清单.md:76` 就是独立协程（压测把 CPU 压满时
心跳还得跳得动，否则会被后端误判掉线）。两个要求撞在一起，locust 只能 fork。

所以本模块**只** import `locust_runner.run_with_locust`（它自己走 subprocess，且模块级不
import locust/gevent，见其模块头），绝不 import locust 本体。

## 本机该起多少并发：agent 按「秩」自己算

任务 spec 里 `users` 是**总**并发，`agent_ids` 是参与本次运行的机器名单。

    base, rem = divmod(users, len(agent_ids));  本机 = base + (1 if rank < rem else 0)

份额之和恰好等于 `users`，且每台机器算法一致 → 后端可以对整队**广播同一份 spec**
（`perf_agents.dispatch_task` 就是这个形态），不必逐台算份额再分别投递。

**`agent_ids` 缺失或自己不在名单里时拒跑**（份额记 -1）：那意味着这台机器可能按整份并发压
上去，读数凭空翻倍，而报告里没有任何字段能暴露它——比直接失败危险得多
（与 `perf_agents.require_workers` 的 D1 判据同一条理由）。

## 停止

六个机器端点里**没有**「叫停」端点，所以停 = 信号（SIGTERM/SIGINT）+ 时长到点。信号置位后
经 `run_with_locust` 的 stop-file 让 locust 优雅收工，已采样本仍能出带分位的终帧（与「直接
硬杀」的差别就在这里）。正因为没有叫停端点，agent 交终帧**一律重试到成功或明确不可归属
（404）为止**——那是本次运行的全部成果。

## 运行形态

    python -X utf8 -m app.services.perf_agent

必须走 `-m`（与 `perf_worker` 同款）：走脚本路径时 `sys.path[0]` 是 `app/services`，
`import app.*` 直接 ModuleNotFoundError。
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import os
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping

import httpx

from app.services.locust_runner import run_with_locust

#: 机器侧端点前缀。权威来源是 `app/api/v1/perf.py` 的 `APIRouter(prefix="/perf")` 加
#: `main.py` 的 `app.include_router(perf.router, prefix=settings.API_V1_PREFIX)`。
#: openapi 实测：/api/v1/perf/agents[/register|heartbeat|next-task|tick|result]。
_API_PREFIX = "/api/v1/perf/agents"

DEFAULT_BACKEND_URL = "http://backend:3088"
DEFAULT_TOKEN_FILE = "/tmp/perf_agent_token"
#: 心跳周期。必须明显小于服务端掉线阈值（perf_agents.DEFAULT_HEARTBEAT_TIMEOUT_SEC=90s），
#: 否则一次网络抖动就会被判离线。
DEFAULT_HEARTBEAT_SEC = 15.0
DEFAULT_RETRY_MAX = 60
DEFAULT_RETRY_BASE_SEC = 5.0
DEFAULT_HTTP_TIMEOUT_SEC = 15.0

#: 服务端把申请的 `hold_sec` 夹在 60s 内（api/v1/perf.py 的 `_AGENT_HOLD_MAX_SEC`），故读超时
#: 按 60s + 余量算就够覆盖任何一轮长轮询，**不必**去镜像服务端的 `DEFAULT_HOLD_SEC`。
POLL_TIMEOUT_MARGIN_SEC = 15.0
POLL_TIMEOUT_SEC = 60.0 + POLL_TIMEOUT_MARGIN_SEC

#: tick 攒批窗口。`on_tick` 在 locust 读取线程里回调，就地发 HTTP 会让读子进程 stdout 的
#: 线程被网络抖动拖住（读慢一层，子进程管道就积压），所以只入队、由独立协程攒批发。
TICK_FLUSH_SEC = 1.0

#: 交终帧的退避上限：终帧是本次运行的全部成果，重试要够久，但退避不能无限涨。
FINAL_RETRY_DELAY_CAP_SEC = 30.0
#: 收到退出信号后最多再花这么久送终帧。容器 stop 会在 SIGTERM 后硬杀，非要送完反而连日志
#: 都留不下；与其被硬杀，不如如实放弃并留下记录。
FINAL_GRACE_SEC = 5.0

_TOKEN_MODE = 0o600


def _log(msg: str) -> None:
    """一行一条、立即 flush：容器日志按行读，缓冲住等于排障时什么都看不到。"""
    print(f"[perf-agent] {msg}", flush=True)


def _short(resp: httpx.Response, limit: int = 200) -> str:
    """日志用的响应体摘要（可能是 HTML 错误页，别把日志刷爆）。"""
    try:
        text = " ".join(resp.text.split())
    except Exception:  # noqa: BLE001  读 body 失败不该影响日志本身
        return ""
    return text[:limit]


def _opt_int(value: Any) -> int | None:
    """宽松整数读取：spec 来自网络，字段缺失/为 null 是常态而不是异常。"""
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        _log(f"环境变量 {key}={raw!r} 不是数字，改用默认值 {default}")
        return default


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    return int(_env_float(env, key, float(default)))


def _pkg_version(name: str) -> str:
    """`importlib.metadata` 不执行模块体，所以用它碰 locust 是安全的（见模块头）。"""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _local_ip() -> str:
    """本机在默认出口上的 IP，探不到返回空串（容器网络里这不算异常）。

    UDP `connect` 只设默认对端、不发任何包，所以不产生流量也不会被防火墙拦。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return str(sock.getsockname()[0])
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""
    finally:
        sock.close()


def _host_info() -> dict[str, Any]:
    """登记/心跳里带的本机信息，落 `perf_agents.host_info`、并在 `metrics.agents[].host` 展示。

    每次心跳都带：容器重启后 IP 可能变，而登记只在没有可用令牌时才发生，光靠登记会把过期
    的 IP 一直挂在机器列表上。
    """
    return {"ip": _local_ip(), "hostname": socket.gethostname(), "pid": os.getpid()}


def _capabilities() -> dict[str, Any]:
    """机器能力，只做展示、不参与调度（见 `AgentRegisterIn` 的 docstring）。"""
    return {
        "engine": "locust-standalone",
        "locust": _pkg_version("locust"),
        "python": sys.version.split()[0],
    }


def _read_token_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _write_token_file(path: str, token: str) -> None:
    """0600 落盘。令牌即机器身份，同容器内的其他用户不该读到。"""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _TOKEN_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
        # O_CREAT 的 mode 会被 umask 削掉几位，显式再设一次才是真的 0600。
        os.chmod(path, _TOKEN_MODE)
    except OSError as exc:
        _log(f"令牌落盘失败（{exc}）：重启后会重新登记并轮换令牌")


class _TokenRejectedError(RuntimeError):
    """内部信号：领任务时令牌被拒（401），值得换一次令牌再试。"""


@dataclass(frozen=True)
class Config:
    """进程配置，全部来自环境变量。

    **不 import `app.config`**：那会要求 SECRET_KEY（无默认值，缺失即启动失败），而 agent 是
    纯客户端——既不签 JWT 也不连库，没有理由被后端配置绑住（实测 `locust_runner` 的引入链
    确实不牵 `app.config`/sqlalchemy）。
    """

    backend_url: str
    name: str
    token_file: str
    register_token: str
    heartbeat_sec: float
    #: >0 时用它当长轮询时长；0（默认）用服务端心跳应答里建议的值。
    hold_sec_cap: float
    retry_max: int
    retry_base_sec: float
    http_timeout_sec: float

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        src = os.environ if env is None else env
        return cls(
            backend_url=(src.get("PERF_BACKEND_URL") or DEFAULT_BACKEND_URL).strip(),
            name=(src.get("PERF_AGENT_NAME") or socket.gethostname()).strip(),
            token_file=(src.get("PERF_AGENT_TOKEN_FILE") or DEFAULT_TOKEN_FILE).strip(),
            register_token=(src.get("PERF_AGENT_REGISTER_TOKEN") or "").strip(),
            heartbeat_sec=_env_float(src, "PERF_AGENT_HEARTBEAT_SEC", DEFAULT_HEARTBEAT_SEC),
            hold_sec_cap=_env_float(src, "PERF_AGENT_HOLD_SEC", 0.0),
            retry_max=_env_int(src, "PERF_AGENT_RETRY_MAX", DEFAULT_RETRY_MAX),
            retry_base_sec=_env_float(src, "PERF_AGENT_RETRY_BASE_SEC", DEFAULT_RETRY_BASE_SEC),
            http_timeout_sec=_env_float(src, "PERF_AGENT_HTTP_TIMEOUT_SEC", DEFAULT_HTTP_TIMEOUT_SEC),
        )


def _shard_users(task: Mapping[str, Any], agent_id: int) -> int:
    """算本机这次该起多少并发（见模块头「本机该起多少并发」）。

    :returns: 本机份额；`0` = 合法但没分到（`users` 少于机器数）；`-1` = spec 不足以定秩，
        **拒跑**（绝不能按整份并发开跑）。
    """
    total = _opt_int(task.get("users"))
    if total is None or total <= 0:
        return -1

    roster = task.get("agent_ids")
    ids = [int(x) for x in roster] if isinstance(roster, (list, tuple)) else []
    declared = _opt_int(task.get("agents_total"))

    if not ids:
        # 没有名单就无从定秩；只有「就一台机器」时整份并发才是无歧义的。
        return total if (declared or 1) <= 1 else -1
    if declared is not None and declared != len(ids):
        # 名单与台数对不上：判不出该切给谁，拒跑而不是猜一个。
        return -1
    if agent_id not in ids:
        return -1

    base, rem = divmod(total, len(ids))
    return base + (1 if ids.index(agent_id) < rem else 0)


def _shard_load(task: Mapping[str, Any], agent_id: int) -> tuple[int, list[dict], float, float | None]:
    """Share each stage and throughput target; keep stage timings identical."""
    stages = list(task.get("stages") or [])
    peak = max([_opt_int(task.get("users")) or 0] + [_opt_int(s.get("users")) or 0 for s in stages])
    users = _shard_users({**task, "users": peak}, agent_id)
    if users < 0:
        return users, [], 1.0, None
    roster = task.get("agent_ids") or [agent_id]
    rank = list(roster).index(agent_id)
    local_stages = []
    for stage in stages:
        total = max(0, _opt_int(stage.get("users")) or 0)
        base, rem = divmod(total, len(roster))
        local_stages.append({**stage, "users": base + int(rank < rem)})
    fraction = users / peak if peak else 0
    spawn_rate = max(0.001, (_opt_int(task.get("spawn_rate")) or 1) * fraction)
    rps = (_opt_int(task.get("rps")) or 0) * fraction
    return users, local_stages, spawn_rate, rps if rps > 0 else None


def _empty_final(name: str, note: str) -> dict[str, Any]:
    """没打成（拒跑 / 份额 0 / 压测异常）时交的终帧：与 `summarize` 同形、全 0。

    交而不是不交——引擎线程在等每台机器交终帧，不交就把整次运行挂死。但全 0 的终帧在
    `metrics.agents[]` 里跟「跑了一轮但一个请求都没成功」长得一样，所以额外带
    `agent_error`：`run.finals` 是 agent 唯一能留下失败原因的地方，`aggregate` 目前不读它
    （因此不影响既有 metrics 形状），但报告与排障读得到。
    """
    return {
        "total": 0,
        "tps": 0,
        "trans_per_sec": 0,
        "errors": 0,
        "error_rate": 0,
        "concurrency": 0,
        "configured_users": 0,
        "spawn_rate": 0,
        "ramp_sec": 0,
        "ramp_incomplete": False,
        "elapsed_sec": 0,
        "cpu_used": None,
        # 单机 engine 与既有 locust 引擎同值；跨机聚合后由 perf_agents.aggregate 统一盖成
        # ENGINE_NAME，所以这里填什么都不会漏到 metrics.engine 上。
        "engine": "locust",
        "timeline": [],
        "top_errors": [],
        "error_samples": [],
        "request_samples": [],
        "avg_rt_ms": 0,
        "p95_ms": 0,
        "min_ms": 0,
        "max_ms": 0,
        "percentiles": [],
        "latency_hist": [],
        "per_api": [],
        "response_times": {},
        "name": name,
        "host_info": _host_info(),
        "agent_error": note,
    }


async def _sleep_or_shutdown(sec: float, shutdown: threading.Event) -> bool:
    """睡 `sec` 秒，但 `shutdown` 置位就立刻醒。返回 True 表示是被叫醒的。

    分片睡是因为 `threading.Event` 不能 await（信号处理器在别的线程里置位），而
    `asyncio.sleep(sec)` 一旦睡下去就没人叫得醒——退出时要等满整个心跳/退避周期。
    """
    deadline = time.monotonic() + max(0.0, sec)
    while not shutdown.is_set():
        remain = deadline - time.monotonic()
        if remain <= 0:
            return False
        await asyncio.sleep(min(0.25, remain))
    return True


class Agent:
    """一台施压机的运行时。串行接单：同一时刻最多跑一次压测。"""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.token = ""
        self.agent_id = 0
        #: 服务端在心跳应答里建议的长轮询时长（客户端不猜这个值）。
        self.hold_sec = 0.0
        self.shutdown = threading.Event()
        self._http: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._tick_q: asyncio.Queue[tuple[int, dict[str, Any]]] | None = None
        self._stop_lock = threading.Lock()
        self._active_stop: threading.Event | None = None

    # ---------- 对外：停止 ----------

    def request_shutdown(self) -> None:
        """置退出信号，并让正在跑的那一轮提前收工。可从任意线程调（信号处理器就是）。"""
        self.shutdown.set()
        with self._stop_lock:
            stop = self._active_stop
        if stop is not None:
            stop.set()
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            # 叫醒挂在长轮询上的主循环
            loop.call_soon_threadsafe(wake.set)

    # ---------- HTTP ----------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        timeout: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """一次 HTTP 往返（不重试）。出网只在这里，认证头与超时口径统一。

        POST 一律给 dict 体：这些端点的入参模型是必填的，空 body 会被 FastAPI 判 422。
        """
        assert self._http is not None
        hdrs: dict[str, str] = {}
        if self.token:
            hdrs["X-Agent-Token"] = self.token
        if headers:
            hdrs.update(headers)
        return await self._http.request(
            method,
            _API_PREFIX + path,
            json=dict(body) if body is not None else None,
            headers=hdrs,
            timeout=timeout if timeout is not None else httpx.Timeout(self.cfg.http_timeout_sec),
        )

    def _absorb_heartbeat(self, resp: httpx.Response) -> None:
        data = (resp.json() or {}).get("data") or {}
        agent_id = _opt_int(data.get("agent_id"))
        if agent_id:
            self.agent_id = agent_id
        try:
            hold = float(data.get("hold_sec"))
        except (TypeError, ValueError):
            return
        if hold > 0:
            self.hold_sec = hold

    def _hold_body(self) -> dict[str, Any]:
        """领任务时申请挂多久。能不给就不给——服务端才有权威（它要跟自己的掉线阈值对齐）。"""
        if self.cfg.hold_sec_cap > 0:
            return {"hold_sec": self.cfg.hold_sec_cap}
        if self.hold_sec > 0:
            return {"hold_sec": self.hold_sec}
        return {}

    # ---------- 登记 ----------

    async def _register(self) -> bool:
        """走共享登记令牌登记，拿到明文令牌并落盘（服务端只存哈希，之后再读不回）。"""
        if not self.cfg.register_token:
            _log("登记失败：既没有可用的本地令牌，也没配 PERF_AGENT_REGISTER_TOKEN")
            return False
        resp = await self._request(
            "POST",
            "/register",
            body={
                "name": self.cfg.name,
                "capabilities": _capabilities(),
                "host_info": _host_info(),
            },
            headers={"X-Register-Token": self.cfg.register_token},
        )
        if resp.status_code != 200:
            _log(f"登记失败 HTTP {resp.status_code}：{_short(resp)}")
            return False
        data = (resp.json() or {}).get("data") or {}
        token = str(data.get("token") or "")
        if not token:
            _log("登记应答里没有 token")
            return False
        self.token = token
        self.agent_id = _opt_int(data.get("agent_id")) or 0
        _write_token_file(self.cfg.token_file, token)
        _log(
            f"登记成功：name={self.cfg.name} agent_id={self.agent_id}"
            f"；令牌已落 {self.cfg.token_file}(0600)"
        )
        return True

    async def _ensure_registered(self) -> bool:
        """确保手上有可用令牌：**先复用本地文件**，确认失效了才重新登记。

        不每次启动都登记，是因为登记按名字幂等并**轮换**令牌（旧令牌立即失效）。容器重启
        重登记本无妨，但两台机器配了同一个名字时会互相把对方的令牌踢掉——复用本地令牌就把
        这个自伤面关掉了。
        """
        saved = _read_token_file(self.cfg.token_file)
        if saved:
            self.token = saved
            resp = await self._request("POST", "/heartbeat", body={"host_info": _host_info()})
            if resp.status_code == 200:
                self._absorb_heartbeat(resp)
                _log(f"复用本地令牌：{self.cfg.token_file} agent_id={self.agent_id}")
                return True
            if resp.status_code == 401:
                _log("本地令牌已失效（401），重新登记")
            else:
                # 后端活着但拒绝（403/5xx）：不是令牌的问题，别把令牌换掉。
                _log(f"令牌探测异常 HTTP {resp.status_code}：{_short(resp)}")
                return False
            self.token = ""
        return await self._register()

    # ---------- 心跳 / tick ----------

    async def _heartbeat_loop(self) -> None:
        """独立协程发心跳——**绝不**由压测线程代发。

        施压机被 CPU 压满时心跳仍要跳得动，否则会被后端判掉线；`docs/性能测试_任务清单.md:76`
        否决「worker 代理采样」是同一条理由。心跳失败只记日志、绝不退出进程。
        """
        while not self.shutdown.is_set():
            try:
                resp = await self._request("POST", "/heartbeat", body={"host_info": _host_info()})
                if resp.status_code == 200:
                    self._absorb_heartbeat(resp)
                elif resp.status_code == 401:
                    _log("心跳 401：令牌失效，重新登记")
                    self.token = ""
                    await self._ensure_registered()
                else:
                    _log(f"心跳 HTTP {resp.status_code}：{_short(resp)}")
            except Exception as exc:  # noqa: BLE001  心跳不能因任何单次失败而中断
                _log(f"心跳失败（{type(exc).__name__}: {exc}）")
            await _sleep_or_shutdown(self.cfg.heartbeat_sec, self.shutdown)

    async def _flush_ticks(self, run_id: int, frames: list[dict[str, Any]]) -> None:
        """上报一批 tick。尽力而为：失败只记日志，不重试、不抛。

        协调态已结束时服务端会静默丢弃并回 `accepted=0`（agent 比后端慢半拍是常态），那是
        200，不该当故障记。
        """
        if not frames:
            return
        try:
            resp = await self._request("POST", "/tick", body={"run_id": run_id, "ticks": frames})
        except Exception as exc:  # noqa: BLE001
            _log(f"tick 上报失败（{type(exc).__name__}: {exc}），丢弃 {len(frames)} 帧")
            return
        if resp.status_code != 200:
            _log(f"tick HTTP {resp.status_code}：{_short(resp)}")

    async def _tick_sender(self) -> None:
        """把 `on_tick` 攒下的帧批量上报（攒批理由见 `TICK_FLUSH_SEC`）。"""
        assert self._tick_q is not None
        while True:
            try:
                first = await asyncio.wait_for(self._tick_q.get(), timeout=TICK_FLUSH_SEC)
            except asyncio.TimeoutError:
                if self.shutdown.is_set():
                    return
                continue
            frames = [first]
            while True:
                try:
                    frames.append(self._tick_q.get_nowait())
                except asyncio.QueueEmpty:
                    break
            # 按 run_id 分组：帧里带着 run_id 就不能靠「当前运行」猜，否则一次运行的尾巴帧
            # 可能被记到下一次运行头上（曲线就串了）。
            grouped: dict[int, list[dict[str, Any]]] = {}
            for run_id, frame in frames:
                grouped.setdefault(run_id, []).append(frame)
            for run_id, rows in grouped.items():
                await self._flush_ticks(run_id, rows)

    # ---------- 领任务 / 跑任务 ----------

    async def _race_shutdown(self, coro: Any) -> dict[str, Any] | None:
        """让一次长轮询与退出信号赛跑：SIGTERM 时不必等它挂到 `hold_sec` 到期。"""
        assert self._wake is not None
        wake = asyncio.ensure_future(self._wake.wait())
        work = asyncio.ensure_future(coro)
        try:
            done, _ = await asyncio.wait({work, wake}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            wake.cancel()
        if work in done:
            return work.result()
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        return None

    async def _poll_once(self) -> dict[str, Any] | None:
        """一次长轮询。返回任务体；`None` = 204（后端活着但没活）。"""
        resp = await self._request(
            "POST",
            "/next-task",
            body=self._hold_body(),
            timeout=httpx.Timeout(POLL_TIMEOUT_SEC, connect=self.cfg.http_timeout_sec),
        )
        if resp.status_code == 204:
            return None
        if resp.status_code == 401:
            raise _TokenRejectedError
        if resp.status_code != 200:
            raise RuntimeError(f"领任务 HTTP {resp.status_code}：{_short(resp)}")
        data = (resp.json() or {}).get("data") or {}
        return data or None

    async def _next_task(self) -> dict[str, Any] | None:
        """领任务，内部处理一次令牌轮换。

        204 就立刻再等一轮（**不算失败、不进退避**）：204 的语义是「这次没内容」，正是为了
        把「后端活着只是闲」和「后端像死了」分开——否则正常待机会被当成故障刷日志。
        """
        retried = False
        while not self.shutdown.is_set():
            try:
                return await self._race_shutdown(self._poll_once())
            except _TokenRejectedError:
                if retried:
                    raise RuntimeError("重新登记后领任务仍是 401") from None
                retried = True
                _log("领任务 401：令牌失效，重新登记")
                self.token = ""
                if not await self._ensure_registered():
                    raise RuntimeError("令牌失效且重新登记失败") from None
        return None

    async def _run_task(self, task: Mapping[str, Any]) -> None:
        """跑一次压测并把终帧交回去。任何异常都要转成一份终帧，绝不静默不回。"""
        run_id = _opt_int(task.get("run_id")) or 0
        users_total = _opt_int(task.get("users"))
        roster = task.get("agent_ids")
        agents_total = (
            len(roster) if isinstance(roster, (list, tuple)) and roster else None
        ) or _opt_int(task.get("agents_total")) or 1
        shard, local_stages, local_spawn_rate, local_rps = _shard_load(task, self.agent_id)

        if shard < 0:
            note = (
                f"任务 spec 不足以定本机份额（users={users_total} agents_total={agents_total} "
                f"agent_ids={roster!r} 本机 agent_id={self.agent_id}），已拒跑"
            )
            _log(f"运行 {run_id}：{note}")
            await self._post_final(run_id, _empty_final(self.cfg.name, note))
            return
        if shard == 0:
            note = f"本机份额 0 用户（users={users_total} / {agents_total} 台）"
            _log(f"运行 {run_id}：{note}，直接交空终帧")
            await self._post_final(run_id, _empty_final(self.cfg.name, note))
            return

        stop = self._install_stop()
        assert self._loop is not None and self._tick_q is not None
        loop, queue = self._loop, self._tick_q

        def _on_tick(frame: dict[str, Any]) -> None:
            # 在 locust 读取线程里被调用：只入队，绝不在这里碰 HTTP。
            loop.call_soon_threadsafe(queue.put_nowait, (run_id, dict(frame)))

        _log(
            f"运行 {run_id} 开跑：本机 {shard} 用户 / 共 {users_total} 用户 {agents_total} 台，"
            f"时长 {task.get('duration_sec')}s spawn_rate={task.get('spawn_rate')}"
        )
        try:
            metrics = await asyncio.to_thread(
                run_with_locust,
                list(task.get("targets") or []),
                shard,
                _opt_int(task.get("duration_sec")) or 0,
                local_spawn_rate,
                _on_tick,
                stop,
                local_rps,
                list(task.get("dataset_rows") or []) or None,
                local_stages or None,
                dict(task.get("base_vars") or {}) or None,
            )
        except Exception as exc:  # noqa: BLE001  压测崩了也得交终帧，否则整次运行挂死
            note = f"本机压测失败：{type(exc).__name__}: {exc}"
            _log(f"运行 {run_id} {note}")
            metrics = _empty_final(self.cfg.name, note)
        finally:
            with self._stop_lock:
                self._active_stop = None

        final = dict(metrics)
        # `name`/`host_info` 由 agent 补：summarize 不知道自己在哪台机器上，而
        # metrics.agents[].host 只从终帧里读 host_info。
        final.setdefault("name", self.cfg.name)
        final.setdefault("host_info", _host_info())
        await self._await_tick_drain()
        await self._post_final(run_id, final)

    def _install_stop(self) -> threading.Event:
        """给本轮装一个新的停止信号，并登记为「正在跑的那一轮」。"""
        stop = threading.Event()
        with self._stop_lock:
            self._active_stop = stop
            already_leaving = self.shutdown.is_set()
        if already_leaving:
            # 退出信号在开跑前就到了：别再压一轮，让 locust 立刻收工。
            stop.set()
        return stop

    async def _await_tick_drain(self, timeout: float = 3.0) -> None:
        """等 tick 队列排空再交终帧：否则最后几帧会落在终帧之后，曲线缺个尾巴。"""
        assert self._tick_q is not None
        deadline = time.monotonic() + timeout
        while not self._tick_q.empty() and time.monotonic() < deadline:
            await asyncio.sleep(0.1)

    async def _post_final(self, run_id: int, final: Mapping[str, Any]) -> None:
        """交终帧。这是本次运行的全部成果，所以**重试到成功或明确不可归属为止**。

        404 不重试：协调态没了（运行已聚合完或后端重启过），终帧已无归属，重试只会把
        「数据没送到」变成「一直没送到」。
        """
        body = {"run_id": run_id, "final": dict(final)}
        grace_deadline: float | None = None
        for attempt in range(1, self.cfg.retry_max + 1):
            if self.shutdown.is_set():
                if grace_deadline is None:
                    grace_deadline = time.monotonic() + FINAL_GRACE_SEC
                elif time.monotonic() >= grace_deadline:
                    _log(f"运行 {run_id} 正在退出且终帧仍未送达，放弃上报")
                    return
            try:
                resp = await self._request("POST", "/result", body=body)
            except Exception as exc:  # noqa: BLE001
                _log(
                    f"运行 {run_id} 终帧上报失败（{type(exc).__name__}: {exc}）"
                    f" retry {attempt}/{self.cfg.retry_max}"
                )
                await self._backoff(attempt)
                continue

            if resp.status_code == 200:
                _log(
                    f"运行 {run_id} 终帧已交：total={final.get('total')} "
                    f"errors={final.get('errors')} "
                    f"response_times={len(final.get('response_times') or {})} 桶"
                )
                return
            if resp.status_code == 404:
                _log(f"运行 {run_id} 协调态不存在（已结束或后端重启过），终帧无处归属，放弃")
                return
            if resp.status_code == 401:
                _log("终帧 401：令牌失效，重新登记后重试")
                self.token = ""
                await self._ensure_registered()
                continue
            _log(
                f"运行 {run_id} 终帧 HTTP {resp.status_code}：{_short(resp)}"
                f" retry {attempt}/{self.cfg.retry_max}"
            )
            await self._backoff(attempt)
        _log(f"运行 {run_id} 终帧在 {self.cfg.retry_max} 次重试后仍未送达")

    async def _backoff(self, attempt: int) -> None:
        delay = min(self.cfg.retry_base_sec * attempt, FINAL_RETRY_DELAY_CAP_SEC)
        await _sleep_or_shutdown(delay, self.shutdown)

    # ---------- 主流程 ----------

    async def run(self) -> int:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._tick_q = asyncio.Queue()

        async with httpx.AsyncClient(
            base_url=self.cfg.backend_url.rstrip("/"),
            timeout=httpx.Timeout(self.cfg.http_timeout_sec),
            limits=httpx.Limits(max_keepalive_connections=4, max_connections=8),
            headers={"User-Agent": f"prism-perf-agent/{self.cfg.name}"},
        ) as http:
            self._http = http
            while not self.shutdown.is_set():
                try:
                    ok = await self._ensure_registered()
                except Exception as exc:  # noqa: BLE001
                    _log(f"登记/探测失败（{type(exc).__name__}: {exc}）")
                    ok = False
                if ok:
                    break
                _log(f"登记未成功，{self.cfg.retry_base_sec:.0f}s 后重试")
                if await _sleep_or_shutdown(self.cfg.retry_base_sec, self.shutdown):
                    return 0
            if self.shutdown.is_set():
                return 0

            heartbeat = asyncio.ensure_future(self._heartbeat_loop())
            ticker = asyncio.ensure_future(self._tick_sender())
            failures = 0
            try:
                while not self.shutdown.is_set():
                    try:
                        task = await self._next_task()
                    except Exception as exc:  # noqa: BLE001
                        failures += 1
                        delay = min(self.cfg.retry_base_sec * failures, FINAL_RETRY_DELAY_CAP_SEC)
                        _log(
                            f"领任务失败（{type(exc).__name__}: {exc}）"
                            f" retry {failures}/{self.cfg.retry_max}，{delay:.0f}s 后重试"
                        )
                        if await _sleep_or_shutdown(delay, self.shutdown):
                            break
                        continue
                    failures = 0
                    if task is not None:
                        await self._run_task(task)
            finally:
                self.shutdown.set()
                heartbeat.cancel()
                ticker.cancel()
                await asyncio.gather(heartbeat, ticker, return_exceptions=True)
        _log("已退出")
        return 0


def _install_signal_handlers(agent: Agent) -> None:
    """SIGTERM/SIGINT → 停止本轮压测 + 退出。

    容器 stop 先发 SIGTERM。置位后 `run_with_locust` 经 stop-file 让 locust 优雅收工，已采
    样本仍能出带分位的终帧——与「直接硬杀只留逐秒 tick」的差别就在这里。
    """

    def _handler(signum: int, _frame: Any) -> None:
        _log(f"收到信号 {signum}：停止压测并退出")
        agent.request_shutdown()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError, AttributeError):
            # 非主线程或平台不支持：退化成默认行为，不影响主流程。
            pass


def main() -> int:
    cfg = Config.from_env()
    _log(
        f"启动：backend={cfg.backend_url} name={cfg.name} token_file={cfg.token_file}"
        f" heartbeat={cfg.heartbeat_sec:.0f}s hold={cfg.hold_sec_cap or 'server'}"
        f" retry={cfg.retry_max}x{cfg.retry_base_sec:.0f}s"
    )
    agent = Agent(cfg)
    _install_signal_handlers(agent)
    try:
        return asyncio.run(agent.run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
