"""数据库连接：URL 拼装 + 「库名留空」这一层的测连结论。"""
from app.services import dbconn
from app.services.dbconn import _probe_only_verdict, build_url

# 注意别 `from ... import test_connection`：它以 test_ 开头，import 进来就会被 pytest
# 当成本模块的测试项收集，然后报 `fixture 'dialect' not found`。走 dbconn.xxx 调用。
_test_connection = dbconn.test_connection


def test_kingbase_uses_registered_postgresql_sqlalchemy_dialect():
    url = build_url(
        "kingbase",
        host="127.0.0.1",
        port=54321,
        username="tester",
        password="p@ss",
        database="demo",
    )
    assert url.startswith("postgresql+psycopg2://")
    assert "kingbase+" not in url
    assert "p%40ss" in url


def test_mainstream_dialect_urls_use_expected_drivers():
    common = dict(host="db.local", port=1234, username="u", password="p", database="d")
    assert build_url("mysql", **common).startswith("mysql+pymysql://")
    assert build_url("postgresql", **common).startswith("postgresql+psycopg2://")
    assert build_url("oracle", **common).startswith("oracle+oracledb://")
    assert build_url("mssql", **common).startswith("mssql+pyodbc://")
    assert build_url("clickhouse", **common).startswith("clickhousedb+connect://")


# ==================== 库名留空 + 默认库全不存在 = 判成功 ====================
#
# PG 系是先认证再查库：能拿到 `database "x" does not exist`，说明网络通、hba 放行、
# 账号密码对。而「库名留空」这个动作本身就是在说"只验主机/端口/账号"——这三层验完了，
# 结论就该是成功。判失败会让配置完全正确的人回头去查密码，而且同一个动作在**有**
# postgres 库的实例上本来就是判成功的，凭"目标实例恰好建了哪些库"翻转结论不成立。
#
# 下面四条一起才是完整口径：新分支绿了，**填了库名的失败**和**认证失败**必须照旧红。
MISSING_DB = 'FATAL:  database "postgres" does not exist'
AUTH_FAILED = 'FATAL:  password authentication failed for user "u"'


class _FakeSock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _stub_tcp(monkeypatch):
    """跳过 TCP 分层诊断：这几条测的是握手之后的判定，不是网络。"""
    monkeypatch.setattr(dbconn.socket, "create_connection", lambda *a, **k: _FakeSock())


def _stub_pg_engine(monkeypatch, error: str):
    """让每次 connect 都抛同一条错误。

    `test_connection` 是在函数体内 `from sqlalchemy import create_engine`，所以要打在
    sqlalchemy 模块上，打 dbconn 的属性是打不到的。
    """
    import sqlalchemy

    class FakeEngine:
        def connect(self):
            raise RuntimeError(error)

        def dispose(self):
            pass

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda *a, **k: FakeEngine())


def _probe(**kw):
    base = dict(
        dialect="postgresql", host="10.0.0.9", port=5432, username="u", password="p", database=""
    )
    base.update(kw)
    return _test_connection(**base)


def test_empty_database_with_no_default_db_is_a_success(monkeypatch):
    _stub_tcp(monkeypatch)
    _stub_pg_engine(monkeypatch, MISSING_DB)

    res = _probe()

    assert res["ok"] is True, f"账号已认过了，不该判失败：{res['message']}"
    assert "请填写实际库名" in res["message"], (
        "「还得填库名」必须在 message 里——note 在前端是弱化一档的灰字，会被忽略"
    )
    note = res.get("note") or ""
    assert "postgres/template1" in note, "试过哪些默认库属于诊断细节，放 note"
    assert MISSING_DB in note, "原始报错要留在 note 里备查"
    assert res["stage"] == "auth"


def test_explicit_database_that_does_not_exist_still_fails(monkeypatch):
    """填了库名就只试它，连不上要如实报红——不能被上面那条新分支顺手漂白。"""
    _stub_tcp(monkeypatch)
    _stub_pg_engine(monkeypatch, 'FATAL:  database "mydb" does not exist')

    res = _probe(database="mydb")

    assert res["ok"] is False
    assert "mydb" in res["message"]


def test_auth_failure_is_still_red_when_database_is_empty(monkeypatch):
    """库名留空时认证失败照旧红：新分支只认「库不存在」这一种错误。"""
    _stub_tcp(monkeypatch)
    _stub_pg_engine(monkeypatch, AUTH_FAILED)

    res = _probe()

    assert res["ok"] is False
    assert "authentication failed" in res["message"]


def test_kingbase_path_reaches_the_same_verdict(monkeypatch):
    """金仓走的是另一条代码路径（官方驱动 + 兼容协议回退），结论必须与上面一致。

    两条路径共用 `_probe_only_verdict`，否则同一件事两份文案、而人只会看见自己
    那台实例走到的那一条。
    """
    import psycopg2

    _stub_tcp(monkeypatch)
    # 官方 ksycopg2 装了但缺原生 DLL —— Windows 上最常见的姿态，走兼容协议回退
    monkeypatch.setattr(dbconn, "_driver_available", lambda name: name != "ksycopg2")

    def boom(*a, **k):
        raise RuntimeError(MISSING_DB)

    monkeypatch.setattr(psycopg2, "connect", boom)

    res = _probe(dialect="kingbase")

    assert res["ok"] is True, res["message"]
    assert res["driver"] == "psycopg2"
    assert "请填写实际库名" in res["message"]
    assert "kingbase/test/security/postgres/template1" in (res.get("note") or "")


def test_both_pg_paths_word_the_verdict_identically(monkeypatch):
    """两条路径的结论必须**逐字**相同。

    人只会看见自己那台实例走到的那一条；同一件事两份文案，等于两个源，必漂。
    """
    import psycopg2

    _stub_tcp(monkeypatch)
    _stub_pg_engine(monkeypatch, MISSING_DB)
    generic = _probe()["message"]

    monkeypatch.setattr(dbconn, "_driver_available", lambda name: name != "ksycopg2")
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(MISSING_DB)))
    kingbase = _probe(dialect="kingbase")["message"]

    assert generic == kingbase


def test_probe_only_verdict_keeps_environment_notes_separate():
    """本机环境问题（官方驱动不可用）是 note，不能挤进结论那句话。"""
    res = _probe_only_verdict(
        ("postgres", "template1"), MISSING_DB, extra_notes=("本机未装 KingbaseES 客户端原生库",)
    )

    assert res["ok"] is True
    assert "KingbaseES" not in res["message"]
    assert "本机未装 KingbaseES 客户端原生库" in res["note"]
    assert MISSING_DB in res["note"]
