"""站内通知（铃铛收件箱）测试。

锁住四件容易悄悄退化的事：

1. **收件人解析**：有归属人只给他；没有归属人（CI/定时触发、历史无主会话）广播给
   所有**启用**账号——停用账号不该有收件箱，CI 失败也不该谁都收不到。
2. **合并语义**：AI 成功通知按 `(user_id, category, level, source_id)` 就地顶替，
   所以一个会话在铃铛里最多占一行；失败每次独立成条，且**不会被成功通知盖掉**
   （合并键带 level 就是为了这个）。
3. **通知失败绝不反噬调用方**：`push_notification` 自己开事务、永不抛异常。
   它的调用点是 `exec_engine.finalize`（正在回写执行状态）和 `ai.py` 的终态族
   （整段 except: rollback 兜底），一旦同事务，通知写挂就会把终态一起回滚，
   会话从此永久停在 processing。这条是本文件最重要的断言。
4. **接线**：`finalize`/`run_execution` 收 user_id，手动执行传了、CI 刻意没传。
6. **源已删除**：通知是流水账、刻意不随记录一起删，所以"还能不能点"要在**读的时候**
   判——记录被删、乃至 SQLite 把 id 让给新记录，都得判成"源已没了"（否则点开的是别人）。
   `source_id is None`（从来没有源）不算"已删除"。
5. **全部已读**：只动自己名下的未读行——这是唯一一个不带 id 的写端点，漏掉
   `user_id` 就成了「一键把全站通知标已读」；已读行的首读时刻不许被盖。
"""
from __future__ import annotations

import inspect
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models.ai import ChatSession
from app.models.execution import ExecutionRecord
from app.models.mixins import utcnow
from app.models.notification import (
    CATEGORY_AI_CHAT,
    CATEGORY_EXECUTION,
    LEVEL_FAILURE,
    LEVEL_SUCCESS,
    Notification,
)
from app.models.system import User
from app.services import inbox
from app.services.inbox import (
    push_notification,
    resolve_dead_sources,
    resolve_recipients,
)
from app.services.notify import build_exec_inapp, build_exec_message


@pytest_asyncio.fixture
async def maker(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'inbox.db').as_posix()}"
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


@pytest_asyncio.fixture
async def users(maker, monkeypatch):
    """两个启用账号 + 一个停用账号；并把全局 session 工厂指到测试库。

    指全局是必须的：push_notification 刻意不接调用方 session，自己
    `from app.database import async_session_maker`（函数体内 import，正为了可替换）。
    """
    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as db:
        alice = User(username="alice", email="a@example.com", hashed_password="x")
        bob = User(username="bob", email="b@example.com", hashed_password="x")
        gone = User(
            username="gone",
            email="g@example.com",
            hashed_password="x",
            is_active=False,
        )
        db.add_all([alice, bob, gone])
        await db.flush()
        ids = {"alice": alice.id, "bob": bob.id, "gone": gone.id}
        await db.commit()
    return ids


async def _rows(maker, user_id: int | None = None) -> list[Notification]:
    async with maker() as db:
        stmt = select(Notification).order_by(Notification.id)
        if user_id is not None:
            stmt = stmt.where(Notification.user_id == user_id)
        return list((await db.execute(stmt)).scalars().all())


async def _count(maker) -> int:
    async with maker() as db:
        return await db.scalar(select(func.count(Notification.id))) or 0


# ==================== 1. 收件人解析 ====================
async def test_recipients_named_user_only(maker, users):
    """有归属人：只给他，不广播。"""
    async with maker() as db:
        assert await resolve_recipients(db, users["alice"]) == [users["alice"]]


async def test_recipients_none_broadcasts_to_active_only(maker, users):
    """无归属人（CI/定时/历史无主会话）：广播给所有**启用**账号，停用的不收。"""
    async with maker() as db:
        got = set(await resolve_recipients(db, None))
    assert got == {users["alice"], users["bob"]}, f"广播范围不对: {got}"
    assert users["gone"] not in got, "停用账号收到了通知"


