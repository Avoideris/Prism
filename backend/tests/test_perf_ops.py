"""性能压测工程化闭环：定时调度 / CI 触发 / SLA 门限 / Dashboard 摘要。

对应 2026-09-08 二轮「对标 BlazeMeter · 工程化」。钉住的点：

* 定时任务的 perf 分支：目标线程组、等跑完、last_status 回写含 SLA 越线判 failed；
* CI Webhook 的 perf 分支：token 鉴权照旧、同步等结果、status 透传当退出码，
  target_type 写错值在创建时就挡住（静默落到用例分支的老坑，schedules.py 同款）；
* SLA 三门限的判定方向：TPS 是下限、P95/错误率是上限，方向搞反整条门禁就废了；
* Dashboard /perf-summary 只回终态行（running 行的 metrics 是空的）。

引擎本体已被 test_perf_runs / test_perf_scenario 覆盖，这里全部用打桩引擎（不真压），
只验证"调度/CI 与引擎的接线"。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.database import Base
from app.models.execution import CiTrigger, PerfResult, PerfThreadGroup, ScheduleTask
from app.models.execution import PerfPlan
from app.models.project import Project
from app.models.testdesign import Api
from app.models.mixins import utcnow
from app.services import perf_runs


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'perf_ops.db').as_posix()}")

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


@pytest_asyncio.fixture(autouse=True)
def _clean_registry():
    perf_runs.reset_for_tests()
    yield


@pytest.fixture()
def fake_engine(monkeypatch):
    """打桩引擎：run_with_locust 立刻回一份 metrics（可由用例改写），不真发压。"""
    state = {"metrics": {"total": 100, "tps": 50.0, "avg_rt_ms": 10.0, "p95_ms": 20.0,
                          "error_rate": 0.0, "engine": "httpx", "timeline": [],
                          "cpu_used": None, "cpu_source": "未配置采集端点"},
             "calls": []}

    # 形参要跟住 perf_httpx._run_load：漏一个就是 TypeError，而调用方把引擎异常
    # 当“降级失败”吐掉，桩根本没被调到——表现成 calls 为空的难查失败。
    def _fake(targets, users, duration, spawn, on_tick=None, stop_requested=None,
              stop_event=None, rps=None, dataset_rows=None, stages=None,
              base_vars=None):
        state["calls"].append({"rps": rps, "users": users, "targets": len(targets),
                               "base_vars": base_vars})
        return dict(state["metrics"])

    monkeypatch.setattr("app.services.locust_runner.locust_available", lambda: False)
    monkeypatch.setattr("app.services.perf_httpx._run_load", _fake)
    monkeypatch.setattr("app.services.perf_runs.collect_cpu", lambda url: None)
    return state


@pytest_asyncio.fixture()
async def seed(maker):
    """一个项目 + 一个接口资产 + 性能计划 + 线程组，返回组 id。"""
    async with maker() as db:
        p = Project(name="perf-ops 项目")
        db.add(p)
        await db.flush()
        api = Api(project_id=p.id, name="回声", method="GET",
                  path="http://127.0.0.1:9/ping")
        db.add(api)
        await db.flush()
        plan = PerfPlan(project_id=p.id, name="计划A")
        db.add(plan)
        await db.flush()
        g = PerfThreadGroup(plan_id=plan.id, name="组A", users=1, spawn_rate=1,
                            duration_sec=1, apis=f"[{api.id}]")
        db.add(g)
        await db.commit()
        await db.refresh(g)
        return g.id


# ==================== 定时调度 perf 分支 ====================

async def test_scheduler_runs_perf_group(maker, seed, fake_engine, monkeypatch):
    """perf 目标的定时任务：跑的是线程组、last_record_id=result_id、last_status=done。"""
    from app.services.scheduler import run_task_once

    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        task = ScheduleTask(
            project_id=1, name="夜间压测", mode="interval", target_type="perf",
            perf_group_id=seed, enabled=1,
        )
        db.add(task)
        await db.commit()

        outs = await run_task_once(db, task)
        assert len(outs) == 1 and outs[0]["status"] == "done"
        assert fake_engine["calls"], "打桩引擎没被调到（perf 分支没接线）"

        # 状态回写在 _tick（apply_outcome），这里显式走一遍对齐真实调用链
        from app.services.scheduler import apply_outcome
        apply_outcome(task, outs)
        assert task.last_status == "done"
        assert task.last_record_id == outs[0]["result_id"], "last_record_id 应记该次压测的 result_id"

        row = await db.get(PerfResult, outs[0]["result_id"])
        assert row.status == "done" and row.metrics is not None


async def test_scheduler_perf_group_missing_lands_error(maker, seed, fake_engine, monkeypatch):
    """线程组被删后再触发：NotFoundError 落到 last_error，不带走调度循环。"""
    from app.core.exceptions import NotFoundError
    from app.services.scheduler import run_task_once

    from datetime import timedelta

    from app.services.scheduler import _tick

    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        task = ScheduleTask(
            project_id=1, name="孤儿压测", mode="interval", target_type="perf",
            perf_group_id=99999, enabled=1,
            # next_run_at 置于过去：_tick 对 None 只排期不执行（首次保护），不会触发
            next_run_at=utcnow() - timedelta(seconds=1),
        )
        db.add(task)
        await db.commit()
        # 走 _tick（真实调用链）：线程组不存在 → LookupError 被 _tick 捕获落 last_error
        await _tick(db)
        await db.refresh(task)
        assert task.last_status == "error"
        assert task.last_error


# ==================== SLA 门限 ====================

async def test_sla_violation_marks_failed(maker, seed, fake_engine, monkeypatch):
    """P95 超上限 → 终态 failed，越线明细进 metrics.sla_violations。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    fake_engine["metrics"]["p95_ms"] = 500.0
    async with maker() as db:
        g = await db.get(PerfThreadGroup, seed)
        g.sla_p95_ms = 200
        await db.commit()

    async with maker() as db:
        out = await perf_runs.run_perf_group_sync(db, seed)
        assert out["status"] == "failed", "P95 超上限必须判 failed（CI 退出码靠它）"
        assert out["metrics"] and any("P95" in v for v in out["metrics"]["sla_violations"])
        async with maker() as db:
            row = await db.get(PerfResult, out["result_id"])
            assert row.status == "failed"
            m = json.loads(row.metrics or "{}")
            assert m.get("sla_violations"), "越线明细必须落进 metrics（通知/报告都读它）"


