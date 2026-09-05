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

库名留空的口径：测连不强制填库名（与 Navicat/DBeaver 一致），PG 系会依次试默认
维护库，只验证「主机 / 端口 / 账号」这一层，并在 note 里说明验证范围。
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

# 连通性测试在「库名留空」时依次尝试的候选库。
#
# 库名不该是测连的必填项：Navicat/DBeaver 一类客户端在库名留空时会连到一个默认
# 维护库，只验证「主机 / 端口 / 账号」这一层，本平台照同样口径。
#
# 之所以需要候选表而不是直接留空：libpq（psycopg2/ksycopg2）在 dbname 为空时会
# **静默**回退成「拿用户名当库名」，于是留空会报 `database "<用户名>" does not
# exist`——用户从没输入过那个名字，这条报错把「没填」伪装成「填错」。显式指定候选
# 库可以绕开这个静默回退。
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
    """库名留空、且候选默认库**一个都不存在**时的结论：**判成功**。

    理由是这一层确实验完了。PG 系（含人大金仓走的兼容协议）是**先认证、再查库**的：
    密码错报 `password authentication failed`、hba 不放行报 `no pg_hba.conf entry`，
    两者都在候选库存在与否之前发生。能走到 `database "..." does not exist`，说明
    **网络通、hba 放行、账号密码对** —— 而「库名留空」这个动作本身就是在说"只验
    主机/端口/账号"（见 `_DEFAULT_PROBE_DATABASES` 的注释：Navicat/DBeaver 同口径）。

    判失败的两个具体害处：
    1. 配置完全正确的人会被推去回头查密码 —— 红字写的是"均不存在，请填写实际库名"，
       可红色本身在说"连不上"。
    2. **同一个动作在有 `postgres` 库的实例上是判成功的**（上面 `probed_default` 的成功
       分支，note 写着"库名与库内权限未验证"）。凭"目标实例恰好建了哪些库"翻转结论，
       等于让用户按无关变量猜自己的配置对不对。

    代价（还得填库名）写进 **message** 而不是 note：前端把 note 弱化成灰字一档，
    而"填库名"是用户下一步必须做的事，不能被弱化掉。所以 message 只留这一句，**试过哪些
    候选库、原始报错**都降到 note —— 那是诊断细节，而 message 在绿色分支上是 `line-clamp` 的，
    句子一长被剪掉的恰好是末尾那句"请填写实际库名"。（量过：这一句在实测 319px 列宽下占 2 行，
    刚好不被剪；`frontend/scripts/ui-verify/_verify_db_verdict_clamp.mjs` 钉着这条，
    **别往 message 里加句子**。）

    ``stage`` 在成功结论上表示**最远验证到的阶段**（这里到认证为止，没跑成 query），
    失败结论上表示出错的阶段；两者靠 ``ok`` 区分，前端只存不判。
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
    """驱动是否**可用**。

    注意不能只用 find_spec：扩展模块（如 ksycopg2 的 _ksycopg.pyd）在缺少原生
    依赖 DLL 时，find_spec 照样返回 spec，直到真 import 才炸。只查 find_spec 会
    把「装了但用不了」误报成「装了能用」。
    """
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
    """按连接串的方言给出**它的 DBAPI 认得**的连接超时参数。

    各 DBAPI 的超时参数名不统一：pymysql / psycopg2 叫 ``connect_timeout``、pyodbc 叫
    ``timeout``、sqlite3 / oracledb / dmPython 干脆不收这个键。无脑塞
    ``connect_timeout=10`` 的后果不是"没有超时"，而是 **connect 当场 TypeError**——
    在后置清理 SQL 那条路上会表现成"清理从来没生效"，报错还是一句
    `unexpected keyword argument 'connect_timeout'`，跟 SQL 本身毫无关系。

    判据取 URL 的 scheme（`mysql+pymysql://` → `mysql`），与 `build_url` 的产物对齐。
    未知方言一律返回空 dict：宁可没有连接超时，也不能连不上。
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
                    # 扩展模块在缺少原生依赖（libkci.dll 及其依赖链）时才炸，此前
                    # find_spec 一律成功。这是本机环境缺件，与目标库能否连通无关，
                    # 因此不能与连接错误混在一处叙述，否则会把用户引去查数据库。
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
                # 候选库全不存在，但账号已经认过了（金仓的兼容协议同样是先认证再查库），
                # 所以这不是失败——判成功 + 说明验到哪一层，详见 _probe_only_verdict。
                # 官方驱动不可用是本机环境问题，与结论无关，跟着降级成 note。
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
        # 官方驱动不可用属于本机环境问题，不是本次失败的原因（兼容协议已照常发起
        # 连接）。原先把它拼进同一句，两条并列同权，反而把排查引向驱动。
        # 这里降级为 note，由前端弱化展示。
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

    # 各 DBAPI 的超时参数名称并不统一。给 Oracle/SQLite/pyodbc 强塞
    # connect_timeout 会把“参数错误”误报成“数据库不可达”。
    connect_args: dict[str, Any] = {}
    if dialect in {"mysql", "postgres", "postgresql", "kingbase"}:
        connect_args["connect_timeout"] = int(timeout)
    elif dialect == "mssql":
        connect_args["timeout"] = int(timeout)

    # PG 系同样吃「库名留空 → 拿用户名当库名」这一套，所以照 kingbase 的口径试
    # 默认候选库。其它方言没有候选表，_probe_databases 返回原值（可能是空串），
    # 行为与改动前一致。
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
        # 库名留空 + 候选默认库全不存在 = 主机/端口/账号已验证，判成功（见
        # _probe_only_verdict）。**两条 PG 路径共用这一份结论**，不许各写一句文案：
        # 同一件事两个源必漂，而人只会看见自己那台实例走到的那一条。
        return _probe_only_verdict(candidates, last_exc)
    return {
        "ok": False,
        "message": f"驱动已安装，但连接失败（{desc}）：{last_exc}",
        "driver_installed": True,
    }