async def test_broadcast_writes_one_row_per_recipient(maker, users):
    """扇出模型：广播一条 = 每个收件人各一行，已读状态因此天然互不影响。"""
    await push_notification(
        user_id=None,
        category=CATEGORY_EXECUTION,
        level=LEVEL_FAILURE,
        title="❌ CI 执行失败",
        body="共 3 例 · 失败 1",
        source_id=42,
    )
    rows = await _rows(maker)
    assert len(rows) == 2, f"广播行数不对: {[(r.user_id, r.title) for r in rows]}"
    assert {r.user_id for r in rows} == {users["alice"], users["bob"]}
    assert all(r.read_at is None for r in rows), "新通知不该是已读"


# ==================== 2. 合并语义 ====================
async def _push_ai(user_id: int, session_id: int, level: str, title: str):
    await push_notification(
        user_id=user_id,
        category=CATEGORY_AI_CHAT,
        level=level,
        title=title,
        body=title,
        source_id=session_id,
        merge=level == LEVEL_SUCCESS,
    )


async def test_ai_success_merges_into_one_row(maker, users):
    """同一会话连推两条成功 → 仍只有一行，正文顶到最新。"""
    uid = users["alice"]
    await _push_ai(uid, 7, LEVEL_SUCCESS, "第一轮")
    await _push_ai(uid, 7, LEVEL_SUCCESS, "第二轮")

    rows = await _rows(maker, uid)
    assert len(rows) == 1, f"成功通知没合并: {[r.title for r in rows]}"
    assert rows[0].title == "第二轮", "合并后没顶到最新内容"


async def test_merge_resets_read_state(maker, users):
    """已读的条目被合并顶替后退回未读——有新进展就该重新提示。"""
    uid = users["alice"]
    await _push_ai(uid, 7, LEVEL_SUCCESS, "第一轮")
    first = (await _rows(maker, uid))[0]

    async with maker() as db:
        n = await db.get(Notification, first.id)
        n.read_at = inbox.utcnow()
        await db.commit()

    await _push_ai(uid, 7, LEVEL_SUCCESS, "第二轮")
    rows = await _rows(maker, uid)
    assert len(rows) == 1
    assert rows[0].read_at is None, "合并后仍是已读，新一轮结果不会被提示"
    assert rows[0].created_at >= first.created_at, "没顶到列表最前"


async def test_failure_never_merged_and_never_clobbered(maker, users):
    """失败逐条成条，且成功通知不得盖掉同会话的失败条目（合并键带 level）。"""
    uid = users["alice"]
    await _push_ai(uid, 7, LEVEL_SUCCESS, "成功一")
    await _push_ai(uid, 7, LEVEL_FAILURE, "失败一")
    await _push_ai(uid, 7, LEVEL_FAILURE, "失败二")
    await _push_ai(uid, 7, LEVEL_SUCCESS, "成功二")

    rows = await _rows(maker, uid)
    titles = [r.title for r in rows]
    assert len(rows) == 3, f"期望 1 条成功 + 2 条失败，实得: {titles}"
    assert sorted(titles) == ["失败一", "失败二", "成功二"], titles


async def test_different_sessions_do_not_merge(maker, users):
    """不同会话各占一行——合并只在同一个 source_id 内发生。"""
    uid = users["alice"]
    await _push_ai(uid, 7, LEVEL_SUCCESS, "会话 7")
    await _push_ai(uid, 8, LEVEL_SUCCESS, "会话 8")
    assert len(await _rows(maker, uid)) == 2


async def test_merge_skipped_when_source_id_missing(maker, users):
    """source_id 为空时不合并：`source_id IS NULL` 会匹配上所有无源条目，那是错的。"""
    for i in range(3):
        await push_notification(
            user_id=users["alice"],
            category=CATEGORY_AI_CHAT,
            level=LEVEL_SUCCESS,
            title=f"无源 {i}",
            source_id=None,
            merge=True,
        )
    assert len(await _rows(maker, users["alice"])) == 3


# ==================== 3. 保留裁剪 ====================
async def test_retention_caps_rows_per_user(maker, users, monkeypatch):
    """超出上限后从最旧的开始裁，且裁的是**本人**的行。"""
    monkeypatch.setattr(inbox, "RETENTION_PER_USER", 5)
    uid, other = users["alice"], users["bob"]

    await push_notification(
        user_id=other, category=CATEGORY_EXECUTION, level=LEVEL_SUCCESS, title="别人的"
    )
    for i in range(8):
        await push_notification(
            user_id=uid,
            category=CATEGORY_EXECUTION,
            level=LEVEL_SUCCESS,
            title=f"第 {i} 条",
            source_id=i,
        )

    mine = await _rows(maker, uid)
    assert len(mine) == 5, f"没裁到上限: {[r.title for r in mine]}"
    assert [r.title for r in mine] == [f"第 {i} 条" for i in range(3, 8)], "裁错了方向（应删最旧）"
    assert len(await _rows(maker, other)) == 1, "裁剪波及了别人的通知"


