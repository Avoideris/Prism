"""性能压测后台 run：异步执行、逐秒 tick、优雅停止、终态落库与 SSE 帧重放。

本轮把 /perf/run 从同步阻塞改成后台执行，这里钉住那些"看起来还能跑、其实已经退化"
的点：
* 立案立刻返回，压测在后台真跑完并把终态落库（status/metrics/反规范化副本）；
* 逐秒 tick 真的发出来（SSE 实时图的数据源），且累计口径与终态 metrics 对得上；
* 「停止」是真动作：几秒内优雅收工，已采样本落成 status=stopped 的部分结果；
* 帧重放：刷新页面重挂流能从 0 补看全部曲线并正常收线，不会永远转圈；
* locust 子进程协议：TICK 前缀逐秒帧 + RESULT 终帧 + STOP 优雅停止（真子进程验证）。

用真文件 sqlite + WAL/busy_timeout pragma（与生产同构，理由同 test_chat_background_runs）；
压测目标用本机回声服务——mock 掉 httpx/locust 就等于没测"请求真的发出去了"。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.real_machine
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.database import Base
from app.models.execution import PerfResult
from app.services import locust_runner, perf_runs


class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    delay = 0.0
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        try:
            if _Echo.delay:
                time.sleep(_Echo.delay)  # 握得住请求，逐秒桶里才有东西
            payload = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        finally:
            pass

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:
        pass


@pytest_asyncio.fixture
async def maker(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'perf.db').as_posix()}"
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
        finally:
            cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture()
def echo():
    _Echo.delay = 0.0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        _Echo.delay = 0.0
        srv.shutdown()
        srv.server_close()


@pytest_asyncio.fixture(autouse=True)
def _clean_registry():
    perf_runs.reset_for_tests()
    yield


@pytest.fixture()
def no_notify(monkeypatch):
    """收件箱通知走独立事务，单测里换成本地记录，避免牵扯 inbox 的实现细节。"""
    calls: list[dict] = []

    async def _record(run, status, metrics, error):
        calls.append({"status": status, "metrics": metrics, "error": error})

    monkeypatch.setattr(perf_runs, "_notify", _record)
    return calls


async def _make_running_row(maker) -> int:
    async with maker() as db:
        row = PerfResult(plan_id=1, group_id=1, status="running")
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row.id


def _targets(echo_url: str) -> list[dict]:
    return [
        {
            "method": "GET",
            "url": f"{echo_url}/ping",
            "headers": {},
            "params": {},
            "body_kind": "none",
            "body": None,
        }
    ]


async def test_run_completes_persists_and_streams(maker, echo, no_notify, monkeypatch):
    """立案 → 后台真跑 → 终态落库 → 帧重放可完整回看并正常收线。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    rid = await _make_running_row(maker)

    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        exec_targets=_targets(echo), exec_users=2, exec_duration=1, exec_spawn_rate=2,
    )
    await asyncio.wait_for(run.task, timeout=30)
    assert run.status == "done"

    frames = [json.loads(f[5:].strip()) for f in run.frames]
    assert frames[-1]["type"] == "done", "终帧必须是 done，订阅者靠它收线"
    metrics = frames[-1]["metrics"]
    assert metrics["total"] > 0
    assert metrics["timeline"], "终态 metrics 必须带逐秒 timeline"
    assert metrics["cpu_source"] == "未配置采集端点", "没配采集端点就要如实说，不许编数"
    # tick 帧存在且与终态累计口径对得上（tick 是 SSE 实时图的数据源）
    ticks = [f["tick"] for f in frames if f["type"] == "tick"]
    if ticks:
        assert ticks[-1]["total"] <= metrics["total"]

    async with maker() as db:
        row = await db.get(PerfResult, rid)
        assert row.status == "done"
        assert json.loads(row.metrics)["total"] == metrics["total"], "落库的 metrics 要与终帧一致"
        assert row.error is None
        assert row.avg_rt_ms > 0 and row.tps > 0, "反规范化副本没填，列表排序就废了"

    got = [json.loads(f[5:].strip()) async for f in perf_runs.subscribe(rid)]
    assert got[-1]["type"] == "done"
    assert got[-1]["metrics"]["total"] == metrics["total"], "重放与实时必须是同一份数据"


