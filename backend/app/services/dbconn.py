"""数据库连接方言适配 + 真实连通性测试。

对应审计偏离「国产 DB 假支持」：原仅做 TCP 端口可达性探测，不加载任何方言驱动，
达梦端口开着即判通。此处按 dialect 拼真实 SQLAlchemy URL，探测到驱动则真连
发 SELECT 1；驱动未安装则诚实回复"驱动未安装"，不诈称成功。

支持的方言（基线 §3.8：Kingbase(人大金仓) / 达梦 DM / MySQL，及其它主流连接）：
- mysql        驱动 pymysql / aiomysql（同步用 pymysql）
- kingbase     人大金仓（PG 兼容），驱动 psycopg2
                 注：原文「kingdata」系笔误，与「人大金仓」记为同一目标，已合并。
- dm           达梦，驱动 dmPython
- postgres     PostgreSQL 及 PG 兼容库，驱动 psycopg2
- sqlite       SQLite，Python 内置
- 其它         走通用 SQLAlchemy URL 形态 `dialect+driver://...`，按需安装驱动
"""
from __future__ import annotations

import importlib.util
import socket
from typing import Any

# dialect -> (sqlalchemy 驱动前缀, 需探测的 import 名, 说明)
# 未列出的方言走 _build_generic_url 通用形态。
_DIALECT_DRIVERS: dict[str, tuple[str, str, str]] = {
    "mysql": ("mysql+pymysql", "pymysql", "MySQL 经 pymysql"),
    # KingbaseES 提供 PostgreSQL 兼容协议。SQLAlchemy 本身没有内置
    # ``kingbase`` 方言，因此必须使用它已注册的 postgresql 方言；否则即使
    # psycopg2 已安装，也会报 Can't load plugin: sqlalchemy.dialects:kingbase。
    "kingbase": ("postgresql+psycopg2", "psycopg2", "人大金仓 经 psycopg2（PG 兼容）"),
    # 兼容历史笔误 kingdata：归并到人大金仓同一目标
    "kingdata": ("postgresql+psycopg2", "psycopg2", "人大金仓 经 psycopg2（PG 兼容）"),
    "dm": ("dm+dmPython", "dmPython", "达梦 经 dmPython"),
    "postgres": ("postgresql+psycopg2", "psycopg2", "PostgreSQL 经 psycopg2"),
    "postgresql": ("postgresql+psycopg2", "psycopg2", "PostgreSQL 经 psycopg2"),
    "sqlite": ("sqlite://", "sqlite3", "SQLite 内置驱动"),
    "oracle": ("oracle+oracledb", "oracledb", "Oracle 经 oracledb"),
    "mssql": ("mssql+pyodbc", "pyodbc", "SQL Server 经 pyodbc"),
    "clickhouse": ("clickhousedb+connect", "clickhouse_connect", "ClickHouse 经 clickhouse-connect"),
}

# 已知但需「PG 兼容」类方言的默认驱动探测名（用于通用回退时的探测）
_GENERIC_PG_DIALECTS = {"kingbase", "kingdata", "postgres", "postgresql"}


def _driver_available(import_name: str) -> bool:
    try:
        return importlib.util.find_spec(import_name) is not None
    except Exception:  # noqa: BLE001
        return False


def _normalize_dialect(dialect: str) -> str:
    """统一方言名（含历史笔误归并）。"""
    d = (dialect or "").lower().strip()
    # kingdata 是笔误，归并到人大金仓 kingbase
    return "kingbase" if d == "kingdata" else d


def build_url(dialect: str, *, host: str, port: int, username: str, password: str, database: str) -> str:
    """构造 SQLAlchemy 连接 URL。

    - 已知方言走 _DIALECT_DRIVERS 的预设前缀。
    - 未知方言（其它主流连接）按 `dialect+driver://...` 通用形态构造；driver 缺省时仅用 dialect。
    """
    from urllib.parse import quote_plus

    dialect = _normalize_dialect(dialect)
    entry = _DIALECT_DRIVERS.get(dialect)
    if entry:
        prefix, _, _ = entry
    else:
        # 通用形态：支持诸如 "mongo+ pymongo" / "redis" 等其它主流连接
        # 若 dialect 本身含 "+"（已指定 driver）则原样使用。
        prefix = dialect if "+" in dialect else dialect
    # SQLite 走文件路径，不带 host:port
    if dialect == "sqlite":
        return f"sqlite:///{database or ':memory:'}"
    url = f"{prefix}://{quote_plus(username)}:{quote_plus(password)}@{host}:{port}/{database}"
    if dialect == "mssql":
        # pyodbc 不会自动选择 Windows 上的 ODBC 驱动；优先使用已安装的
        # Microsoft 驱动，找不到时保留 SQL Server 兼容名称，让错误可诊断。
        try:
            import pyodbc
            drivers = pyodbc.drivers()
            preferred = next((d for d in reversed(drivers) if "SQL Server" in d), "SQL Server")
            url += f"?driver={quote_plus(preferred)}"
        except Exception:  # noqa: BLE001
            url += "?driver=SQL+Server"
    return url