def test_retention_constant_is_sane():
    """上限本身也锁一下，免得被改成 0 或 1 之后上面那条测试照样过。

    10 是业务定的数（"铃铛最多保存显示十条"），且必须和
    `api/v1/notifications.list_notifications` 的 limit 默认值是同一个数——
    那边直接引用本常量，所以这一条也就顺带锁住了"保存几条=展示几条"。
    """
    assert inbox.RETENTION_PER_USER == 10


def test_list_endpoint_default_limit_equals_retention():
    """端点的 limit 默认值必须**就是**保留上限，不许各写一个字面量。

    两个数分家时症状很隐蔽：列表取 M 条、库里留 N 条（M<N），而未读数数的是全部未读，
    角标于是能大于列表条数——点开看到 10 条、角标写 27。按签名默认值取，
    改成写死 30 这条会红。
    """
    from app.api.v1.notifications import list_notifications

    default = inspect.signature(list_notifications).parameters["limit"].default
    assert default == inbox.RETENTION_PER_USER


async def test_enforce_retention_trims_legacy_backlog(maker, users, monkeypatch):
    """上限调小后，启动清理要把**每个人**的历史超额行裁掉；没超额的人一行不动。

    这条覆盖的是 push 路径够不到的那半边：`_trim_retention` 只在有新通知进来时才跑，
    收不到新通知的账号会一直挂着旧行。
    """
    uid, other = users["alice"], users["bob"]
    # 先按大上限攒够 8 条（此时不该被裁），再把上限降到 3 模拟"业务把数字改小了"
    monkeypatch.setattr(inbox, "RETENTION_PER_USER", 50)
    for i in range(8):
        await push_notification(
            user_id=uid, category=CATEGORY_EXECUTION, level=LEVEL_SUCCESS,
            title=f"旧 {i}", source_id=i,
        )
    await push_notification(
        user_id=other, category=CATEGORY_EXECUTION, level=LEVEL_SUCCESS, title="别人的一条"
    )
    assert len(await _rows(maker, uid)) == 8

    monkeypatch.setattr(inbox, "RETENTION_PER_USER", 3)
    removed = await inbox.enforce_retention_all_users()
    assert removed == 5, f"返回的删除条数不对: {removed}"
    mine = await _rows(maker, uid)
    assert [r.title for r in mine] == ["旧 5", "旧 6", "旧 7"], "裁错了方向（应删最旧）"
    assert len(await _rows(maker, other)) == 1, "没超额的账号被波及"

    # 幂等：再跑一次什么都不该删（启动清理每次进程起来都会跑）
    assert await inbox.enforce_retention_all_users() == 0
    assert len(await _rows(maker, uid)) == 3


# ==================== 4. 通知失败不反噬调用方 ====================
async def test_push_swallows_all_errors(maker, users, monkeypatch):
    """连库都开不出来时也只能静静失败——绝不把异常抛回执行/生成的关键路径。"""

    def _boom(*_a, **_kw):
        raise RuntimeError("库炸了")

    monkeypatch.setattr("app.database.async_session_maker", _boom)
    with pytest.raises(RuntimeError):
        _boom()  # 先证明这个替身真的会炸，否则下面等于没测

    await push_notification(  # 不得抛
        user_id=users["alice"],
        category=CATEGORY_EXECUTION,
        level=LEVEL_SUCCESS,
        title="没人收得到",
    )


