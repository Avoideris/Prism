"""FastAPI 应用主入口。"""
import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# 控制台/日志按 UTF-8 写、写不出的字符只替换不抛异常。Windows 重定向到文件时用
# locale 编码（cp936），技能输出一个生僻字就能让 StreamHandler 抛 UnicodeEncodeError，
# 而 logging 吞掉异常后整条记录会丢。errors="replace" 保底不丢日志。
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # 已被接管/不可重配的流（pytest capture 等）
            pass

from app.api.v1 import (
    ai,
    ai_testing,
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
from app.api.v1.auth import require_permission
from app.config import settings
from multi_db_tester import DBMSConfig, MultiDBTester, load_configs
from multi_db_tester.api import get_tester, router as sql_tester_router
from app.core.audit import AuditMiddleware
from app.core.exceptions import register_exception_handlers
from app.core.logging import RequestContextMiddleware, setup_logging
from app.core.crypto import decrypt
from app.database import Base, engine, get_db
from app.models.project import DBConnection
from app.services import browser_recorder

# 结构化日志装配（§1.12a）。先调一次覆盖导入期日志；lifespan 里再调一次压住 uvicorn 的配置
# （setup_logging 幂等）。
setup_logging()


async def get_prism_tester(db: AsyncSession = Depends(get_db)) -> MultiDBTester:
    if os.getenv("MULTIDB_CONFIG_JSON") or os.getenv("MULTIDB_CONFIG_PATH"):
        return MultiDBTester(load_configs())
    rows = (await db.execute(select(DBConnection).order_by(DBConnection.id))).scalars().all()
    configs = [
        DBMSConfig(
            name=f"{row.project_id if row.project_id is not None else 'global'}:{row.id}:{row.name}",
            driver=row.dialect, host=row.host, port=row.port, user=row.username or "",
            password=decrypt(row.password) if row.password else "", database=row.database or "",
        )
        for row in rows
    ]
    return MultiDBTester(configs)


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
            # 不在此 commit：本函数跑在 engine.begin() 事务里，就地提交会关掉外层事务，
            # 下一轮 inspector 立刻报错。交给 begin() 退出时统一提交。


def _backfill_chunk_embedding_provenance(conn):
    """SQLite 自愈：给老切片补向量来源+维度（对应迁移 0014 回填段）。

    补出来的两列为 NULL 会被健康度判成"需重新向量化"，回填避免假告警。
    按向量实际长度判维度（远端成功过会有 1536 维）。幂等：只补 embedding_dim IS NULL 的行。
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
    """SQLite 自愈：给老脚本补来源（对应迁移 0031 回填段）。

    补出的 source 全是默认 manual，历史录制产物会当成手写脚本。幂等：只认录制命名约定
    （xxx（录制脚本）），且只改仍为 manual 的行。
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
    """启动时自动建表 + 幂等自举默认菜单/admin（本地开发/SQLite 降级方案）。

    生产走 alembic upgrade head；这里的 create_all 是开发期便利路径。代价是开发库永远不带
    alembic_version，故新 revision 必须能面对"这步已做过"（判据见 app/migration_guard.py）。
    自举仅注入菜单与 admin，示例数据需 python -m app.seed 生成。

    启动还清扫上次进程遗留的 processing AI 会话、running 执行记录（exec_queue 重排/判死），
    并把存量明文 LLM Key 就地加密（§1.4）。
    """
    # 再装一次结构化日志（§1.12a）：压住 uvicorn 自己配的 handler，这次才真正定下格式。
    setup_logging()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all 只建新表不补列；这里按 PRAGMA 比对给老表补列。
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
    # 审计保留期清理（§1.12b）。放在清扫族而非常驻循环，代价是进程长跑不重启不会重跑（§22.5）。
    await _purge_expired_audits()
    # 存量明文 LLM Key 就地加密（§1.4）。放在清扫族，失败不阻断启动。
    await _encrypt_legacy_llm_keys()

    # 异步执行队列（§1.3）。顺序不能反：先恢复、再起消费循环，否则会把本进程刚认领的任务判死。
    from app.services import exec_queue
    from app.services import ai_test_factory, kb_ingest

    queue_tasks: list[asyncio.Task] = []
    if exec_queue.queue_enabled():
        await exec_queue.recover_on_startup()
    await ai_test_factory.recover_on_startup()
    await kb_ingest.recover_on_startup()

    # 定时任务调度循环。进程内常驻，triggered_by="schedule" 的唯一来源。
    # 起在 yield 前、关在 yield 后，否则起不来或关停时挂住。
    from app.services.scheduler import scheduler_loop

    schedule_task = asyncio.create_task(scheduler_loop())
    ai_test_task = asyncio.create_task(ai_test_factory.worker_loop())
    kb_ingest_task = asyncio.create_task(kb_ingest.worker_loop())
    if exec_queue.queue_enabled():
        # EXEC_QUEUE_WORKERS 默认 1（串行）：认领用乐观锁，调高不会重复跑但会互相抢资源。
        queue_tasks = [
            asyncio.create_task(exec_queue.worker_loop())
            for _ in range(max(1, int(settings.EXEC_QUEUE_WORKERS)))
        ]

    # 施压机掉线清扫常驻任务：心跳是机器维度的，lost 是运行维度的，翻译在这一条循环里。
    agent_sweep_task = asyncio.create_task(agent_sweeper_loop())
    # SSH 管理面心跳：与 agent 自报心跳分开。前者回答「Prism 还能否登上主机」，
    # 后者回答「压测守护进程还活着吗」，页面同时展示两条链路。
    ssh_host_probe_task = asyncio.create_task(ssh_host_probe_loop())
    try:
        yield
    finally:
        schedule_task.cancel()
        ai_test_task.cancel()
        kb_ingest_task.cancel()
        agent_sweep_task.cancel()
        ssh_host_probe_task.cancel()
        for task in queue_tasks:
            task.cancel()
        # 等它们收尾：不 await 会留下 "Task was destroyed but it is pending" 噪音。
        with suppress(asyncio.CancelledError):
            await schedule_task
        with suppress(asyncio.CancelledError):
            await ai_test_task
        with suppress(asyncio.CancelledError):
            await kb_ingest_task
        with suppress(asyncio.CancelledError):
            await agent_sweep_task
        with suppress(asyncio.CancelledError):
            await ssh_host_probe_task
        for task in queue_tasks:
            with suppress(asyncio.CancelledError):
                await task
        # 录制会话是独立子进程（各顶一个 chromium），退出时必须显式收掉否则变孤儿。
        # close_all 会等/杀子进程树，丢线程跑以免堵住关停。
        await asyncio.to_thread(browser_recorder.close_all)


async def _trim_notification_backlog() -> None:
    """裁掉超出「每人只留 N 条」的历史通知（N = inbox.RETENTION_PER_USER）。

    否则铃铛角标会大于列表条数。幂等，无超额时不动；失败不阻断启动。
    """
    from app.services.inbox import enforce_retention_all_users

    try:
        removed = await enforce_retention_all_users()
        if removed:
            # flush=True：让运维当场看到裁了多少
            print(f"[info] trimmed {removed} over-retention notification(s)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] trim notification backlog failed (non-fatal): {exc}", flush=True)


async def _purge_expired_audits() -> None:
    """启动清理：删掉超过 AUDIT_RETENTION_DAYS 的审计行（§1.12b）。

    审计表只增不减，不设保留期会撑爆库；默认 180 天，设 0 则不删。
    删除逻辑在 core.audit.purge_expired_audits，这里只负责启动时调一次并兜异常。
    """
    from app.core.audit import purge_expired_audits

    try:
        removed = await purge_expired_audits()
        if removed:
            # flush=True：让运维当场看到删了多少
            print(f"[info] purged {removed} expired audit log(s)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] purge expired audits failed (non-fatal): {exc}", flush=True)


async def _encrypt_legacy_llm_keys() -> None:
    """启动回填：把存量明文 LLM API Key 就地加密（§1.4，对应迁移 0034 回填段）。

    读侧兼容明文，但明文躺库里在 dump 时会泄露。不能只写迁移：开发库永远不跑 alembic。
    幂等（已是密文的跳过），失败不阻断启动。密钥轮换解不开的行只告警不动。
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

    perf_runs 注册表是单进程内存，进程重启后那些行永远等不到终帧。启动时一次 UPDATE 改判。
    只清启动前遗留的（此刻还没起任何 run，天然安全）。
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


async def agent_sweeper_loop(interval_sec: float = 30.0) -> None:
    """施压机掉线清扫常驻任务：心跳超时的机器判 offline，并从在跑的运行里记 lost。

    两件事必须在这里合起来做：`sweep_offline` 只改机器表（按**机器**维度），而
    `agents_lost[]` / `partial` 是按**运行**维度算的。少了这一层翻译，一台机器掉线后引擎线程
    会一直等它交终帧，一直等到兜底超时才把整次运行判成不完整。

    单次失败只打警告、不退出：这条循环的价值全在「一直在跑」，为一次数据库抖动收摊就白搭。
    """
    from app.database import async_session_maker
    from app.services import perf_agents

    while True:
        # 先睡后扫：启动期的清扫族已经在 lifespan 里跑过一轮，这里不抢启动那一拍。
        await asyncio.sleep(interval_sec)
        try:
            async with async_session_maker() as db:
                stale = await perf_agents.sweep_offline(db)
                await db.commit()
            if stale:
                hit = perf_agents.on_agent_offline([agent.id for agent in stale], "心跳超时")
                print(
                    f"[ok] perf agent sweep: {len(stale)} offline, {len(hit)} run(s) marked lost",
                    flush=True,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  清扫失败不能让常驻循环退出
            print(f"[warn] perf agent sweep failed (non-fatal): {exc}", flush=True)


async def ssh_host_probe_loop(interval_sec: float = 30.0) -> None:
    """SSH 管理通道心跳：定时更新可达性与建连延迟。"""
    from app.services.perf_ssh_hosts import probe_all_hosts

    while True:
        await asyncio.sleep(interval_sec)
        try:
            await probe_all_hosts()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 单轮失败不能结束常驻心跳
            print(f"[warn] SSH perf host probe failed (non-fatal): {exc}", flush=True)


async def _sweep_stuck_generations() -> None:
    """把上个进程遗留的 processing 会话改判为 failed 并写明原因。

    只在启动时跑一次，改的是别的进程留下的记录。仍显式排除 chat_runs 里有活跃 run 的会话，
    避免误伤本进程正在跑的生成。失败不阻断启动。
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
                # flush=True：stdout 重定向到文件时是块缓冲，不 flush 运维看不到这行。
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
    # openapi.json 同步关掉：只关 /docs 挡不住把 schema 贴进任意 Swagger 查看器还原接口面。
    openapi_url="/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

app.dependency_overrides[get_tester] = get_prism_tester

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 操作审计（§1.12b）：写方法兜底 + 端点标注，响应后落一行 audit_logs。
# 注册顺序有讲究：add_middleware 往栈顶插，后注册的在外层。审计须在 RequestContextMiddleware
# 内层，才读得到 request_id（外层写）和 user_id（更内层的认证依赖写）；反过来 actor 全 anonymous。
app.add_middleware(AuditMiddleware, enabled=settings.AUDIT_ENABLED)

# 请求链路（§1.12a）：分配/沿用 X-Request-Id → 注入日志上下文 → 响应时打访问日志。
# 注册在 CORS 之后 → 在 CORS 外层 → 连预检响应也带上 X-Request-Id。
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
app.include_router(
    sql_tester_router, prefix=f"{settings.API_V1_PREFIX}/sql-test",
    dependencies=[Depends(require_permission("db:manage"))],
)
app.include_router(system.router, prefix=settings.API_V1_PREFIX)
app.include_router(execution.router, prefix=settings.API_V1_PREFIX)
app.include_router(ai.router, prefix=settings.API_V1_PREFIX)
app.include_router(ai_testing.router, prefix=settings.API_V1_PREFIX)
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

class _HtmlReportStaticFiles(StaticFiles):
    """Keep report assets public, but require the API for HTML documents."""
    async def get_response(self, path, scope):
        if os.path.splitext(path)[1].lower() in {".html", ".htm"}:
            return Response(status_code=404)
        return await super().get_response(path, scope)


os.makedirs(_html_root, exist_ok=True)
app.mount(
    _html_mount,
    _HtmlReportStaticFiles(directory=_html_root, html=True),
    name="html-reports",
)

# 挂载性能压测报告目录（§3.15·B1，与 perf_report.py 的 PERF_ROOT/PERF_MOUNT 一致）。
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


class _UploadsStaticFiles(StaticFiles):
    """保留普通上传资源，拒绝匿名读取UI截图目录。"""
    async def get_response(self, path, scope):
        normalized = path.replace("\\", "/").lstrip("/")
        if normalized == "ui-screenshots" or normalized.startswith("ui-screenshots/"):
            return Response(status_code=404)
        return await super().get_response(path, scope)


app.mount(
    settings.UPLOAD_PUBLIC_PREFIX,
    _UploadsStaticFiles(directory=settings.UPLOAD_DIR),
    name="uploads",
)


@app.get("/")
async def root():
    return {"message": "AutoTest Platform API", "version": "1.0.0"}


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    # 端口默认 3088，可用 .env 的 PORT / HOST 覆盖。
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )
