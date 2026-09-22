"""FastAPI 应用主入口。"""
import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# 控制台/日志文件按 UTF-8 写，且遇到写不出的字符只替换、不抛异常。
# Windows 上重定向到文件时 Python 用的是 locale 编码（本机 cp936），技能输出里
# 一个 "▶"(U+25B6) 就能让 logging 的 StreamHandler 抛 UnicodeEncodeError ——
# 而 logging 吃掉异常后**整条记录直接没了**：排查那次技能失败时日志里一片空白，
# 看着像根本没执行。errors="replace" 是第二道闸：真遇到生僻字顶多显示成 "?"，
# 绝不能再把一整条日志弄丢。
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # 已被接管/不可重配的流（pytest capture 等）
            pass

from app.api.v1 import (
    ai,
    audit,
    auth,
    ci,
    config as config_api,
    dashboard,
    elements,
    execution,
    knowledge,
    notifications,
    notify,
    perf,
    projects,
    reports,
    schedules,
    skills,
    suites,
    system,
    testdesign,
)
import app.models  # noqa: F401  确保所有模型注册到 metadata
from app.config import settings
from app.core.audit import AuditMiddleware
from app.core.exceptions import register_exception_handlers
from app.core.logging import RequestContextMiddleware, setup_logging
from app.database import Base, engine
from app.services import browser_recorder

# 结构化日志装配（§1.12a）。这里先调一次，覆盖"导入期 → lifespan 之间"的日志；
# lifespan 里还会再调一次 —— 那时 uvicorn 已经配好自己的 logging，后调的一次才压得住
# （`setup_logging` 是幂等的，重复调用只替换自己那一个 handler）。
setup_logging()