async def test_push_failure_does_not_poison_caller_transaction(maker, users):
    """通知写挂时，调用方**未提交**的事务必须照样能提交。

    这条锁的是整个设计前提：`ai.py` 的终态写入是"会话不永久卡 processing"的唯一保障，
    若通知与它同事务，一次通知失败就会把终态一起回滚掉。push 自己开事务 →
    结构上不可能。
    """
    async with maker() as db:
        session = ChatSession(title="正在收口的会话", user_id=users["alice"])
        db.add(session)
        await db.flush()
        session.generation_status = "completed"  # 模拟刚写下的终态，尚未 commit

        # 用一个必定失败的通知（title 传 None → push 内部 title[:255] 直接炸）
        await push_notification(
            user_id=users["alice"],
            category=CATEGORY_AI_CHAT,
            level=LEVEL_SUCCESS,
            title=None,  # type: ignore[arg-type]
            source_id=session.id,
        )

        await db.commit()  # 终态必须落得下去
        sid = session.id

    async with maker() as db:
        again = await db.get(ChatSession, sid)
        assert again is not None, "调用方的写入被通知失败带走了"
        assert again.generation_status == "completed", "终态被通知失败回滚了"
    assert await _count(maker) == 0, "违反约束的通知竟然写进去了"


# ==================== 5. AI 终态 → 通知的映射 ====================
@pytest.mark.parametrize(
    "status,expect_level,expect_merge",
    [("completed", LEVEL_SUCCESS, True), ("failed", LEVEL_FAILURE, False)],
)
async def test_notify_generation_maps_terminal_status(
    monkeypatch, status, expect_level, expect_merge
):
    """completed → 成功且合并；failed → 失败且逐条。"""
    import app.api.v1.ai as ai

    seen: list[dict] = []

    async def _spy(**kw):
        seen.append(kw)

    # push_notification 与 _notify_generation 在 AI 模块拆分后落在 generation_state 里，
    # 打桩要打到符号真正被查找的那个模块（facade _shared 只做再导出、不持有它）。
    monkeypatch.setattr("app.api.v1.ai.generation_state.push_notification", _spy)
    await ai._notify_generation(
        ChatSession(id=3, title="某会话", user_id=9), status, "原因"
    )

    assert len(seen) == 1, f"{status} 没发通知"
    assert seen[0]["level"] == expect_level
    assert seen[0]["merge"] is expect_merge
    assert seen[0]["category"] == CATEGORY_AI_CHAT
    assert seen[0]["source_id"] == 3
    assert seen[0]["user_id"] == 9


@pytest.mark.parametrize("status", ["aborted", "idle", "processing"])
async def test_notify_generation_ignores_non_events(monkeypatch, status):
    """aborted 是用户自己按的停止、idle 是手动解除、processing 是开始——都不是事件。"""
    import app.api.v1.ai as ai

    seen: list[dict] = []

    async def _spy(**kw):
        seen.append(kw)

    monkeypatch.setattr("app.api.v1.ai.generation_state.push_notification", _spy)
    await ai._notify_generation(ChatSession(id=3, title="某会话", user_id=9), status)
    assert seen == [], f"{status} 不该进铃铛"


# ==================== 6. 接线与文案 ====================
def test_exec_engine_accepts_user_id():
    """finalize / run_execution 必须收 user_id，否则通知没有归属人可言。"""
    from app.services import exec_engine

    for fn in (exec_engine.finalize, exec_engine.run_execution):
        assert "user_id" in inspect.signature(fn).parameters, f"{fn.__name__} 少了 user_id"


async def test_finalize_notification_lands_without_caller_commit(maker, users, tmp_path, monkeypatch):
    """`finalize` 走完就该有通知行，**即使调用方从没 commit**。

    这条是回归测试，锁的是本轮实测丢过 4 条通知的真 Bug：
    `finalize` 原本只 `flush()`，把提交留给请求收尾的 `get_db()`。而
    `push_notification` 必须自己开连接（否则通知写挂会把执行状态一起回滚），
    SQLite 又只容一个写者——于是那条 INSERT 干等到 busy_timeout（15s）后静默失败，
    执行跑完铃铛里一条都没有。修法是 `finalize` 就地 commit 之后再通知。

    所以这里**刻意不 commit** 外层 session：删掉那句 commit，本测试就会挂
    （在 busy_timeout 之后）。

    `chdir(tmp_path)` 不是摆设：`finalize` 顺手写 HTML 兜底报告，路径是**相对**的
    （`reports_output/html/record-N`），而 pytest 的 cwd 就是 `backend/`——不改目录，
    跑一次测试就在真报告目录里留下一个 `record-1`，而库里并没有这条执行记录。
    那正是「无主报告目录」的来源之一（`scripts/purge_project_orphans.py` 会把它当垃圾扫掉）。
    """
    monkeypatch.chdir(tmp_path)
    from app.services.exec_engine import ExecPlan, create_record, finalize

    monkey_plan = ExecPlan(
        project_id=1, cases=[], case_map={}, target_type="case", target_id=1
    )
    out = {
        "passed": 2,
        "failed": 1,
        "skipped": 0,
        "duration_ms": 1234,
        "results": [],
        "engine": "pytest",
    }

    async with maker() as db:
        record = await create_record(
            db, monkey_plan, name="回归：不提交也要有通知", triggered_by="manual"
        )
        await finalize(
            db, record, monkey_plan, out, publish_sse=False, user_id=users["alice"]
        )
        # 注意：这里没有 db.commit()

    rows = await _rows(maker, users["alice"])
    assert len(rows) == 1, "finalize 之后没有站内通知——push 又被写锁挡住了"
    assert rows[0].level == LEVEL_FAILURE, "out['failed'] 非 0 却报成了成功"
    assert rows[0].source_id == record.id
    assert rows[0].category == CATEGORY_EXECUTION


