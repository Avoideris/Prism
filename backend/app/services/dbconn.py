"""数据库连接方言适配 + 真实连通性测试。

按 dialect 拼真实 SQLAlchemy URL，探测到驱动则真连发 SELECT 1；驱动未安装则诚实回
"驱动未安装"，不诈称成功（不做只探 TCP 端口的假支持）。

支持方言（§3.8）：mysql(pymysql)、kingbase/人大金仓(psycopg2, PG 兼容)、dm 达梦(dmPython)、
postgres(psycopg2)、sqlite(内置)，其它走通用 `dialect+driver://` 形态。
库名留空的口径：不强制填库名（与 Navicat/DBeaver 一致），PG 系依次试默认维护库，
只验证"主机/端口/账号"这一层并在 note 说明。
"""
from __future__ import annotations

import importlib.util
import socket
from typing import Any

# dialect -> (sqlalchemy 驱动前缀, 需探测的 import 名, 说明)
# 未列出的方言走 _build_generic_url 通用形态。
_DIALECT_DRIVERS: dict[str, tuple[str, str, str]] = {
    "mysql": ("mysql+pymysql", "pymysql", "MySQL 经 pymysql"),
    # SQLAlchemy 无内置 kingbase 方言，必须用 postgresql 方言（否则报 Can't load plugin）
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

# 连通性测试在库名留空时依次尝试的候选库。留空不能直接传空：libpq 在 dbname 为空时
# 静默回退成"拿用户名当库名"，会报 `database "<用户名>" does not exist`，把"没填"伪装成"填错"。
_DEFAULT_PROBE_DATABASES: dict[str, tuple[str, ...]] = {
    # KingbaseES 按兼容模式初始化，PG 模式下常见 kingbase / test / security；
    # postgres 库在金仓下不一定存在，故排在后面，template1 兜底。
    "kingbase": ("kingbase", "test", "security", "postgres", "template1"),
    "postgres": ("postgres", "template1"),
    "postgresql": ("postgres", "template1"),
}


def _probe_databases(dialect: str, database: str | None) -> tuple[str, ...]:
    """测连要尝试的库名序列。

    填了库名就只试它（失败要如实报「这个库连不上」，不能偷偷换个库连成功）；
    留空才走默认候选。
    """
    name = (database or "").strip()
    if name:
        return (name,)
    return _DEFAULT_PROBE_DATABASES.get(_normalize_dialect(dialect), ())


def _is_missing_database_error(message: str) -> bool:
    """这条错误是不是「库不存在」。

    只有库不存在才值得换下一个候选库重试；认证失败、pg_hba 拒绝、网络问题换库
    也一样，继续试只会把同一条错误刷几遍、还把耗时乘上候选个数。
    """
    lowered = (message or "").lower()
    return "does not exist" in lowered and "database" in lowered


def _probe_only_verdict(
    candidates: tuple[str, ...], last_error: str, extra_notes: tuple[str, ...] = ()
) -> dict[str, Any]:
    """库名留空、且候选默认库一个都不存在时的结论：判成功。

    PG 系是先认证、再查库：能走到 `database "..." does not exist` 说明网络通、hba 放行、账号密码对，
    而"库名留空"本身就是只验主机/端口/账号（Navicat/DBeaver 同口径）。判失败会误导配置正确的人。

    "还得填库名"写进 message 而非 note（note 被前端弱化成灰字）；候选库/原始报错降到 note。
    message 只留一句（绿色分支 line-clamp，句子一长末尾会被剪，别往 message 里加句子）。
    ``stage`` 成功时表最远验证到的阶段、失败时表出错阶段，靠 ``ok`` 区分。
    """
    probed = "/".join(candidates)
    notes = [
        n
        for n in (
            f"已试默认库 {probed}，本实例都没有",
            *extra_notes,
            f"探测默认库时的原始报错：{last_error}",
        )
        if n
    ]
    return {
        "ok": True,
        "message": (
            "主机/端口/账号已验证；库名与库内权限未验证 —— "
            "要用它跑 SQL 断言/清理，请填写实际库名后再测一次"
        ),
        "driver_installed": True,
        "stage": "auth",
        "note": "；".join(notes) or None,
    }


def _driver_available(import_name: str) -> bool:
    """驱动是否可用。不能只用 find_spec：扩展模块缺原生 DLL 时 find_spec 照样返回 spec、
    直到真 import 才炸，会把"装了但用不了"误报成"能用"。"""
    try:
        if importlib.util.find_spec(import_name) is None:
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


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


def sql_connect_args(url: str, timeout: int = 10) -> dict[str, Any]:
    """按连接串方言给出它的 DBAPI 认得的连接超时参数。

    各 DBAPI 超时参数名不统一（pymysql/psycopg2 用 connect_timeout、pyodbc 用 timeout、
    sqlite3/oracledb/dmPython 不收）。无脑塞会当场 TypeError。未知方言返回空 dict（宁可无超时也别连不上）。
    """
    scheme = str(url or "").split("://", 1)[0].split("+", 1)[0].lower()
    if scheme in {"mysql", "postgres", "postgresql"}:
        return {"connect_timeout": int(timeout)}
    if scheme == "mssql":
        return {"timeout": int(timeout)}
    return {}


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

    # 先做 TCP 分层诊断，把"不可达"从网络/端口/账号/库名里区分出来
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

    # 人大金仓优先官方 ksycopg2；Windows wheel 可能缺 KCI 原生 DLL，缺则记原因并回退 psycopg2 兼容协议。
    if dialect == "kingbase":
        official_error = ""
        # 库名留空时依次试默认候选库，只验证「主机/端口/账号」这一层。
        candidates = _probe_databases(dialect, database)
        probed_default = not (database or "").strip()
        # 连到默认库时要如实说明验证到哪一层，别让用户以为配置里的库已经验过。
        scope_note = (
            f"未填库名，已连默认库 {{db}} 验证主机/端口/账号；库名与库内权限未验证"
            if probed_default
            else ""
        )

        if _driver_available("ksycopg2"):
            for cand in candidates:
                official_conn = None
                try:
                    import ksycopg2

                    official_conn = ksycopg2.connect(
                        host=host,
                        port=int(port),
                        user=username,
                        password=password,
                        database=cand,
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
                        "database": cand,
                        "note": scope_note.format(db=cand) or None,
                    }
                except ImportError as exc:
                    # 扩展模块缺原生依赖（libkci.dll）时才炸，是本机环境缺件、与目标库连通无关
                    official_error = f"本机未装 KingbaseES 客户端原生库（{exc}）"
                    break  # import 失败与试哪个库无关，不必再试
                except Exception as exc:  # noqa: BLE001
                    official_error = str(exc).strip()
                    # 只有「库不存在」才值得换下一个候选；认证失败/网络问题换库也一样，
                    # 继续试只会把同一条错误刷几遍。
                    if not _is_missing_database_error(official_error):
                        break
                finally:
                    if official_conn is not None:
                        try:
                            official_conn.close()
                        except Exception:  # noqa: BLE001
                            pass

        import psycopg2

        last_error = ""
        for cand in candidates:
            try:
                conn = psycopg2.connect(
                    host=host,
                    port=int(port),
                    user=username,
                    password=password,
                    dbname=cand,
                    connect_timeout=int(timeout),
                )
                try:
                    with conn.cursor() as cursor:
                        cursor.execute("SELECT 1")
                        cursor.fetchone()
                finally:
                    conn.close()
                suffix = "" if not official_error else "（官方驱动不可用，已自动回退）"
                notes = [n for n in (scope_note.format(db=cand) if probed_default else "", official_error) if n]
                return {
                    "ok": True,
                    "message": f"连接成功（psycopg2 PostgreSQL 兼容协议）{suffix}",
                    "driver_installed": True,
                    "driver": "psycopg2",
                    "stage": "query",
                    "database": cand,
                    "note": "；".join(notes) or None,
                }
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc).strip()
                if not _is_missing_database_error(last_error):
                    break

        text_error = last_error
        lowered = text_error.lower()
        if "password authentication failed" in lowered or "authentication failed" in lowered:
            hint = "账号或密码错误"
            stage = "auth"
        elif _is_missing_database_error(text_error):
            if probed_default:
                # 候选库全不存在但账号已认过（兼容协议先认证再查库），判成功，详见 _probe_only_verdict
                verdict = _probe_only_verdict(
                    candidates, text_error, extra_notes=(official_error,) if official_error else ()
                )
                verdict["driver"] = "psycopg2"
                return verdict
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
        # 官方驱动不可用是本机环境问题、非本次失败原因，降级为 note
        return {
            "ok": False,
            "message": f"{hint}：{text_error}",
            "driver_installed": True,
            "driver": "psycopg2",
            "stage": stage,
            "note": official_error or None,
        }

    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    # 达梦 dmPython 是 DBAPI，不注册 SQLAlchemy dm 方言，直接经 DBAPI 执行 SELECT 1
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

    # 各 DBAPI 超时参数名不统一，强塞 connect_timeout 会把"参数错误"误报成"不可达"
    connect_args: dict[str, Any] = {}
    if dialect in {"mysql", "postgres", "postgresql", "kingbase"}:
        connect_args["connect_timeout"] = int(timeout)
    elif dialect == "mssql":
        connect_args["timeout"] = int(timeout)

    # PG 系同吃"库名留空→拿用户名当库名"，照 kingbase 试默认候选库；其它方言返回原值
    candidates = _probe_databases(dialect, database) or ((database or "").strip(),)
    probed_default = not (database or "").strip() and len(candidates) > 0 and candidates[0] != ""

    last_exc = ""
    for cand in candidates:
        engine = None
        try:
            url = build_url(
                dialect, host=host, port=port, username=username, password=password, database=cand
            )
            engine = create_engine(url, connect_args=connect_args, poolclass=NullPool)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            note = (
                f"未填库名，已连默认库 {cand} 验证主机/端口/账号；库名与库内权限未验证"
                if probed_default
                else None
            )
            return {
                "ok": True,
                "message": "连接成功",
                "driver_installed": True,
                "database": cand,
                "note": note,
            }
        except Exception as exc:  # noqa: BLE001
            last_exc = str(exc).strip()
            if not _is_missing_database_error(last_exc):
                break
        finally:
            if engine is not None:
                try:
                    engine.dispose()
                except Exception:  # noqa: BLE001
                    pass

    if probed_default and _is_missing_database_error(last_exc):
        # 库名留空 + 候选默认库全不存在 = 主机/端口/账号已验证，判成功。两条 PG 路径共用这一份结论。
        return _probe_only_verdict(candidates, last_exc)
    return {
        "ok": False,
        "message": f"驱动已安装，但连接失败（{desc}）：{last_exc}",
        "driver_installed": True,
    }
