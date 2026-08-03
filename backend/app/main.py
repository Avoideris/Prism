"""FastAPI 应用主入口。"""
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
from app.config import settings
from app.core.exceptions import register_exception_handlers
from app.database import Base, engine
import app.models  # noqa: F401  确保所有模型注册到 metadata


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时自动建表（本地开发/SQLite 降级方案）。

    生产环境应改用 Alembic 迁移，不依赖 create_all。
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield


app = FastAPI(
    title=settings.APP_NAME,
    debug=settings.DEBUG,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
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
import os

from app.services.allure import ALLURE_ROOT as _allure_root

os.makedirs(_allure_root, exist_ok=True)
app.mount(
    "/allure-reports",
    StaticFiles(directory=_allure_root, html=True),
    name="allure-reports",
)

# 上传文件静态服务（AI 对话附件、skills 产物等场景复用同一挂载点）
import os as _os  # noqa: E402
_os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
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