def _heal_missing_columns(conn):
    """SQLite 自愈：给已有表补列（create_all 只建新表）。
    开发期模型加字段后老库会缺列，这里按 PRAGMA 比对后就地 ALTER。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(conn)
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            # 缺列，补
            col_type = col.type.compile(conn.dialect)
            nullable = "NULL" if col.nullable else "NOT NULL"
            default_clause = ""
            if col.default is not None:
                if hasattr(col.default, "arg"):
                    val = col.default.arg
                    if isinstance(val, str):
                        default_clause = f" DEFAULT '{val}'"
                    elif isinstance(val, (int, float)):
                        default_clause = f" DEFAULT {val}"
            stmt = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col_type} {nullable}{default_clause}"
            conn.execute(text(stmt))
            # 不在此 commit：本函数跑在 `engine.begin()` 托管的事务里，就地提交会关掉
            # 外层上下文管理器持有的事务，下一轮 inspector.has_table 立刻抛
            # "Can't operate on closed transaction inside context manager" 导致启动失败。
            # 交给 begin() 退出时统一提交——补列要么整批生效要么整批回滚，也更干净。


def _backfill_chunk_embedding_provenance(conn):
    """SQLite 自愈：给老切片补「向量来源 + 维度」（对应迁移 0014 的回填段）。

    `_heal_missing_columns` 补出来的两列全是 NULL，而 NULL 在索引健康度里一律算
    "来源不明 → 需要重新向量化"。开发库里那些切片其实就是 256 维 local-hash，
    不回填的话每个知识库都会挂一条假的"请重新向量化"告警。

    按向量**实际长度**判，不假设"老数据只有 local-hash"：老实现里远端成功过的话
    库里真会有 1536 维。幂等：只补 embedding_dim IS NULL 的行。
    """
    import json as _json

    from sqlalchemy import inspect, text

    inspector = inspect(conn)
    if not inspector.has_table("kb_chunks"):
        return
    rows = conn.execute(
        text("SELECT id, kb_id, embedding FROM kb_chunks WHERE embedding_dim IS NULL AND embedding IS NOT NULL")
    ).fetchall()
    dims_by_kb: dict[int, set[int]] = {}
    for chunk_id, kb_id, raw in rows:
        try:
            dim = len(_json.loads(raw))
        except (TypeError, ValueError):
            continue  # 不是合法 JSON 数组：留 NULL，让健康度照实报"这条需重算"
        if dim <= 0:
            continue
        conn.execute(
            text("UPDATE kb_chunks SET embedding_dim = :dim, embedding_model = :tag WHERE id = :id"),
            {"dim": dim, "tag": "local-hash" if dim == 256 else f"legacy:{dim}d", "id": chunk_id},
        )
        dims_by_kb.setdefault(kb_id, set()).add(dim)
    for kb_id, dims in dims_by_kb.items():
        if len(dims) != 1:
            continue  # 本来就混维度：保持 NULL，健康度会报"半迁移"
        conn.execute(
            text("UPDATE knowledge_bases SET embedding_dim = :dim WHERE id = :id AND embedding_dim IS NULL"),
            {"dim": next(iter(dims)), "id": kb_id},
        )


def _backfill_test_script_source(conn):
    """SQLite 自愈：给老脚本补「来源」（对应迁移 0031 的回填段）。

    `_heal_missing_columns` 补出的 source 列全是默认 manual，于是历史录制产物
    会以「手写脚本」身份留在前置条件的脚本库里——正是这一列要挡的东西。

    幂等：只认录制写入点的命名约定（`xxx（录制脚本）`，见
    `api/v1/testdesign/recording.py` 的 `_materialize_recording`），且只改仍为
    manual 的行。人工改过来源的不动。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(conn)
    if not inspector.has_table("test_scripts"):
        return
    if "source" not in {c["name"] for c in inspector.get_columns("test_scripts")}:
        return
    conn.execute(
        text(
            "UPDATE test_scripts SET source = 'recording' "
            "WHERE source = 'manual' AND name LIKE '%（录制脚本）'"
        )
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时自动建表 + 幂等自举默认菜单/默认 admin（本地开发/SQLite 降级方案）。

    生产环境走 `alembic upgrade head`（自 `0000_initial` 起空库一条命令能建全，
    形状由 `tests/test_migration_chain.py` 钉着）。**这里的 create_all 仍然留着**：
    它是开发期的便利路径，让改完模型不用先写迁移就能起服务；两条路收敛到同一个形状。
    留着的代价是开发库永远不带 `alembic_version` 记录——所以任何一条新 revision 都必须
    能面对"这一步其实已经做过了"（判据见 `app/migration_guard.py`）。
    自举仅注入菜单与 admin（开箱可登录、动态菜单即生效），
    示例项目/接口/用例仍需手动 `python -m app.seed` 生成。

    启动时还会清扫上次进程遗留的「处理中」AI 会话：进程被杀时流式生成器不会跑完，
    终态永远写不进库，会话就永久卡在 processing。启动清扫把它改判为事实原因。

    同一条道理适用于异步执行（§1.3）：任务状态落库之后，上个进程遗留的 `running`
    记录由 `exec_queue.recover_on_startup` 重新排队或判死，随后常驻的消费循环接手。

    另外还会把**存量明文 LLM Key** 就地加密（§1.4）：读侧兼容明文是"迁移没跑完也不宕"
    的保险，但保险本身不能变成常态。
    """
    # 再装一次结构化日志（§1.12a）：uvicorn 在导入 app 之前/之后会按自己的
    # LOGGING_CONFIG 配一遍 handler（且 `propagate=False`），把日志截走。
    # lifespan 此刻已经跑在 uvicorn 的 logging 之后，这一次调用才真正定下格式。
    setup_logging()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all 只建新表，不会给已存在的表补列。开发期模型加字段后
        # 老库会缺列导致查询报错，这里按 PRAGMA 比对后就地 ALTER 自愈。
        await conn.run_sync(_heal_missing_columns)
        # 补列之后紧接着回填向量来源：新列默认 NULL，NULL 会被判成"来源不明需重算"
        await conn.run_sync(_backfill_chunk_embedding_provenance)
        # 同理：新补的 source 列全是默认 manual，不回填就把历史录制产物当成手写脚本
        await conn.run_sync(_backfill_test_script_source)
    # 幂等自举默认菜单 + 默认 admin（密码取 ADMIN_INIT_PASSWORD，留空则随机生成）
    from app.database import async_session_maker
    from app.seed import _bootstrap_defaults

    try:
        async with async_session_maker() as db:
            await _bootstrap_defaults(db)
            await db.commit()
    except Exception as exc:  # noqa: BLE001
        # 自举失败不阻断启动（表结构/迁移问题留到运维排查）
        print(f"[warn] bootstrap defaults failed (non-fatal): {exc}", flush=True)
    await _sweep_stuck_generations()
    await _sweep_stuck_perf_runs()
    await _trim_notification_backlog()
    # 审计保留期清理（§1.12b）。`AUDIT_RETENTION_DAYS` 默认 180 天、设 0 则不删。
    # 放在清扫族里而不是常驻循环：它与上面几条同性质（把上个版本留下的超额数据
    # 收口一次）。代价是**进程长跑不重启就不会重跑**，这一条如实记在任务清单 §22.5。
    await _purge_expired_audits()
    # 存量明文 LLM Key 就地加密（§1.4）。放在清扫族里：都是"启动时把上个版本留下的
    # 不一致收口一次"，失败一律不阻断启动。
    await _encrypt_legacy_llm_keys()

    # 异步执行的持久化队列（§1.3）。**顺序不能反**：先恢复、再起消费循环。循环一起来
    # 就可能认领，而恢复要改判的正是"被上个进程认领后卡在 running"的那些行——反过来
    # 就会把本进程刚认领、正在跑的任务判死。
    from app.services import exec_queue

    queue_tasks: list[asyncio.Task] = []
    if exec_queue.queue_enabled():
        await exec_queue.recover_on_startup()

    # 定时任务调度循环（§定时任务）。进程内常驻，是 triggered_by="schedule" 的唯一来源。
    # 起在 yield 之前、关在 yield 之后：放到 yield 之后起就永远起不来，
    # 不 cancel 则 uvicorn 关停时会挂在这个永不返回的 task 上。
    from app.services.scheduler import scheduler_loop

    schedule_task = asyncio.create_task(scheduler_loop())
    if exec_queue.queue_enabled():
        # EXEC_QUEUE_WORKERS 默认 1（串行）：认领用条件 UPDATE 做乐观锁，调高也不会
        # 重复跑同一条，但多场 pytest 并发只会互相抢资源（见 config.py 的说明）。
        queue_tasks = [
            asyncio.create_task(exec_queue.worker_loop())
            for _ in range(max(1, int(settings.EXEC_QUEUE_WORKERS)))
        ]
    try:
        yield
    finally:
        schedule_task.cancel()
        for task in queue_tasks:
            task.cancel()
        # 等它们真正收尾：不 await 的话进程退出时会留下 "Task was destroyed but it is
        # pending" 的噪音，掩盖真正的关停异常。
        with suppress(asyncio.CancelledError):
            await schedule_task
        for task in queue_tasks:
            with suppress(asyncio.CancelledError):
                await task
        # 录制会话是**独立子进程**（里头顶着整个 chromium），进程退出时必须显式收掉，
        # 否则它们会变成孤儿一直占内存。close_all 会等子进程自己退、退不掉就杀整棵树，
        # 所以丢进线程跑：别把关停路径堵在这上面。
        await asyncio.to_thread(browser_recorder.close_all)


async def _trim_notification_backlog() -> None:
    """把老库里超出「每人只留 N 条」的历史通知裁掉（N = `inbox.RETENTION_PER_USER`）。

    上限调小后，push 路径上的顺手裁剪只覆盖**还在收新通知**的账号；不裁的那些会让
    铃铛角标大于列表条数（列表取最近 N 条，未读数数的是全部未读）。
    幂等——没有超额的人时一行不动、一次 commit 都不发。失败不阻断启动。
    """
    from app.services.inbox import enforce_retention_all_users

    try:
        removed = await enforce_retention_all_users()
        if removed:
            # flush=True 同 _sweep_stuck_generations：这行的用途就是让运维当场看到裁了多少
            print(f"[info] trimmed {removed} over-retention notification(s)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] trim notification backlog failed (non-fatal): {exc}", flush=True)


async def _purge_expired_audits() -> None:
    """启动清理：删掉超过 `AUDIT_RETENTION_DAYS` 的审计行（§1.12b）。

    审计表是唯一一张**只增不减**的表：不设保留期，它最终会把库撑爆，而"因为审计
    把服务拖垮"比"没有审计"更糟。保留期默认 180 天；设 0 则一行不删（要不要自动删
    审计数据是部署方的决定，不能靠默认值悄悄发生）。

    真正的删除逻辑（分批、留痕、失败不抛）在 `core.audit.purge_expired_audits`，
    这里只负责"启动时调一次"与兜住异常 —— 与 `_trim_notification_backlog` 同形。
    """
    from app.core.audit import purge_expired_audits

    try:
        removed = await purge_expired_audits()
        if removed:
            # flush=True 同 _trim_notification_backlog：这行的用途就是让运维当场看到删了多少
            print(f"[info] purged {removed} expired audit log(s)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] purge expired audits failed (non-fatal): {exc}", flush=True)


async def _encrypt_legacy_llm_keys() -> None:
    """启动回填：把存量**明文** LLM API Key 就地加密（§1.4，对应迁移 0034 的回填段）。

    新建 / 更新 / cc-switch 导入早已统一走 Fernet，读侧也兼容明文；但"兼容"正是明文能
    一直躺在库里的原因——它能被正常读取，所以功能上看起来没问题，直到有人 dump 一次库，
    那时泄露的是可以直接拿去花钱的第三方 Key。

    **为什么不能只写迁移**：开发库由 `create_all` + `_heal_missing_columns` 长出来，
    `alembic_version` 里一行都没有，**永远不跑 alembic**（与
    `_backfill_chunk_embedding_provenance` / `_backfill_test_script_source` 同理）。

    幂等（结构上已是密文的一律跳过），失败不阻断启动。密钥轮换导致解不开的行只告警不动，
    理由见 `services/llm_credentials.migrate_plaintext_keys` 的 docstring。
    """
    from app.database import async_session_maker
    from app.services.llm_credentials import migrate_plaintext_keys

    try:
        async with async_session_maker() as db:
            counts = await migrate_plaintext_keys(db)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] llm key encryption backfill failed (non-fatal): {exc}", flush=True)
        return
    if counts["encrypted"]:
        print(
            f"[info] encrypted {counts['encrypted']} legacy plaintext LLM key(s)",
            flush=True,
        )
    if counts["unreadable"]:
        print(
            f"[warn] {counts['unreadable']} LLM key(s) are ciphertext the current SECRET_KEY "
            f"cannot decrypt (rotated?). Left untouched — re-enter them in 大模型配置.",
            flush=True,
        )


async def _sweep_stuck_perf_runs() -> None:
    """启动清扫：把遗留的 status=running 压测结果改判 failed 并写明原因。

    perf_runs 的注册表是**单进程内存**（与 chat_runs 同边界）：进程重启后那些
    "压测中"的结果行永远等不到终帧——前端对着转圈、SLA 永远不判。启动时一次
    UPDATE 改判 failed + 原因（"后端进程重启，压测中断"），与 AI 会话清扫同口径。
    只清本进程启动前遗留的：本进程活着的 run 不经数据库查（内存注册表是真相），
    而 lifespan 此刻还没起任何 run，天然安全。
    """
    from sqlalchemy import update

    from app.database import async_session_maker
    from app.models.execution import PerfResult

    try:
        async with async_session_maker() as db:
            result = await db.execute(
                update(PerfResult)
                .where(PerfResult.status == "running")
                .values(
                    status="failed",
                    error="后端进程重启，这次压测中断（无完整数据）",
                )
            )
            await db.commit()
        if result.rowcount:
            print(
                f"[ok] swept {result.rowcount} stuck perf run(s) -> failed (process restart)",
                flush=True,
            )
    except Exception as exc:  # noqa: BLE001  清扫失败不阻断启动
        print(f"[warn] perf run sweep failed (non-fatal): {exc}", flush=True)



async def _sweep_stuck_generations() -> None:
    """把上个进程遗留的 processing 会话改判为 failed，并写明真实原因。

    只在启动时跑一次，改的是**别的进程**留下的记录——本进程此刻还没有任何生成在跑，
    因此不存在误伤正在进行的生成。为防它日后被挪到别处调用，仍显式排除
    `chat_runs` 里有活跃 run 的会话：那些是本进程真在跑的后台生成，改判就是假报。
    失败不阻断启动。
    """
    from sqlalchemy import update as sa_update

    from app.database import async_session_maker
    from app.models.ai import ChatSession
    from app.services import chat_runs

    try:
        live_ids = chat_runs.live_session_ids()
        async with async_session_maker() as db:
            stmt = (
                sa_update(ChatSession.__table__)
                .where(ChatSession.__table__.c.generation_status == "processing")
                .values(
                    generation_status="failed",
                    generation_error=(
                        "后端进程在生成期间重启：上一次的模型输出未能保存，"
                        "会话状态已由启动清扫解除。这不是模型或网络故障，直接重发即可。"
                    ),
                )
            )
            if live_ids:
                stmt = stmt.where(ChatSession.__table__.c.id.notin_(sorted(live_ids)))
            result = await db.execute(stmt)
            if result.rowcount:
                await db.commit()
                # flush=True：stdout 重定向到文件/管道时是块缓冲，uvicorn 自己的日志走
                # logging→stderr 所以立刻可见，而 print 的这行会攒在缓冲里迟迟不落盘。
                # 这行的唯一用途就是让运维当场看到"清扫了几条"，不 flush 等于没打。
                print(
                    f"[info] swept {result.rowcount} stuck AI generation(s) on startup",
                    flush=True,
                )
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] sweep stuck generations failed (non-fatal): {exc}", flush=True)


app = FastAPI(
    title=settings.APP_NAME,
    debug=settings.DEBUG,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    # openapi.json 同步关掉：只关 /docs 的话，把 schema 贴进任意 Swagger 查看器
    # 就能把整套接口面还原出来，等于没关。
    openapi_url="/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 操作审计（§1.12b）：写方法兜底 + 端点显式标注，响应结束后落一行 audit_logs。
# **注册顺序有讲究**：`add_middleware` 往栈顶插，所以后注册的在外层。这里排在
# `RequestContextMiddleware` **之前** → 审计中间件在它的**内层**。必须如此：
#   ① 审计要读 `request_id_var`（外层那个中间件写的）来关联请求链路；
#   ② 审计要读 `user_id_var` / `user_name_var`（认证依赖在**更内层**写的），
#      而它是在 `await self.app(...)` 之后读的 —— 只有在内层才拿得到本次请求的用户。
# 反过来注册（审计在外层）的现场是：每条审计的 actor 都是 anonymous、
# request_id 全空 —— 记录在、链路断，且不会有任何报错。
app.add_middleware(AuditMiddleware, enabled=settings.AUDIT_ENABLED)

# 请求链路（§1.12a）：分配/沿用 X-Request-Id → 注入日志上下文 → 响应结束时打访问日志。
# **注册顺序有讲究**：`add_middleware` 是往栈顶插的，所以后注册的在外层。
# 这里排在 CORS 之后 → 本中间件在 CORS 外层 → 连"预检被 CORSMiddleware 直接短路"
# 的响应也带上 X-Request-Id。
app.add_middleware(
    RequestContextMiddleware,
    skip_paths=[p.strip() for p in settings.LOG_ACCESS_SKIP_PATHS.split(",") if p.strip()],
)

# 注册异常处理
register_exception_handlers(app)

# 注册路由
app.include_router(auth.router, prefix=settings.API_V1_PREFIX)
app.include_router(audit.router, prefix=settings.API_V1_PREFIX)
app.include_router(projects.router, prefix=settings.API_V1_PREFIX)
app.include_router(dashboard.router, prefix=settings.API_V1_PREFIX)
app.include_router(testdesign.router, prefix=settings.API_V1_PREFIX)
app.include_router(config_api.router, prefix=settings.API_V1_PREFIX)
app.include_router(system.router, prefix=settings.API_V1_PREFIX)
app.include_router(execution.router, prefix=settings.API_V1_PREFIX)
app.include_router(ai.router, prefix=settings.API_V1_PREFIX)
app.include_router(suites.router, prefix=settings.API_V1_PREFIX)
app.include_router(notify.router, prefix=settings.API_V1_PREFIX)
# 站内通知（铃铛收件箱）。与上面的 notify（站外邮件/钉钉/飞书投递配置）是两件事。
app.include_router(notifications.router, prefix=settings.API_V1_PREFIX)
app.include_router(perf.router, prefix=settings.API_V1_PREFIX)
app.include_router(elements.router, prefix=settings.API_V1_PREFIX)
app.include_router(ci.router, prefix=settings.API_V1_PREFIX)
app.include_router(schedules.router, prefix=settings.API_V1_PREFIX)
app.include_router(reports.router, prefix=settings.API_V1_PREFIX)
app.include_router(knowledge.router, prefix=settings.API_V1_PREFIX)
app.include_router(skills.router, prefix=settings.API_V1_PREFIX)

# 挂载 Allure 静态报告目录（与 app/services/allure.py 的 ALLURE_ROOT 保持一致）。
from app.services.allure import ALLURE_ROOT as _allure_root

os.makedirs(_allure_root, exist_ok=True)
app.mount(
    "/allure-reports",
    StaticFiles(directory=_allure_root, html=True),
    name="allure-reports",
)

# 挂载 HTML 报告目录（pytest-xhtml 执行期产物 + 非 pytest 路径的自绘兜底页，§3.14）。
# 与 app/services/html_report.py 的 HTML_ROOT / HTML_MOUNT 保持一致。
from app.services.html_report import HTML_MOUNT as _html_mount
from app.services.html_report import HTML_ROOT as _html_root

os.makedirs(_html_root, exist_ok=True)
app.mount(
    _html_mount,
    StaticFiles(directory=_html_root, html=True),
    name="html-reports",
)

# 挂载性能压测报告目录（§3.15 · B1，与 app/services/perf_report.py 的 PERF_ROOT/PERF_MOUNT 一致）。
# 少了这条，性能测试页那个「查看报告」外链会打到 :3066 上 404——报告文件只在后端磁盘上。
from app.services.perf_report import PERF_MOUNT as _perf_mount
from app.services.perf_report import PERF_ROOT as _perf_root

os.makedirs(_perf_root, exist_ok=True)
app.mount(
    _perf_mount,
    StaticFiles(directory=_perf_root, html=True),
    name="perf-reports",
)

# 上传文件静态服务（AI 对话附件、skills 产物等场景复用同一挂载点）
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
app.mount(
    settings.UPLOAD_PUBLIC_PREFIX,
    StaticFiles(directory=settings.UPLOAD_DIR),
    name="uploads",
)


@app.get("/")
async def root():
    return {"message": "AutoTest Platform API", "version": "1.0.0"}


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    # 固化启动端口：需求锁定后端 3088，不再依赖 README 里的口头约定。
    # 直接 `python -m app.main` 或 `python app/main.py` 即以正确端口启动。
    # 端口/地址可用 .env 的 PORT / HOST 覆盖。
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )
