"""性能压测报告（§3.15 · B1）：逐秒时序渲染 + 汇总卡片 + 自包含。

真机门禁 `scripts/e2e_perf_run.py` 走 live 后端 + locust，证「真跑一次能出报告」；
这里只钉纯函数：summarize 的逐秒分桶、perf_report 的 HTML 渲染（图表数量、告警横幅、
诚实退化、自包含无外链）。两边各占一半。
"""
from __future__ import annotations

import os

from app.services import locust_runner, perf_report


# ==================== summarize 的逐秒时序 ====================
def test_summarize_builds_per_second_timeline():
    """带 ts 的样本 + start_ts → 逐秒 RPS/错误/均值分桶正确。"""
    start = 1000.0
    samples = [
        {"rt": 10.0, "ok": True, "ts": start + 0.1},
        {"rt": 20.0, "ok": True, "ts": start + 0.9},
        {"rt": 30.0, "ok": False, "ts": start + 1.2},
        {"rt": 50.0, "ok": True, "ts": start + 2.5},
    ]
    m = locust_runner.summarize(
        samples, elapsed=3.0, users=4, peak_users=4, spawn_rate=2,
        duration_sec=5, engine="httpx", start_ts=start,
    )
    tl = m["timeline"]
    assert [p["sec"] for p in tl] == [0, 1, 2]
    assert tl[0]["rps"] == 2 and tl[0]["errors"] == 0 and tl[0]["avg_rt_ms"] == 15.0
    assert tl[1]["rps"] == 1 and tl[1]["errors"] == 1 and tl[1]["avg_rt_ms"] == 30.0
    assert tl[2]["rps"] == 1 and tl[2]["errors"] == 0
    # users 曲线按加压节奏（spawn_rate=2）：sec0 入场 2、sec1 起到 4，夹在 peak_users=4
    assert [p["users"] for p in tl] == [2, 4, 4]


def test_summarize_timeline_users_clamped_to_peak():
    """加压节奏名义上超过真起来的峰值时，并发曲线夹到 peak（与 concurrency 同口径，不谎报）。"""
    m = locust_runner.summarize(
        [{"rt": 5.0, "ok": True, "ts": 1000.2}],
        elapsed=2.0, users=10, peak_users=3, spawn_rate=5,
        duration_sec=1, engine="httpx", start_ts=1000.0,
    )
    assert all(p["users"] <= 3 for p in m["timeline"])
    assert m["timeline"][0]["users"] == 3  # min(peak=3, 1*spawn=5) = 3


def test_summarize_timeline_empty_without_ts():
    """没传 start_ts（历史调用/无 ts 样本）→ timeline 为空列表，不编假曲线。"""
    m = locust_runner.summarize(
        [{"rt": 10.0, "ok": True}], elapsed=1.0, users=1, peak_users=1,
        spawn_rate=1, duration_sec=1, engine="httpx",
    )
    assert m["timeline"] == []


def test_summarize_builds_percentiles_histogram_per_api():
    """延迟分位（P50/P90/P95/P99）、延迟直方图、逐接口明细都从同一批样本算得出。"""
    samples = []
    for i in range(10):
        rt = (i + 1) * 10.0  # 10,20,...,100（升序，便于手算分位/分桶）
        name = "GET http://h/a" if i % 2 == 0 else "POST http://h/b"
        ok = i != 9  # 最后一个（rt=100，POST）失败
        samples.append({"rt": rt, "ok": ok, "ts": 1000.0 + i * 0.1, "name": name})
    m = locust_runner.summarize(
        samples, elapsed=1.0, users=2, peak_users=2, spawn_rate=1,
        duration_sec=5, engine="httpx", start_ts=1000.0,
    )
    # 分位：n=10，idx=int(n*q)-1 → P50→ordered[4]=50、P90/P95/P99→ordered[8]=90
    assert [p["label"] for p in m["percentiles"]] == ["P50", "P90", "P95", "P99"]
    by = {p["label"]: p["ms"] for p in m["percentiles"]}
    assert by["P50"] == 50.0 and by["P90"] == 90.0
    assert by["P95"] == m["p95_ms"]  # 分位柱与汇总卡片走同一个 _percentile，同数
    # 直方图：12 桶等宽，计数之和 = 有效延迟数；首桶 lo=最小、末桶 hi=最大
    assert sum(b["count"] for b in m["latency_hist"]) == 10
    assert m["latency_hist"][0]["lo"] == 10.0 and m["latency_hist"][-1]["hi"] == 100.0
    # 逐接口：两行，各 5 个；POST 那条 1 个失败 → 20%
    per = {r["name"]: r for r in m["per_api"]}
    assert set(per) == {"GET http://h/a", "POST http://h/b"}
    assert per["GET http://h/a"]["count"] == 5 and per["GET http://h/a"]["error_rate"] == 0
    assert per["POST http://h/b"]["count"] == 5 and per["POST http://h/b"]["errors"] == 1
    assert per["POST http://h/b"]["error_rate"] == 20.0


def test_summarize_per_api_empty_without_names():
    """样本没带 name（历史/无名）→ per_api 为空列表，报告据此跳过明细表。"""
    m = locust_runner.summarize(
        [{"rt": 5.0, "ok": True, "ts": 1000.1}], elapsed=1.0, users=1, peak_users=1,
        spawn_rate=1, duration_sec=1, engine="httpx", start_ts=1000.0,
    )
    assert m["per_api"] == []