async def test_stop_yields_partial_metrics(maker, echo, no_notify, monkeypatch):
    """停止是真动作：几秒内收工，已采样本落成 status=stopped 的部分结果。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    _Echo.delay = 0.05
    rid = await _make_running_row(maker)

    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        exec_targets=_targets(echo), exec_users=2, exec_duration=10, exec_spawn_rate=2,
    )
    await asyncio.sleep(2.0)
    assert perf_runs.stop(rid) is run, "stop 必须作用于那个活跃 run"
    t0 = time.monotonic()
    await asyncio.wait_for(run.task, timeout=30)
    assert time.monotonic() - t0 < 10, "停止后 run 任务应在几秒内结束，不是干等满时长"

    assert run.status == "stopped"
    frames = [json.loads(f[5:].strip()) for f in run.frames]
    assert frames[-1]["type"] == "stopped"
    metrics = frames[-1]["metrics"]
    assert metrics["total"] > 0, "已采的样本不该被扔掉"
    assert metrics["elapsed_sec"] < 10, "部分结果的时长必须小于配置时长，否则就是谎报"

    async with maker() as db:
        row = await db.get(PerfResult, rid)
        assert row.status == "stopped"
        assert row.metrics is not None
    assert no_notify and no_notify[0]["status"] == "stopped"


async def test_engine_failure_lands_failed_terminal(maker, no_notify, monkeypatch):
    """引擎彻底失败也要落 failed 终态 + 终帧：订阅者永远等得到收尾，行不能停在 running。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    rid = await _make_running_row(maker)

    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        # 不可路由的端口：httpx 全部连接失败；locust 也压不出结果时同样走 failed
        exec_targets=[{"method": "GET", "url": "http://127.0.0.1:9/x", "headers": {},
                        "params": {}, "body_kind": "none", "body": None}],
        exec_users=1, exec_duration=1, exec_spawn_rate=1,
    )
    await asyncio.wait_for(run.task, timeout=60)
    # 引擎自身可能把连接失败算成 100% 错误率的"完成"（done），也可能整体失败（failed）——
    # 两条都合法，唯独不能停在 running 或把行丢了。
    async with maker() as db:
        row = await db.get(PerfResult, rid)
        assert row.status in ("done", "failed")
        if row.status == "failed":
            assert row.error, "failed 行必须有原因"


async def test_cpu_sampler_start_failure_lands_failed_terminal(maker, no_notify, monkeypatch):
    monkeypatch.setattr("app.database.async_session_maker", maker)

    def _raise(*_args):
        raise RuntimeError("thread start failed")

    monkeypatch.setattr(perf_runs, "_start_cpu_sampler", _raise)
    rid = await _make_running_row(maker)
    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        exec_targets=[], exec_users=1, exec_duration=1, exec_spawn_rate=1,
        ssh={"host": "test"},
    )
    await asyncio.wait_for(run.task, timeout=5)

    async with maker() as db:
        row = await db.get(PerfResult, rid)
        assert row.status == "failed"
        assert "thread start failed" in row.error
    assert json.loads(run.frames[-1][5:].strip())["type"] == "failed"
    assert no_notify[0]["status"] == "failed"


async def test_engine_timeout_requests_cooperative_stop(maker, no_notify, monkeypatch):
    monkeypatch.setattr("app.database.async_session_maker", maker)
    monkeypatch.setattr(perf_runs, "_engine_timeout", lambda _run: 0.2)
    started = threading.Event()
    finished = threading.Event()

    def _blocking_engine(run):
        started.set()
        run.stop_requested.wait(2)
        finished.set()
        return {"total": 0}

    monkeypatch.setattr(perf_runs, "_run_engine", _blocking_engine)
    rid = await _make_running_row(maker)
    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        exec_targets=[], exec_users=1, exec_duration=1, exec_spawn_rate=1,
    )
    await asyncio.wait_for(run.task, timeout=5)

    assert started.is_set()
    assert run.stop_requested.is_set()
    assert finished.wait(1), "引擎应观察停止标志并退出"
    assert run.status == "failed"
    assert no_notify[0]["status"] == "failed"


async def test_subscribe_unknown_result_is_idle():
    frames = [f async for f in perf_runs.subscribe(987654321)]
    assert len(frames) == 1
    assert json.loads(frames[0][5:].strip())["type"] == "idle"


async def test_finished_runs_prune_after_ttl(maker, echo, no_notify, monkeypatch):
    monkeypatch.setattr("app.database.async_session_maker", maker)
    rid = await _make_running_row(maker)
    run = perf_runs.start_run(
        rid, plan_id=1, group_id=1, plan_name="P", group_name="G",
        exec_targets=_targets(echo), exec_users=1, exec_duration=1, exec_spawn_rate=1,
    )
    await asyncio.wait_for(run.task, timeout=30)
    assert perf_runs.get_run(rid) is run
    perf_runs.prune(now=time.monotonic() + perf_runs.FINISHED_TTL_SECONDS + 1)
    assert perf_runs.get_run(rid) is None, "过期的终态 run 必须被清掉，不能长期占内存"