def test_manual_run_attributes_to_current_user_and_ci_broadcasts():
    """手动执行必须传 user_id；CI **刻意不传**（token 鉴权、没有 user 对象）→ 广播。"""
    import app.api.v1.ci as ci
    import app.api.v1.execution as execution

    manual_src = inspect.getsource(execution.run_tests)
    assert "user_id=current.id" in manual_src, "手动执行没把触发人传给通知"

    ci_src = inspect.getsource(ci.webhook_trigger)
    assert "user_id=" not in ci_src, "CI 传了 user_id —— 它没有 user 对象，只能广播"


def test_inapp_wording_matches_execution_outcome():
    """站内文案要能一眼看出通过/失败，并带上与站外一致的字段口径。"""
    record = ExecutionRecord(
        name="回归套件",
        status="failed",
        total=10,
        passed=7,
        failed=2,
        skipped=1,
        duration_ms=3456,
        triggered_by="manual",
    )
    title, body = build_exec_inapp(record)
    assert title.startswith("❌") and "失败" in title and "回归套件" in title
    for fragment in ("共 10 例", "通过 7", "失败 2", "跳过 1", "70.0%", "3456 ms"):
        assert fragment in body, f"站内正文缺 {fragment}: {body}"

    record.status = "passed"
    record.failed = 0
    title, _ = build_exec_inapp(record)
    assert title.startswith("✅") and "通过" in title


def test_trigger_wording_is_chinese_in_both_messages():
    """两份文案里的「触发方式」都得是中文——枚举原值不许直接插进中文句子。

    站外（邮件/机器人）与站内（铃铛）是两个函数、两处插值，漏一处就只有那一处露英文；
    所以两边一起断言。`triggered_by` 存 `manual`/`ci`/`schedule` 是入库口径，改的是展示。
    """
    record = ExecutionRecord(
        name="回归套件",
        status="passed",
        total=1,
        passed=1,
        failed=0,
        skipped=0,
        duration_ms=10,
        triggered_by="manual",
    )
    for raw, zh in (("manual", "手动"), ("schedule", "定时")):
        record.triggered_by = raw
        out = build_exec_message(record)
        _, body = build_exec_inapp(record)
        assert f"触发方式：{zh}" in out, f"站外文案没译：{out}"
        assert f"触发方式 {zh}" in body, f"站内文案没译：{body}"
        assert raw not in out and raw not in body, f"枚举原值漏出来了：{out} / {body}"

    # 认不出的值原样透出（不是「未知」也不是空）——界面上露出来才有人来补一行
    record.triggered_by = "webhook_v2"
    assert "触发方式：webhook_v2" in build_exec_message(record)


@pytest.mark.parametrize(
    ("status", "zh"),
    [("passed", "通过"), ("failed", "失败"), ("error", "错误")],
)
def test_status_wording_is_chinese_in_both_messages(status, zh):
    """「状态」同样不许露枚举原值，且站内标题要跟着状态走（不是通过/失败二分）。

    原先站内标题写死 `'通过' if status == 'passed' else '失败'`，把 error 也说成「失败」
    —— 而同一行的图标已经是 ⚠️ 而非 ❌，标题和图标自己打架。
    """
    record = ExecutionRecord(
        name="回归套件",
        status=status,
        total=1,
        passed=1 if status == "passed" else 0,
        failed=1 if status == "failed" else 0,
        skipped=0,
        duration_ms=10,
        triggered_by="ci",
    )
    out = build_exec_message(record)
    title, _ = build_exec_inapp(record)
    assert f"状态：{zh}" in out, f"站外文案没译：{out}"
    assert status not in out, f"枚举原值漏出来了：{out}"
    assert f"执行{zh}" in title, f"站内标题没跟着状态走：{title}"
    expected_emoji = {"passed": "✅", "failed": "❌", "error": "⚠️"}[status]
    assert title.startswith(expected_emoji), f"图标与状态不匹配：{title}"