async def test_sla_tps_is_a_floor_and_error_rate_a_ceiling():
    """判定方向：TPS 低了才违规、错误率高了才违规——方向反了门禁就是纸糊的。"""
    from app.services.perf_runs import _sla_violations

    m = {"tps": 10, "p95_ms": 100, "error_rate": 5.0}
    assert _sla_violations({"tps": 20}, m), "TPS 10 < 门限 20，必须报"
    assert not _sla_violations({"tps": 5}, m), "TPS 10 ≥ 门限 5，达标"
    assert _sla_violations({"error_rate": 1.0}, m), "错误率 5% > 门限 1%，必须报"
    assert not _sla_violations({"error_rate": 10.0}, m)
    assert _sla_violations({"p95_ms": 50}, m)
    assert _sla_violations({}, m) == [], "全空 = 无门槛"


# ==================== CI Webhook perf 分支 ====================

async def test_ci_webhook_perf_target(maker, seed, fake_engine, monkeypatch):
    """CI 触发压测：token 鉴权 → 同步等跑完 → status=done 透传。直接打 ASGI app。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    from httpx import ASGITransport, AsyncClient

    app_module = __import__("app.main", fromlist=["app"])

    async with maker() as db:
        t = CiTrigger(project_id=1, name="流水线压测", token="tok-e2e",
                      target_type="perf", target_id=seed, enabled=1)
        db.add(t)
        await db.commit()

    transport = ASGITransport(app=app_module.app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.post(
            "/api/v1/ci/trigger",
            headers={"X-CI-Token": "tok-e2e"},
            json={},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"]["status"] == "done"
    assert fake_engine["calls"], "perf 分支没被走到"


async def test_ci_rejects_unknown_target_type():
    from app.api.v1.ci import _check_target_type
    from app.core.exceptions import BadRequestError

    with pytest.raises(BadRequestError):
        _check_target_type("bogus"), "写错 target_type 必须在建/改时就挡住"


# ==================== Dashboard 摘要 ====================

async def test_perf_summary_skips_running_rows(maker, seed, fake_engine, monkeypatch):
    monkeypatch.setattr("app.database.async_session_maker", maker)
    from app.api.v1.dashboard import perf_summary

    async with maker() as db:
        await perf_runs.run_perf_group_sync(db, seed)
        # 手工插一条 running 假行（metrics 空）
        db.add(PerfResult(plan_id=1, group_id=seed, status="running", metrics=None))
        await db.commit()

    async with maker() as db:
        resp = await perf_summary(db=db)
    rows = resp["data"]
    assert rows, "终态行应该在摘要里"
    assert all(r["status"] != "running" for r in rows), "running 行不许进摘要（metrics 是空的）"
    assert rows[0]["tps"] == 50.0


@pytest.mark.parametrize("trigger", ["manual", "schedule", "ci"])
async def test_export_zip_shape(maker, seed, fake_engine, monkeypatch, trigger):
    """原始数据导出：zip 内必须有 metrics.json，timeline/per_api 有数据时出 CSV。"""
    import io
    import zipfile

    from types import SimpleNamespace
    from app.api.v1.perf import RunPerfIn, export_result, run_perf

    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        group = await db.get(PerfThreadGroup, seed)
        plan = await db.get(PerfPlan, group.plan_id)
        group.users = 5
        monkeypatch.setattr(perf_runs.settings, "PERF_MAX_USERS", 1)
        await db.commit()
        if trigger == "manual":
            original_start = perf_runs.start_run
            runs = []

            def capture_run(*args, **kwargs):
                run = original_start(*args, **kwargs)
                runs.append(run)
                return run

            monkeypatch.setattr(perf_runs, "start_run", capture_run)
            started = await run_perf(RunPerfIn(group_id=seed), current=SimpleNamespace(id=1), db=db)
            rid = started["data"]["result_id"]
            await runs[0].task
        else:
            rid = (await perf_runs.run_perf_group_sync(db, seed, triggered_by=trigger))["result_id"]
        plan.name = "edited plan"
        group.name = "edited group"
        group.users = 20
        await db.commit()
    async with maker() as db:
        resp = await export_result(rid, db=db)
    assert resp.media_type == "application/zip"

    with zipfile.ZipFile(io.BytesIO(resp.body)) as z:
        names = set(z.namelist())
        assert "metrics.json" in names
        assert "config.json" in names, "压测配置快照必须在导出包里（复现场景不翻库）"
        cfg = json.loads(z.read("config.json"))
        assert cfg["group"] == "组A" and cfg["users"] == 1
        assert cfg["plan"] == "计划A" and cfg["duration_sec"] == 1
        assert cfg["config_source"] == "run_snapshot"
        assert "sla" in cfg
        assert "timeline.csv" in names or "per_api.csv" in names or names == {"metrics.json", "config.json"}
        m = json.loads(z.read("metrics.json"))
        assert m["engine"] == "httpx"


async def test_startup_sweeps_stuck_running_rows(maker, seed, fake_engine, monkeypatch):
    """启动清扫：遗留的 running 行改判 failed + 原因（压测中重启后端的兜底）。"""
    from app.main import _sweep_stuck_perf_runs

    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        # 造两条：一条 running（该被清扫），一条 done（不许动）
        db.add(PerfResult(plan_id=1, group_id=seed, status="running", metrics=None))
        db.add(PerfResult(plan_id=1, group_id=seed, status="done", metrics="{}"))
        await db.commit()

    await _sweep_stuck_perf_runs()

    async with maker() as db:
        from sqlalchemy import select

        rows = (await db.execute(select(PerfResult).order_by(PerfResult.id))).scalars().all()
        stuck = next(r for r in rows if r.status in ("running", "failed"))
        assert stuck.status == "failed", "遗留 running 行必须被改判"
        assert "重启" in (stuck.error or ""), "失败原因要写明是进程重启"
        done_row = next(r for r in rows if r.id != stuck.id)
        assert done_row.status == "done", "终态行不许被清扫碰"


async def test_group_get_update_roundtrip(maker, seed, fake_engine, monkeypatch):
    """线程组 GET 单组 + PUT 编辑：stages/rps/权重往返不丢。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    from app.api.v1.perf import get_group, update_group
    from app.api.v1.perf import GroupUpdate

    async with maker() as db:
        st, body = None, None
        resp = await get_group(1, seed, db=db)
        assert resp["data"]["users"] == 1

        upd = await update_group(
            1, seed,
            GroupUpdate(
                name="改过的组", users=8, spawn_rate=2, duration_sec=15,
                stages=[{"users": 5, "ramp_sec": 2, "hold_sec": 10},
                        {"users": 20, "ramp_sec": 5, "hold_sec": 30}],
                rps=99,
            ),
            db=db,
        )
        data = upd["data"]
        assert data["name"] == "改过的组"
        assert data["stages"] == [
            {"users": 5, "ramp_sec": 2, "hold_sec": 10},
            {"users": 20, "ramp_sec": 5, "hold_sec": 30},
        ]
        assert data["rps"] == 99

    # 打桩引擎确认 PUT 后真按新阶梯跑（exec_stages 透传）
    async with maker() as db:
        out = await perf_runs.run_perf_group_sync(db, seed)
        assert fake_engine["calls"][-1]["rps"] == 99

    async with maker() as db:
        row = await db.get(PerfThreadGroup, seed)
        assert json.loads(row.stages)[1]["users"] == 20


