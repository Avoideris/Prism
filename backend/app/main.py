"""FastAPI 应用主入口。"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.v1 import (
    ai,
    auth,
    ci,
    config as config_api,
    dashboard,
    elements,
    execution,
    knowledge,
    notify,
    perf,
    projects,
    reports,
    skills,
    suites,
    system,
    testdesign,
)
import app.models  # noqa: F401  确保所有模型注册到 metadata
from app.config import settings
from app.core.exceptions import register_exception_handlers
from app.database import Base, engine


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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时自动建表 + 幂等自举默认菜单/默认 admin（本地开发/SQLite 降级方案）。

    生产环境应改用 Alembic 迁移，不依赖 create_all。
    自举仅注入菜单与 admin（开箱可登录、动态菜单即生效），
    示例项目/接口/用例仍需手动 `python -m app.seed` 生成。

    启动时还会清扫上次进程遗留的「处理中」AI 会话：进程被杀时流式生成器不会跑完，
    终态永远写不进库，会话就永久卡在 processing。启动清扫把它改判为事实原因。
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # create_all 只建新表，不会给已存在的表补列。开发期模型加字段后
        # 老库会缺列导致查询报错，这里按 PRAGMA 比对后就地 ALTER 自愈。
        await conn.run_sync(_heal_missing_columns)
    # 幂等自举默认菜单 + 默认 admin（admin 密码取 ADMIN_INIT_PASSWORD 或 admin123）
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
    yield


async def _sweep_stuck_generations() -> None:
    """把上个进程遗留的 processing 会话改判为 failed，并写明真实原因。

    只在启动时跑一次，改的是**别的进程**留下的记录——本进程此刻还没有任何生成在跑，
    因此不存在误伤正在进行的生成。失败不阻断启动。
    """
    from sqlalchemy import update as sa_update

    from app.database import async_session_maker
    from app.models.ai import ChatSession

    try:
        async with async_session_maker() as db:
            result = await db.execute(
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

# 注册异常处理
register_exception_handlers(app)

# 注册路由
app.include_router(auth.router, prefix=settings.API_V1_PREFIX)
app.include_router(projects.router, prefix=settings.API_V1_PREFIX)
app.include_router(dashboard.router, prefix=settings.API_V1_PREFIX)
app.include_router(testdesign.router, prefix=settings.API_V1_PREFIX)
app.include_router(config_api.router, prefix=settings.API_V1_PREFIX)
app.include_router(system.router, prefix=settings.API_V1_PREFIX)
app.include_router(execution.router, prefix=settings.API_V1_PREFIX)
app.include_router(ai.router, prefix=settings.API_V1_PREFIX)
app.include_router(suites.router, prefix=settings.API_V1_PREFIX)
app.include_router(notify.router, prefix=settings.API_V1_PREFIX)
app.include_router(perf.router, prefix=settings.API_V1_PREFIX)
app.include_router(elements.router, prefix=settings.API_V1_PREFIX)
app.include_router(ci.router, prefix=settings.API_V1_PREFIX)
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