# ==================== 7. 全部已读 ====================
async def _seed(maker, user_id: int, *, read: bool = False, n: int = 1) -> None:
    """直接建行，不走 push_notification——这一节测的是读端点，不是投递。"""
    async with maker() as db:
        for i in range(n):
            db.add(
                Notification(
                    user_id=user_id,
                    category=CATEGORY_EXECUTION,
                    level=LEVEL_SUCCESS,
                    title=f"第 {i} 条",
                    source_id=i,
                    read_at=utcnow() if read else None,
                )
            )
        await db.commit()


async def _read_all(maker, user_id: int) -> int:
    """直接调路由函数（本仓没有 ASGI 测试客户端，路由都是直调）。"""
    from app.api.v1.notifications import mark_all_read

    async with maker() as db:
        result = await mark_all_read(current=User(id=user_id), db=db)
        await db.commit()
    return result["data"]["updated"]


async def test_read_all_marks_every_unread_row(maker, users):
    await _seed(maker, users["alice"], n=3)
    assert await _read_all(maker, users["alice"]) == 3
    rows = await _rows(maker, users["alice"])
    assert all(r.read_at is not None for r in rows), "还有没标上的"


async def test_read_all_never_touches_other_users(maker, users):
    """唯一一个不带 id 的写端点。漏了 user_id 就成了「一键把全站通知标已读」。"""
    await _seed(maker, users["alice"], n=2)
    await _seed(maker, users["bob"], n=2)

    assert await _read_all(maker, users["alice"]) == 2, "只该标自己的那 2 条"
    assert all(r.read_at is not None for r in await _rows(maker, users["alice"]))
    assert all(
        r.read_at is None for r in await _rows(maker, users["bob"])
    ), "把别人的通知也标已读了"


async def test_read_all_keeps_first_read_time_and_is_idempotent(maker, users):
    """已读行不该被重新盖时间戳（保留首次读的时刻，与单条标已读同一语义）。

    顺带锁住幂等：第二次调用返 0 —— 前端据此不弹"标记失败"，也不会误报改了多少条。
    """
    await _seed(maker, users["alice"], read=True, n=1)
    await _seed(maker, users["alice"], n=1)
    already = [r for r in await _rows(maker, users["alice"]) if r.read_at is not None]
    stamp = already[0].read_at

    assert await _read_all(maker, users["alice"]) == 1, "只有那 1 条未读该被改"
    rows = await _rows(maker, users["alice"])
    assert rows[0].read_at == stamp, "已读行的首读时刻被覆盖了"
    assert await _read_all(maker, users["alice"]) == 0, "全读之后再调该返 0"


async def test_read_all_on_empty_inbox_returns_zero(maker, users):
    """一条通知都没有时也不能炸（新账号第一次点开铃铛就是这种情况）。"""
    assert await _read_all(maker, users["alice"]) == 0


def test_read_all_route_does_not_collide_with_single_read():
    """两条 POST 路由的段数不同，`read-all` 不会被当成 notification_id 解析。"""
    from app.api.v1.notifications import router

    paths = {r.path for r in router.routes}
    assert "/notifications/read-all" in paths
    assert "/notifications/{notification_id}/read" in paths


# ==================== 6. 源已删除（点下去无处可跳的那些） ====================
async def _mk(maker, user_id: int, *, category: str, source_id: int | None,
              created_at=None) -> int:
    """直接造一行通知，返回 id。造数不走 push_notification：这几条要精确控制
    created_at 与 source_id 的先后关系，走推送就只能拿到"现在"。"""
    async with maker() as db:
        n = Notification(
            user_id=user_id,
            category=category,
            level=LEVEL_SUCCESS,
            title="t",
            source_id=source_id,
        )
        if created_at is not None:
            n.created_at = created_at
        db.add(n)
        await db.flush()
        nid = n.id
        await db.commit()
    return nid


