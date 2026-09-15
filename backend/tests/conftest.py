"""pytest 配置与 fixtures。"""
import re
from pathlib import Path

import pytest
import pytest_asyncio

#: 前端权威权限词表（唯一权威来源）。
PERMISSIONS_TS = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "config" / "permissions.ts"
)


@pytest.fixture
def sample_case() -> dict:
    return {
        "id": 1,
        "name": "示例接口",
        "method": "GET",
        "url": "/get",
        "request": {"headers": {}},
        "assertions": [{"type": "status_code", "expected": 200}],
        # 提取器不在用例上（§5.35 单源，只认接口资产那份）——这里刻意不放 extractors。
    }


@pytest.fixture(scope="session")
def permission_vocabulary() -> set[str]:
    """`frontend/src/config/permissions.ts` 里的全部权限点。

    放 conftest 是因为**两个测试文件都要用**（RBAC 路由覆盖锁、菜单注册一致性）。
    各自抄一份正则的后果：词表文件一改格式，两份都静默返回空集，
    依赖它的断言集体变成空跑——而"没有权限点被用"永远为真。

    前端目录不存在时返回空集（后端可脱离前端单独部署），调用方自行 `skip`。
    """
    if not PERMISSIONS_TS.exists():
        return set()
    return set(re.findall(r'key:\s*"([^"]+)"', PERMISSIONS_TS.read_text(encoding="utf-8")))


@pytest_asyncio.fixture
async def audit_db(tmp_path, monkeypatch):
    """操作审计（§1.12b）测试用的库 + 会话。

    放 conftest 是因为**三个测试文件都要用**（核心语义 / 查询接口 / 真 app 接线）。
    各自抄一份的代价不只是重复：漏掉 `monkeypatch.setattr` 的那一份会让审计
    **写到开发库 `atp_dev.db` 上去**，而测试照样全绿——这类"看起来测了、
    其实污染了真库"的夹具必须在唯一一处写好。

    **必须替换 `app.database.async_session_maker`**：`write_audit` 是自己开会话的
    （审计刻意不与业务同事务，见 `core/audit.py` 纪律 1），那个会话来自模块级工厂，
    默认指向真正的 `DATABASE_URL`。

    文件库而非 `:memory:`：后者在 aiosqlite 下走 StaticPool，事务隔离是假的
    （"业务回滚没带走审计"这类断言会失去意义）。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
    from app.database import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'audit.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    async with maker() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def read_audits(audit_db):
    """返回一个"读全部审计行"的协程函数（按 id 升序）。

    刻意**另开一个会话**读：`write_audit` 是另开会话写的，本会话的身份映射里
    不会有那些行（`async_session_maker` 是 `expire_on_commit=False`，
    拿旧会话 `db.get()` 只会看到旧快照，断言因此假绿）。

    依赖 `audit_db` 而不是只用模块级工厂：要保证 monkeypatch 已经生效，
    否则这个读会打到真正的 `DATABASE_URL` 上。
    """

    async def _read():
        from sqlalchemy import select

        from app.database import async_session_maker
        from app.models.audit import AuditLog

        async with async_session_maker() as db:
            return list(
                (await db.execute(select(AuditLog).order_by(AuditLog.id.asc())))
                .scalars()
                .all()
            )

    return _read
