"""数据库连接方言适配 + 真实连通性测试。

对应审计偏离「国产 DB 假支持」：原仅做 TCP 端口可达性探测，不加载任何方言驱动，
达梦端口开着即判通。此处按 dialect 拼真实 SQLAlchemy URL，探测到驱动则真连
发 SELECT 1；驱动未安装则诚实回复"驱动未安装"，不诈称成功。

支持的方言：
- mysql        驱动 pymysql / aiomysql（同步用 pymysql）
- kingbase     人大金仓（PG 兼容），驱动 psycopg2
- dm           达梦，驱动 dmPython
- kingdata     金仓系（PG 兼容），驱动 psycopg2
"""
from __future__ import annotations

import importlib.util
from typing import Any

# dialect -> (sqlalchemy 驱动前缀, 需探测的 import 名, 说明)
_DIALECT_DRIVERS: dict[str, tuple[str, str, str]] = {
    "mysql": ("mysql+pymysql", "pymysql", "MySQL 经 pymysql"),
    "kingbase": ("kingbase+psycopg2", "psycopg2", "人大金仓 经 psycopg2（PG 兼容）"),
    "dm": ("dm+dmPython", "dmPython", "达梦 经 dmPython"),
    "kingdata": ("kingdata+psycopg2", "psycopg2", "KingData 经 psycopg2（PG 兼容）"),
}


def _driver_available(import_name: str) -> bool:
    try:
        return importlib.util.find_spec(import_name) is not None
    except Exception:  # noqa: BLE001
        return False


def build_url(dialect: str, *, host: str, port: int, username: str, password: str, database: str) -> str:
    """构造 SQLAlchemy 连接 URL。"""
    prefix, _, _ = _DIALECT_DRIVERS.get(dialect.lower(), ("mysql+pymysql", "pymysql", ""))
    # 密码里若含特殊字符，URL 里需要转义；SQLAlchemy 用 urllib.parse 处理。
    from urllib.parse import quote_plus

    return f"{prefix}://{quote_plus(username)}:{quote_plus(password)}@{host}:{port}/{database}"


def test_connection(
    *, dialect: str, host: str, port: int, username: str, password: str, database: str, timeout: float = 5.0
) -> dict[str, Any]:
    """真实连通性测试：探测驱动 → 真连 SELECT 1。

    :return: {ok: bool, message: str, dialect, driver_installed}.
    """
    dialect = (dialect or "").lower()
    entry = _DIALECT_DRIVERS.get(dialect)
    if not entry:
        return {"ok": False, "message": f"不支持的方言: {dialect}", "driver_installed": False}
    _, driver_import, desc = entry

    if not _driver_available(driver_import):
        return {
            "ok": False,
            "message": f"驱动未安装：{driver_import}（{desc}），请 pip 安装对应驱动后再测连",
            "driver_installed": False,
        }

    url = build_url(dialect, host=host, port=port, username=username, password=password, database=database)
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    engine = None
    try:
        engine = create_engine(url, connect_args={"connect_timeout": int(timeout)}, poolclass=NullPool)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"ok": True, "message": "连接成功", "driver_installed": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"连接失败: {exc}", "driver_installed": True}
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:  # noqa: BLE001
                pass
