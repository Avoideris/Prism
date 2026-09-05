"""一次性排查：人大金仓连接为什么失败。

只读诊断，不打印密码本身。做三件事：
1) 复现 database 为空时 libpq 的行为（会退化成拿用户名当库名）
2) 逐个试 KingbaseES 常见默认库，找出能握手成功的
3) 连上后列出服务端真实库名清单

用法（仓根 venv）：venv\\Scripts\\python.exe backend\\scripts\\diag_kingbase_conn.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.crypto import decrypt  # noqa: E402

row = sqlite3.connect(str(BACKEND / "atp_dev.db")).execute(
    "select dialect,host,port,username,password,database from db_connections order by id limit 1"
).fetchone()
dialect, host, port, user, enc_pwd, database = row
pwd = decrypt(enc_pwd) if enc_pwd else ""
print(f"[row] dialect={dialect} host={host} port={port} user={user} database={database!r} pwd_len={len(pwd)}")

import psycopg2  # noqa: E402


def probe(dbname, label):
    try:
        conn = psycopg2.connect(
            host=host, port=int(port), user=user, password=pwd, dbname=dbname, connect_timeout=8
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[{label}] dbname={dbname!r} -> FAIL {type(exc).__name__}: {str(exc).strip()}")
        return None
    print(f"[{label}] dbname={dbname!r} -> OK")
    return conn


# 1) 复现平台当前行为
probe(database, "repro-empty")

# 2) KingbaseES 常见默认库 + PG 默认库
conn = None
for cand in ("test", "security", "kingbase", "postgres", "template1", "template0", "SYSTEM"):
    conn = probe(cand, "candidate")
    if conn is not None:
        break

# 3) 列出真实库名
if conn is not None:
    try:
        with conn.cursor() as cur:
            for sql in ("select datname from sys_database order by 1", "select datname from pg_database order by 1"):
                try:
                    cur.execute(sql)
                    print(f"[databases via {sql.split()[3]}]", [r[0] for r in cur.fetchall()])
                    break
                except Exception as exc:  # noqa: BLE001
                    conn.rollback()
                    print(f"  ({sql.split()[3]} 不可用: {str(exc).strip()[:80]})")
            cur.execute("select version()")
            print("[version]", cur.fetchone()[0][:160])
    finally:
        conn.close()
else:
    print("[!] 没有任何候选库能连上")

# 4) 官方 ksycopg2 的真实报错原文
try:
    import ksycopg2  # noqa: F401

    print("[ksycopg2] import OK")
except Exception as exc:  # noqa: BLE001
    print(f"[ksycopg2] import FAIL {type(exc).__name__}: {exc}")