async def test_delete_report_and_requests_hard_delete(maker, seed, fake_engine, monkeypatch, tmp_path):
    """删除报告 = 真删磁盘目录；删除请求历史 = 真删 metrics 里的明细键；彻底删除 = 连行都删。"""
    monkeypatch.setattr("app.database.async_session_maker", maker)
    import app.services.perf_report as pr

    async with maker() as db:
        out = await perf_runs.run_perf_group_sync(db, seed)
        rid = out["result_id"]

    # 报告文件真落一个；PERF_ROOT patch 成 tmp_path 的**绝对路径**——
    # perf_report_dir 用 os.path.abspath(os.path.join(PERF_ROOT, ...))，
    # 相对路径会落在 cwd（backend/）下，purge 删的就是另一个目录（真机取证）。
    from app.services.perf_report import PERF_ROOT
    import os as _os

    report_root = _os.path.abspath(_os.path.join(str(tmp_path), "reports_output", "perf", f"result-{rid}"))
    _os.makedirs(report_root, exist_ok=True)
    with open(_os.path.join(report_root, "report.html"), "w", encoding="utf-8") as f:
        f.write("<html></html>")
    monkeypatch.setattr(pr, "PERF_ROOT", _os.path.join(str(tmp_path), "reports_output", "perf"))

    from app.api.v1.perf import delete_result_report, delete_result_requests, delete_result_all

    async with maker() as db:
        resp = await delete_result_report(rid, db=db)
        assert resp["message"].startswith("报告已删除")
        assert not _os.path.exists(report_root), f"报告目录必须真删：{report_root}"

    async with maker() as db:
        resp = await delete_result_requests(rid, db=db)
        async with maker() as db:
            row = await db.get(PerfResult, rid)
            m = json.loads(row.metrics or "{}")
            assert "request_samples" not in m, "请求历史必须从 metrics 里真删"
            assert m.get("tps") is not None or m.get("total") is not None, "聚合指标保留"

    async with maker() as db:
        resp = await delete_result_all(rid, db=db)
        async with maker() as db:
            assert await db.get(PerfResult, rid) is None, "彻底删除 = 行真删"
