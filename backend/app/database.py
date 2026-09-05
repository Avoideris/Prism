"""数据库连接与会话管理。

使用 SQLAlchemy 2.0 异步引擎 + async_sessionmaker。
"""
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

# 异步引擎
# SQLite（本地开发降级方案）不支持连接池参数，需区分处理。
if settings.DATABASE_URL.startswith("sqlite"):
    engine = create_async_engine(
        settings.DATABASE_URL,
        echo=settings.DEBUG,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - 连接级副作用
        """SQLite 并发前置条件：WAL + busy_timeout。

        默认的 rollback journal 下"一个写事务锁全库"，读也会被挡。AI 会话改成
        多个后台生成并行之后，几条 run 收尾写库 + 每 3 秒的会话轮询（看门狗会写）
        必然互相撞上，默认 busy_timeout=0 会**立刻**抛 `database is locked`。
        WAL 让读写不再互斥，busy_timeout 让写-写冲突改成等一会儿而不是当场报错。
        :memory: 库也照设：WAL 在内存库上设不上（会静默保持 memory 模式），无害。
        """
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()
else:
    engine = create_async_engine(
        settings.DATABASE_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_pre_ping=True,
        echo=settings.DEBUG,
    )

# 会话工厂
async_session_maker = async_sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)


class Base(DeclarativeBase):
    """所有模型的基类。"""
    pass


async def get_db() -> AsyncSession:
    """依赖注入：获取数据库会话。

    使用示例:
        @router.get("/users")
        async def list_users(db: AsyncSession = Depends(get_db)):
            ...
    """
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