def test_tick_aggregator_emits_only_complete_seconds():
    """桶按墙钟整秒发：半桶宁可等下一拍，不发半截数据（时钟注入，边界不抖）。"""
    base = 1000.0
    clock = {"now": base + 5.5}
    agg = locust_runner.TickAggregator(base, spawn_rate=1, now_fn=lambda: clock["now"])
    samples = [
        {"rt": 10.0 + k, "ok": k != 2, "ts": base + k + 0.5, "name": "GET /p"} for k in range(5)
    ]
    ticks = agg.advance(samples, peak_users=1)
    assert [t["sec"] for t in ticks] == [0, 1, 2, 3, 4], "第 5 秒还没过完，不许发半桶"
    by_sec = {t["sec"]: t for t in ticks}
    for k in range(5):
        assert by_sec[k]["rps"] == 1
        assert by_sec[k]["avg_rt_ms"] == 10.0 + k
    assert by_sec[2]["errors"] == 1
    assert ticks[-1]["total"] == 5, "累计 total 是逐秒 rps 的前缀和"
    assert ticks[-1]["error_rate"] == 20.0

    # 时间推进：没样本的完整秒也要发（rps=0），曲线才连续；旧桶绝不重发
    clock["now"] = base + 8.2
    ticks2 = agg.advance([], peak_users=1)
    assert [t["sec"] for t in ticks2] == [5, 6, 7]
    assert all(t["rps"] == 0 for t in ticks2)
    assert ticks2[-1]["total"] == 5


def test_metrics_from_ticks_sums_partial_run():
    """没有原始样本时的部分指标：加权均值、前缀和、诚实的空分位。"""
    ticks = [
        {"sec": 0, "rps": 10, "avg_rt_ms": 20.0, "errors": 1, "users": 1, "total": 10, "error_rate": 10.0},
        {"sec": 1, "rps": 30, "avg_rt_ms": 40.0, "errors": 0, "users": 2, "total": 40, "error_rate": 2.5},
    ]
    m = locust_runner._metrics_from_ticks(
        ticks, users=4, spawn_rate=2, duration_sec=30, engine="locust", note="x"
    )
    assert m["total"] == 40 and m["errors"] == 1
    assert m["tps"] == 20.0
    assert m["avg_rt_ms"] == 35.0, "按请求数加权的均值，与 summarize 的总均值同口径"
    assert m["concurrency"] == 2
    assert m["partial"] is True
    assert m["percentiles"] == [] and m["per_api"] == [], "没有原始样本就如实给空，不许编"
    assert m["timeline"] == [
        {"sec": 0, "rps": 10, "avg_rt_ms": 20.0, "errors": 1, "users": 1},
        {"sec": 1, "rps": 30, "avg_rt_ms": 40.0, "errors": 0, "users": 2},
    ]


def _skip_without_locust():
    if not locust_runner.locust_available():
        pytest.skip("locust 未安装，真子进程协议在这台机器上测不了")


def test_run_with_locust_emits_ticks(echo):
    """真子进程：TICK 逐秒帧 + RESULT 终帧（新协议的最直接取证）。"""
    _skip_without_locust()
    ticks: list[dict] = []
    metrics = locust_runner.run_with_locust(
        _targets(echo), users=2, duration_sec=2, spawn_rate=2, on_tick=ticks.append,
    )
    assert metrics["engine"] == "locust"
    assert metrics["total"] > 0
    assert ticks, "逐秒 tick 一帧都没发，SSE 实时图就没有数据源"
    for t in ticks:
        assert {"sec", "rps", "avg_rt_ms", "errors", "users", "total", "error_rate"} <= set(t)
    assert ticks[-1]["total"] <= metrics["total"], "tick 的累计口径不能超过终态"
    assert metrics["timeline"], "终态 timeline 仍要完整"


def test_run_with_locust_stop_gracefully(echo):
    """stop-file 优雅停止：子进程用已采样本出带完整字段的 metrics，几秒内返回。"""
    _skip_without_locust()
    _Echo.delay = 0.05
    stop = threading.Event()

    def _stop_later():
        time.sleep(2.5)
        stop.set()

    threading.Thread(target=_stop_later, daemon=True).start()
    t0 = time.time()
    metrics = locust_runner.run_with_locust(
        _targets(echo), users=2, duration_sec=20, spawn_rate=2, stop_requested=stop,
    )
    wall = time.time() - t0
    assert wall < 12, f"优雅停止没生效：{wall:.1f}s 才返回（应几秒内收工，不是干等 20s）"
    assert metrics["elapsed_sec"] < 20
    assert metrics["total"] > 0
    # 优雅路径有原始样本：分位/逐接口明细都应该在，而不是退化成 tick 合成的空壳
    assert metrics.get("percentiles"), "优雅停止应保留分位字段（部分样本也算得出）"
