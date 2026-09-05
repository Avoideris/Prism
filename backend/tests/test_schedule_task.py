"""定时任务调度：随机时间计算与多浏览器展开。

锁住的是「写错了不报错、只静默跑偏」的几处：

1. interval 从传进来的 `now` 往后加（语义是「跑完之后隔一段随机时间」）。
2. daily 比的是**基准时刻**而非基准+新抖动——基准 02:00/抖动上限 30 时在 02:13 跑完，
   拿 base+新抖动 去比会得出「今天 02:20 还没到」，于是同一天里放第二炮。
3. `daily_time` 是本地墙上时间、落库是 UTC，所以断言「换回本地就是那个点」，
   硬编码 UTC 小时数会让测试只在 UTC+8 的机器上绿。
4. 展开边界：勾多个各跑一遍带后缀、只勾一个不带后缀、没有 UI 用例时只跑一遍。
5. 脏数据回落而不抛——否则一个任务的坏数据会让整条调度循环停摆。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services.scheduler import (
    apply_outcome, compute_next_run, expand_browsers,
    parse_browsers, parse_daily_time, plan_kwargs,
)


def _utc(h, mi):
    return datetime(2026, 8, 24, h, mi, tzinfo=timezone.utc)


def _local_at(h, mi):
    return datetime.now().astimezone().replace(hour=h, minute=mi, second=0, microsecond=0)


class _Task:
    """ScheduleTask 的最小替身：这些纯函数只读属性，不必造真 ORM 实例。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_interval_adds_random_minutes_to_now():
    now = _utc(10, 0)
    got = compute_next_run(mode="interval", now=now, min_minutes=30, max_minutes=90,
                           randint=lambda lo, hi: 47)
    assert got == now + timedelta(minutes=47)


@pytest.mark.parametrize("min_m,max_m,expected", [
    (30, 60, (30, 60)),
    (0, 10, (1, 10)),     # 0 分钟间隔等于忙等，抬到 1
    (-5, 10, (1, 10)),
    (60, 30, (60, 60)),   # max<min：以 min 为准，否则 randint 收到反向区间会抛 ValueError
])
def test_interval_clamps_the_range_before_randint(min_m, max_m, expected):
    seen = []
    compute_next_run(mode="interval", now=_utc(10, 0), min_minutes=min_m, max_minutes=max_m,
                     randint=lambda lo, hi: seen.append((lo, hi)) or lo)
    assert seen == [expected]


def test_daily_lands_on_the_declared_local_wall_clock_time():
    got = compute_next_run(mode="daily", now=_utc(18, 0), daily_time="02:00",
                           jitter_max_minutes=30, randint=lambda lo, hi: 13)
    local = got.astimezone()
    assert (local.hour, local.minute) == (2, 13)
    # 必须 aware：naive 值会被 UTCDateTime 当成 UTC 吞掉，差出一整个时区。
    assert got.tzinfo is not None


def test_daily_does_not_fire_twice_on_the_same_day():
    """核心回归：02:13 刚跑完，下一次必须是明天，哪怕新抖动算出 02:20。"""
    now_local = _local_at(2, 13)
    got = compute_next_run(mode="daily", now=now_local.astimezone(timezone.utc),
                           daily_time="02:00", jitter_max_minutes=30, randint=lambda lo, hi: 20)
    got_local = got.astimezone()
    assert got_local.date() == (now_local + timedelta(days=1)).date()
    assert (got_local.hour, got_local.minute) == (2, 20)


def test_daily_uses_today_when_the_base_time_has_not_passed():
    now_local = _local_at(1, 0)
    got = compute_next_run(mode="daily", now=now_local.astimezone(timezone.utc),
                           daily_time="02:00", jitter_max_minutes=30, randint=lambda lo, hi: 5)
    got_local = got.astimezone()
    assert got_local.date() == now_local.date()
    assert (got_local.hour, got_local.minute) == (2, 5)


def test_daily_jitter_range_starts_at_zero():
    seen = []
    compute_next_run(mode="daily", now=_utc(18, 0), daily_time="03:30", jitter_max_minutes=45,
                     randint=lambda lo, hi: seen.append((lo, hi)) or 0)
    assert seen == [(0, 45)]


@pytest.mark.parametrize("raw", ["", None, "boom", "25:00", "02:99", "0200", "02:xx", ":"])
def test_parse_daily_time_falls_back_instead_of_raising(raw):
    assert parse_daily_time(raw) == (2, 0)


@pytest.mark.parametrize("raw,expected", [("00:00", (0, 0)), ("23:59", (23, 59)), ("2:5", (2, 5))])
def test_parse_daily_time_accepts_valid_values(raw, expected):
    assert parse_daily_time(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "not json", "{}", '"edge"', "[]", '["nope"]'])
def test_parse_browsers_falls_back_to_headless(raw):
    assert parse_browsers(raw) == ["none"]


def test_parse_browsers_keeps_checkbox_order_and_dedupes():
    # 顺序就是执行顺序，所以不能拿 set 去重。
    assert parse_browsers('["chrome","edge","chrome","none"]') == ["chrome", "edge", "none"]


def test_multiple_browsers_run_once_each_with_a_name_suffix():
    runs = expand_browsers(["edge", "chrome", "none"], has_ui=True)
    assert [r[0] for r in runs] == [" [Edge]", " [Chrome]", " [无头]"]
    assert [(r[1], r[2]) for r in runs] == [(False, "msedge"), (False, "chrome"), (True, None)]


def test_single_browser_gets_no_suffix():
    assert expand_browsers(["edge"], has_ui=True) == [("", False, "msedge")]
    assert expand_browsers(["none"], has_ui=True) == [("", True, None)]


def test_api_only_target_runs_once_no_matter_how_many_browsers():
    runs = expand_browsers(["edge", "chrome", "none"], has_ui=False)
    assert len(runs) == 1 and runs[0][0] == ""


def test_empty_selection_falls_back_to_headless():
    assert expand_browsers([], has_ui=True) == [("", True, None)]


def test_plan_kwargs_targets_a_suite():
    task = _Task(target_type="suite", suite_id=7, case_ids=None, env_id=3)
    assert plan_kwargs(task) == {"suite_id": 7, "env_id": 3}


def test_plan_kwargs_targets_selected_cases():
    task = _Task(target_type="cases", suite_id=None, case_ids="[3, 1, 2]", env_id=None)
    # 顺序原样保留：用例间靠会话变量传值，重排会让 ${token} 在写入前就被读。
    assert plan_kwargs(task) == {"case_ids": [3, 1, 2], "env_id": None}


@pytest.mark.parametrize("raw", [None, "", "boom", "{}"])
def test_plan_kwargs_survives_broken_case_ids(raw):
    task = _Task(target_type="cases", suite_id=None, case_ids=raw, env_id=None)
    assert plan_kwargs(task) == {"case_ids": [], "env_id": None}


def test_outcome_reports_the_worst_status_across_browsers():
    """最后一遍绿不能把前面的红盖掉。"""
    task = _Task(last_status=None, last_record_id=None)
    apply_outcome(task, [{"record_id": 1, "status": "failed"},
                         {"record_id": 2, "status": "passed"}])
    assert task.last_status == "failed"
    assert task.last_record_id == 2


def test_outcome_reports_passed_when_every_browser_passed():
    task = _Task(last_status=None, last_record_id=None)
    apply_outcome(task, [{"record_id": 1, "status": "passed"},
                         {"record_id": 2, "status": "passed"}])
    assert (task.last_status, task.last_record_id) == ("passed", 2)