async def test_dead_source_alive_record_is_not_dead(maker, users):
    """源还在 → 不算死，正常可点。"""
    async with maker() as db:
        rec = ExecutionRecord(project_id=1, name="r", target_type="case", target_id=1,
                             status="passed")
        db.add(rec)
        await db.flush()
        rid = rec.id
        await db.commit()
    nid = await _mk(maker, users["alice"], category=CATEGORY_EXECUTION, source_id=rid)
    rows = await _rows(maker)
    # 先证真造出来了：造数悄悄失败的话，resolve_dead_sources([]) 也回空集，
    # 下面那句 "== set()" 就成了在空列表上判空——绿得毫无内容。
    assert [n.id for n in rows] == [nid]
    async with maker() as db:
        assert await resolve_dead_sources(db, rows) == set()


async def test_dead_source_deleted_record_is_dead(maker, users):
    """源被删了 → 算死。这是用户报的那条：点通知跳到一个 404 的 record 上，静默无反应。"""
    async with maker() as db:
        rec = ExecutionRecord(project_id=1, name="r", target_type="case", target_id=1,
                             status="passed")
        db.add(rec)
        await db.flush()
        rid = rec.id
        await db.commit()
    nid = await _mk(maker, users["alice"], category=CATEGORY_EXECUTION, source_id=rid)
    async with maker() as db:
        rec = await db.get(ExecutionRecord, rid)
        await db.delete(rec)
        await db.commit()
    async with maker() as db:
        assert await resolve_dead_sources(db, await _rows(maker)) == {nid}


async def test_dead_source_catches_reused_sqlite_id(maker, users):
    """**id 被复用**也算死：SQLite 删掉最大的 id 后下一行又拿到它。

    只判"这个 id 还在不在"的话，旧通知会静默指向一条毫不相干的新记录——点得开，
    开出来的却是别人的执行结果。所以要比 created_at：源一定先于它的通知诞生。
    """
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    nid = await _mk(
        maker, users["alice"], category=CATEGORY_EXECUTION, source_id=1, created_at=old
    )
    async with maker() as db:  # 后来才出现的记录，恰好占了 id=1
        db.add(ExecutionRecord(id=1, project_id=1, name="new", target_type="case",
                               target_id=1, status="passed"))
        await db.commit()
    async with maker() as db:
        rec = await db.get(ExecutionRecord, 1)
        assert rec is not None and rec.created_at > old  # 前提：新记录确实更晚
        assert await resolve_dead_sources(db, await _rows(maker)) == {nid}


async def test_dead_source_none_is_not_reported_as_deleted(maker, users):
    """`source_id is None`（从来就没有源）**不算"已删除"**。

    两者混为一谈的话，前端会给无源通知也挂上「记录已删除」——那是假话。
    """
    nid = await _mk(maker, users["alice"], category=CATEGORY_EXECUTION, source_id=None)
    rows = await _rows(maker)
    assert [n.id for n in rows] == [nid]  # 同上：别在空列表上判空
    async with maker() as db:
        assert await resolve_dead_sources(db, rows) == set()


async def test_dead_source_handles_ai_sessions_too(maker, users):
    """AI 会话同一套：会话在 → 活，删了 → 死。类别→表的映射漏一个就会永远判活。"""
    async with maker() as db:
        s = ChatSession(user_id=users["alice"], title="s")
        db.add(s)
        await db.flush()
        sid = s.id
        await db.commit()
    nid = await _mk(maker, users["alice"], category=CATEGORY_AI_CHAT, source_id=sid)
    rows = await _rows(maker)
    assert [n.id for n in rows] == [nid]  # 同上：别在空列表上判空
    async with maker() as db:
        assert await resolve_dead_sources(db, rows) == set()
    async with maker() as db:
        await db.delete(await db.get(ChatSession, sid))
        await db.commit()
    async with maker() as db:
        assert await resolve_dead_sources(db, await _rows(maker)) == {nid}


def test_dead_source_map_covers_every_category():
    """每个 category 都要在 `_SOURCE_MODELS` 里有表可查。

    漏一个的后果是**静默判活**（那一类通知永远可点、点了永远 404），
    比报错难发现，所以在这里钉住。
    """
    from app.services.inbox import _SOURCE_MODELS

    assert set(_SOURCE_MODELS) == {CATEGORY_EXECUTION, CATEGORY_AI_CHAT}
