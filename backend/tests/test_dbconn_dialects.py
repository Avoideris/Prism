from app.services.dbconn import build_url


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