def test_connection(
    *, dialect: str, host: str, port: int, username: str, password: str, database: str, timeout: float = 5.0
) -> dict[str, Any]:
    """真实连通性测试：探测驱动 → 真连 SELECT 1。

    :return: {ok: bool, message: str, dialect, driver_installed}.
    """
    dialect = _normalize_dialect(dialect)
    entry = _DIALECT_DRIVERS.get(dialect)
    if entry:
        _, driver_import, desc = entry
    else:
        # 通用方言：用 dialect 名作 import 探测（如 "pymongo" / "redis" 等），
        # 仅在不被支持时给出诚实提示；这里 driver_import 仅作尽力探测。
        driver_import = dialect.split("+")[-1] if "+" in dialect else dialect
        desc = f"其它主流连接（{dialect}），需安装对应驱动后真连"
    if not _driver_available(driver_import):
        return {
            "ok": False,
            "message": f"驱动未安装：{driver_import}（{desc}），请 pip 安装对应驱动后再测连",
            "driver_installed": False,
        }

    # 先做 TCP 分层诊断。驱动连接异常往往都被前端压成“不可达”，导致网络、
    # 端口、账号、库名完全无法区分；这里先明确网络层是否可达。
    if dialect != "sqlite":
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                pass
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "message": f"TCP 不可达：无法连接 {host}:{port}（{exc}）。请检查 IP、端口、防火墙和数据库监听地址。",
                "driver_installed": True,
                "stage": "tcp",
            }

    # 人大金仓优先尝试官方 ksycopg2；Windows 官方 wheel 可能缺少 KCI 原生 DLL，
    # 此时记录原因并自动回退 psycopg2 的 PostgreSQL 兼容协议。
    if dialect == "kingbase":
        official_error = ""
        if _driver_available("ksycopg2"):
            official_conn = None
            try:
                import ksycopg2

                official_conn = ksycopg2.connect(
                    host=host,
                    port=int(port),
                    user=username,
                    password=password,
                    database=database,
                    connect_timeout=int(timeout),
                )
                with official_conn.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    cursor.fetchone()
                return {
                    "ok": True,
                    "message": "连接成功（人大金仓官方 ksycopg2 驱动）",
                    "driver_installed": True,
                    "driver": "ksycopg2",
                    "stage": "query",
                }
            except Exception as exc:  # noqa: BLE001
                official_error = str(exc)
            finally:
                if official_conn is not None:
                    try:
                        official_conn.close()
                    except Exception:  # noqa: BLE001
                        pass

        try:
            import psycopg2

            conn = psycopg2.connect(
                host=host,
                port=int(port),
                user=username,
                password=password,
                dbname=database,
                connect_timeout=int(timeout),
            )
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    cursor.fetchone()
            finally:
                conn.close()
            suffix = "" if not official_error else "；官方驱动不可用，已自动回退兼容驱动"
            return {
                "ok": True,
                "message": f"连接成功（psycopg2 PostgreSQL 兼容协议）{suffix}",
                "driver_installed": True,
                "driver": "psycopg2",
                "stage": "query",
            }
        except Exception as exc:  # noqa: BLE001
            text_error = str(exc).strip()
            lowered = text_error.lower()
            if "password authentication failed" in lowered or "authentication failed" in lowered:
                hint = "账号或密码错误"
                stage = "auth"
            elif "does not exist" in lowered and "database" in lowered:
                hint = "数据库名不存在"
                stage = "database"
            elif "no pg_hba.conf entry" in lowered:
                hint = "服务端未授权当前客户端 IP（检查 sys_hba.conf/pg_hba.conf）"
                stage = "access"
            elif "ssl" in lowered:
                hint = "SSL 配置不匹配"
                stage = "ssl"
            else:
                hint = "TCP 已连通，但数据库握手或查询失败"
                stage = "connect"
            official_note = f"；官方 ksycopg2：{official_error}" if official_error else ""
            return {
                "ok": False,
                "message": f"{hint}：{text_error}{official_note}",
                "driver_installed": True,
                "driver": "psycopg2",
                "stage": stage,
            }

    url = build_url(dialect, host=host, port=port, username=username, password=password, database=database)
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    # 达梦官方 dmPython 是 DBAPI，并不随驱动包注册 SQLAlchemy ``dm`` 方言。
    # 直接通过 DBAPI 执行 SELECT 1，避免把“驱动已安装”误报成方言缺失。
    if dialect == "dm":
        conn = None
        try:
            import dmPython
            conn = dmPython.connect(
                user=username,
                password=password,
                server=host,
                port=int(port),
                login_timeout=int(timeout),
            )
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            return {"ok": True, "message": "连接成功", "driver_installed": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"驱动已安装，但连接失败（{desc}）：{exc}", "driver_installed": True}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    engine = None
    try:
        # 各 DBAPI 的超时参数名称并不统一。给 Oracle/SQLite/pyodbc 强塞
        # connect_timeout 会把“参数错误”误报成“数据库不可达”。
        connect_args: dict[str, Any] = {}
        if dialect in {"mysql", "postgres", "postgresql", "kingbase"}:
            connect_args["connect_timeout"] = int(timeout)
        elif dialect == "mssql":
            connect_args["timeout"] = int(timeout)
        engine = create_engine(url, connect_args=connect_args, poolclass=NullPool)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"ok": True, "message": "连接成功", "driver_installed": True}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "message": f"驱动已安装，但连接失败（{desc}）：{exc}",
            "driver_installed": True,
        }
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:  # noqa: BLE001
                pass