# ==================== perf_report HTML 渲染 ====================
def _metrics(**over):
    m = {
        "total": 120, "tps": 24.0, "trans_per_sec": 24.0, "errors": 0, "error_rate": 0,
        "concurrency": 4, "configured_users": 4, "spawn_rate": 2, "ramp_sec": 2.0,
        "ramp_incomplete": False, "elapsed_sec": 5.0, "cpu_used": None, "engine": "locust",
        "avg_rt_ms": 12.5, "p95_ms": 30.0, "min_ms": 3.0, "max_ms": 40.0,
        "timeline": [
            {"sec": 0, "rps": 20, "avg_rt_ms": 10.0, "errors": 0, "users": 2},
            {"sec": 1, "rps": 25, "avg_rt_ms": 12.0, "errors": 0, "users": 4},
            {"sec": 2, "rps": 24, "avg_rt_ms": 13.0, "errors": 0, "users": 4},
        ],
    }
    m.update(over)
    return m


def test_render_has_cards_and_three_charts():
    html = perf_report.render_perf_document(result_id=7, name="登录压测", metrics=_metrics())
    assert "登录压测" in html and "PRISM 性能报告" in html
    # 汇总卡片的关键数字（与前端指标卡同口径，2 位小数）
    assert "24.00" in html  # TPS
    assert "12.50" in html  # 平均响应
    # 三张时序图；错误率 0 时不画错误图
    assert html.count("<svg") == 3
    assert "每秒请求数" in html and "响应时间" in html and "并发用户" in html
    assert "错误数" not in html
    # 自包含：与 native_report 同一条硬约束，一个外链/脚本都不带（离线、可转发）
    low = html.lower()
    assert "http://" not in low and "https://" not in low
    assert "cdn" not in low and "<script" not in low


def test_render_ramp_and_engine_note_banners():
    m = _metrics(ramp_incomplete=True, engine_note="locust 不可用，已降级 httpx：boom")
    html = perf_report.render_perf_document(result_id=1, name="x", metrics=m)
    assert "加压未跑完" in html
    assert "已降级 httpx" in html


def test_render_errors_chart_and_hero_when_failures():
    m = _metrics(errors=5, error_rate=4.17)
    m["timeline"][1]["errors"] = 5
    html = perf_report.render_perf_document(result_id=1, name="x", metrics=m)
    assert "错误数" in html
    assert html.count("<svg") == 4  # 多一张错误图
    assert "4.17%" in html  # 有错误时抬头大数展示错误率


def test_render_empty_timeline_declares_and_skips_charts():
    """历史记录早于逐秒采集：如实标注、跳过时序图，不画一条平的假曲线。"""
    html = perf_report.render_perf_document(result_id=1, name="x", metrics=_metrics(timeline=[]))
    assert "早于逐秒时序采集" in html
    assert "<svg" not in html


def test_render_distribution_charts_and_per_api_table():
    """带 percentiles/latency_hist/per_api 时：多两张分布图 + 逐接口明细表；接口名去 scheme。"""
    m = _metrics(
        percentiles=[
            {"label": "P50", "ms": 10.0}, {"label": "P90", "ms": 25.0},
            {"label": "P95", "ms": 30.0}, {"label": "P99", "ms": 55.5},
        ],
        latency_hist=[
            {"lo": 2.0, "hi": 6.0, "count": 100}, {"lo": 6.0, "hi": 10.0, "count": 20},
        ],
        per_api=[
            {"name": "GET http://127.0.0.1:8975/perf/ping", "count": 80, "avg_rt_ms": 9.1,
             "p95_ms": 20.0, "errors": 0, "error_rate": 0},
            {"name": "POST http://127.0.0.1:8975/perf/echo", "count": 40, "avg_rt_ms": 12.0,
             "p95_ms": 30.0, "errors": 4, "error_rate": 10.0},
        ],
    )
    html = perf_report.render_perf_document(result_id=7, name="登录压测", metrics=m)
    # 3 张时序 + 2 张分布 = 5 张 SVG
    assert html.count("<svg") == 5
    assert "响应时间分位" in html and "延迟分布" in html and "P99" in html
    # 逐接口明细表：表头 + 两个接口（scheme 已被剥掉）
    assert "逐接口明细" in html
    assert "GET 127.0.0.1:8975/perf/ping" in html
    assert "POST 127.0.0.1:8975/perf/echo" in html
    # 自包含：接口名带的是 URL，但 scheme 必须剥掉，整份报告一个 http(s):// 都不许有
    low = html.lower()
    assert "http://" not in low and "https://" not in low


def test_render_omits_distribution_and_table_when_absent():
    """历史记录没有分布/明细字段 → 只画时序图，不画分布图与明细表。"""
    html = perf_report.render_perf_document(result_id=1, name="x", metrics=_metrics())
    assert html.count("<svg") == 3
    assert "响应时间分位" not in html
    assert "延迟分布" not in html
    assert "逐接口明细" not in html


def test_build_writes_file_url_and_purge(tmp_path, monkeypatch):
    monkeypatch.setattr(perf_report, "PERF_ROOT", str(tmp_path))
    url = perf_report.build_perf_report(
        42, "登录压测", _metrics(), {"started": "2026-08-24 10:00:00"}
    )
    assert url == "/perf-reports/result-42/report.html"
    path = perf_report.perf_report_path(42)
    assert os.path.exists(path)
    html = open(path, encoding="utf-8").read()
    assert "开始" in html and "2026-08-24 10:00:00" in html
    # purge 把整个目录清掉（删压测结果时调用，别在磁盘留孤儿报告）
    perf_report.purge_perf_report(42)
    assert not os.path.exists(perf_report.perf_report_dir(42))
