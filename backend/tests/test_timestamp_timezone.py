"""时间戳的时区语义（用户报障：Skills 产物库「生成时间」显示的不是当前时间）。

真因链条：SQLite 的 `CURRENT_TIMESTAMP` 返回 **UTC**，而 SQLite / MySQL 的 DATETIME 列
都不存时区，SQLAlchemy 读出来是 naive datetime，`isoformat()` 到前端就是
`2026-08-19T02:26:37`（没有偏移量）。JS 的 `new Date()` 按 ECMA-262 规范把**不带偏移量**
的串当**本地时间**解析——东八区下整整差 8 小时，「生成时间」显示成 8 小时前。

所以这里锁三件事：
1. 出库的 `created_at` / `updated_at` **必带 tzinfo**（前端才拿得到偏移量）。
2. 值本身是 UTC，且与本机"现在"之差在秒级（不是差 8 小时的那种"看着像对的"）。
3. 写入侧的时间戳由 Python 产（不靠 `func.now()`）——MySQL 的 `NOW()` 是会话本地时间，
   靠数据库生成会让开发库与生产库写进相差 8 小时的值。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from datetime import time as _dt_time

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.ai import ChatSession
from app.models.execution import ExecutionRecord
from app.models.mixins import utcnow
from app.models.project import Project


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


def test_utcnow_is_aware_utc() -> None:
    now = utcnow()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


@pytest.mark.asyncio
async def test_created_at_round_trips_with_timezone(session) -> None:
    p = Project(name="时区项目")
    session.add(p)
    await session.commit()
    session.expunge_all()

    got = await session.get(Project, p.id)
    # 1) 带时区：naive 值 isoformat() 后前端会当本地时间解析，差 8 小时
    assert got.created_at.tzinfo is not None
    assert "+" in got.created_at.isoformat() or got.created_at.isoformat().endswith("Z")
    # 2) 是"现在"：差 8 小时的那种错误值过不了这条
    assert abs((datetime.now(timezone.utc) - got.created_at).total_seconds()) < 120
    assert abs((datetime.now(timezone.utc) - got.updated_at).total_seconds()) < 120


@pytest.mark.asyncio
async def test_stored_value_is_utc_not_local(session) -> None:
    """库里存的必须是 UTC 裸值——本机是东八区时，它应当与本地墙上时间差 8 小时。

    这条在 UTC 机器上退化成恒等式（差 0），仍然有意义：它锁的是"存的是 UTC"，
    在东八区开发机上是真判据。
    """
    p = Project(name="裸值项目")
    session.add(p)
    await session.commit()

    raw = (
        await session.execute(text("SELECT created_at FROM projects WHERE id = :i"), {"i": p.id})
    ).scalar_one()
    stored = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
    assert stored.tzinfo is None, "裸值不该带偏移量（DATETIME 列存不了时区）"
    drift = abs((datetime.now(timezone.utc).replace(tzinfo=None) - stored).total_seconds())
    assert drift < 120, f"库里存的不是 UTC：与 UTC 现在差 {drift:.0f}s"


@pytest.mark.asyncio
async def test_aware_value_written_by_app_reads_back_as_utc(session) -> None:
    """应用侧显式写入的带时区时间（会话生成起点）出库仍是 UTC。

    `generation_started_at` 曾经就是这条链的受害者：写进去是 aware UTC，
    出库变 naive，前端拿它算"已经跑了多少秒"→「处理中 · 28802s」。
    """
    started = datetime.now(timezone.utc)
    s = ChatSession(title="会话", generation_status="processing", generation_started_at=started)
    session.add(s)
    await session.commit()
    session.expunge_all()

    got = await session.get(ChatSession, s.id)
    assert got.generation_started_at.tzinfo is not None
    assert abs((got.generation_started_at - started).total_seconds()) < 1
    # 直接相减不该 TypeError（naive/aware 混算会炸）
    assert (datetime.now(timezone.utc) - got.generation_started_at).total_seconds() >= 0


@pytest.mark.asyncio
async def test_east8_written_value_normalized_to_utc(session) -> None:
    """带非 UTC 偏移量的写入要归一到 UTC，不能把 +08:00 的墙上时间当 UTC 存。"""
    east8 = timezone(timedelta(hours=8))
    started = datetime(2026, 8, 19, 10, 37, 39, tzinfo=east8)
    s = ChatSession(title="东八区", generation_started_at=started)
    session.add(s)
    await session.commit()
    session.expunge_all()

    got = await session.get(ChatSession, s.id)
    assert got.generation_started_at == started  # 同一时刻
    assert got.generation_started_at.hour == 2  # 但存/读的是 UTC 的 02:37


@pytest.mark.asyncio
async def test_exec_trend_buckets_by_local_calendar_day(session) -> None:
    """执行趋势按**本地日历天**分桶：凌晨 0~8 点（东八区）的执行不能算到前一天。

    原实现用 `func.date(created_at)` 在 SQL 里取日期部分，取的是 UTC 的日期，
    再拿 Python 的本地 `today` 去对——中国区凌晨跑的批次会落到前一天的柱子上，
    第二天在趋势图上凭空消失（而"今天"那根柱子是 0）。
    """
    from app.api.v1.dashboard import exec_trend

    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo
    # 今天本地 00:30：东八区下它的 UTC 日期是**昨天**
    local_0030 = datetime.combine(local_now.date(), _dt_time(0, 30), tzinfo=tz)
    session.add(
        ExecutionRecord(
            project_id=1,
            name="凌晨批次",
            target_id=1,
            status="passed",
            total=1,
            passed=1,
            created_at=local_0030,
        )
    )
    await session.commit()

    data = (await exec_trend(days=7, _=None, db=session))["data"]
    assert len(data) == 7
    today_label = f"{local_now.month:02d}-{local_now.day:02d}"
    assert data[-1]["date"] == today_label, "最后一根柱子应当是今天（本地日期）"
    assert data[-1]["执行量"] == 1, "本地 00:30 的执行应当算在今天，而不是漂到昨天"
    assert data[-1]["通过率"] == 100.0
    assert sum(d["执行量"] for d in data[:-1]) == 0, "不该在其它天重复计数"
