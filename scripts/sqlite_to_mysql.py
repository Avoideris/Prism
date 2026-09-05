#!/usr/bin/env python
"""把开发期的 SQLite 库整体搬进 MySQL。

设计原则（都是为了别把数据搬坏）：

1. **默认只体检、不写入**。不带 --apply 就只打印一份报告：每张表多少行、
   目标库对应表在不在、列对不对得上、有多少孤儿行。确认没问题再加 --apply。

2. **绝不改源库**。孤儿行的处理只发生在"读出来之后、写进去之前"的内存里，
   SQLite 文件本身一个字节都不动。所以随便跑多少次 dry-run 都是安全的。

3. **不 import 应用代码**。表结构靠 SQLAlchemy 反射（源库反射真实结构、目标库
   反射 alembic 建出来的结构），因此不需要 SECRET_KEY、不受 .env 位置影响，
   在宿主机和容器里都能跑。

4. **目标库的表结构必须先由 alembic 建好**。这个脚本只搬数据，不建表：
       docker compose up -d mysql
       docker compose run --rm backend alembic upgrade head
   本脚本会跳过 alembic_version 表（版本号归 alembic 管，不是数据）。

为什么需要孤儿行检查：本项目的 SQLite 从来没开 PRAGMA foreign_keys（代码里有明确
注释，级联删除是在应用层用 project_purge / record_purge 做的），所以库里**可能存在**
指向已删父行的子行。MySQL/InnoDB 的外键是真生效的，这些行导进去会直接被拦。

已知精度损失（不影响功能，但要知道）：源库 203 个时间值里有 135 个带微秒，而 alembic
建出来的 MySQL DATETIME 精度是秒（fsp=0），搬过去微秒会被 MySQL 按四舍五入丢掉。
影响面仅限"同一秒内两条记录的先后"，业务上没有依赖这个精度的地方。要保精度得改模型
成 DateTime(fsp=6)，那是产品配置改动，本脚本不碰。

先跑 --orphans-only 可以在 MySQL 还没起来的时候就把源库体检一遍（完全不连目标库）。


用法::

    # 1) 体检（不写入）
    python scripts/sqlite_to_mysql.py \
        --mysql "mysql+pymysql://atp:密码@127.0.0.1:3306/atp?charset=utf8mb4"

    # 2) 真搬（孤儿行的可空外键在写入时置 NULL）
    python scripts/sqlite_to_mysql.py \
        --mysql "mysql+pymysql://atp:密码@127.0.0.1:3306/atp?charset=utf8mb4" \
        --apply --fix-orphans

退出码：0 一切正常；1 有阻断问题（列缺失/表缺失/不可空孤儿/搬完计数不一致）。
"""
from __future__ import annotations

import argparse
import os
from contextlib import nullcontext
import sys
from pathlib import Path

from sqlalchemy import MetaData, create_engine, func, select, text
from sqlalchemy.engine import Engine

# 版本号表由 alembic 维护，不属于业务数据
SKIP_TABLES = {"alembic_version"}

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SQLITE = REPO_ROOT / "backend" / "atp_dev.db"


def log(msg: str = "") -> None:
    print(msg, flush=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="把 SQLite 开发库的数据搬进 MySQL（默认只体检不写入）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--sqlite",
        default=str(DEFAULT_SQLITE),
        help=f"源 SQLite 文件路径（默认 {DEFAULT_SQLITE}）",
    )
    p.add_argument(
        "--mysql",
        default=os.environ.get("MYSQL_URL", ""),
        help=(
            "目标 MySQL 同步 URL，形如 "
            "mysql+pymysql://用户:密码@127.0.0.1:3306/库名?charset=utf8mb4"
            "（也可用环境变量 MYSQL_URL 提供）"
        ),
    )
    p.add_argument("--apply", action="store_true", help="真正写入；不加则只体检")
    p.add_argument(
        "--fix-orphans",
        action="store_true",
        help="把孤儿行的**可空**外键列在写入时置 NULL（不改源库）。不加则孤儿视为阻断",
    )
    p.add_argument(
        "--allow-nonempty",
        action="store_true",
        help="目标表已有数据时仍然插入（默认拒绝，避免主键冲突和重复数据）",
    )
    p.add_argument("--batch", type=int, default=500, help="每批插入行数（默认 500）")
    p.add_argument(
        "--only",
        default="",
        help="只处理这些表，逗号分隔（调试用）",
    )
    p.add_argument(
        "--orphans-only",
        action="store_true",
        help="只体检源库的孤儿行，完全不连目标库（还没建 MySQL 时就能先跑这一步）",
    )
    return p.parse_args()


def reflect(engine: Engine, label: str) -> MetaData:
    md = MetaData()
    md.reflect(bind=engine)
    log(f"[ok] 反射{label}：{len(md.tables)} 张表")
    return md


def find_orphans(src: Engine, src_md: MetaData, tables: list[str]) -> list[dict]:
    """按源库自己的外键定义找孤儿行。

    SQLite 即使不执行外键约束，schema 里也记着外键定义，反射能拿到。
    """
    findings: list[dict] = []
    with src.connect() as conn:
        for tname in tables:
            table = src_md.tables[tname]
            for fk in table.foreign_keys:
                child = fk.parent          # 子表列
                parent = fk.column         # 父表列
                if parent.table.name not in src_md.tables:
                    continue
                # 子列非空、且父表里没有对应值 → 孤儿。
                # 父表必须起别名：自引用外键（menus.parent_id → menus.id）不起别名的话，
                # 子查询和外层查询是同一张表，相关性失效，结果会变成"所有非空行都算孤儿"。
                p_alias = parent.table.alias()
                p_col = p_alias.c[parent.name]
                sub = select(p_col).where(p_col == child)
                stmt = (
                    select(func.count())
                    .select_from(table)
                    .where(child.is_not(None))
                    .where(~sub.exists())
                )
                try:
                    n = conn.execute(stmt).scalar() or 0
                except Exception as exc:  # noqa: BLE001
                    findings.append(
                        {
                            "table": tname,
                            "column": child.name,
                            "ref": f"{parent.table.name}.{parent.name}",
                            "count": -1,
                            "nullable": bool(child.nullable),
                            "error": str(exc)[:120],
                        }
                    )
                    continue
                if n:
                    findings.append(
                        {
                            "table": tname,
                            "column": child.name,
                            "ref": f"{parent.table.name}.{parent.name}",
                            "count": n,
                            "nullable": bool(child.nullable),
                            "error": "",
                        }
                    )
    return findings


def orphan_values(src: Engine, src_md: MetaData, f: dict) -> set:
    """取出某个 (表, 列) 上所有孤儿取值，用于写入时置 NULL。"""
    table = src_md.tables[f["table"]]
    child = table.c[f["column"]]
    parent_table, parent_col = f["ref"].split(".")
    parent = src_md.tables[parent_table].c[parent_col]
    # 同 find_orphans：父表起别名，自引用外键才不会自我关联失效
    p_alias = parent.table.alias()
    p_col = p_alias.c[parent.name]
    sub = select(p_col).where(p_col == child)
    stmt = select(child).distinct().where(child.is_not(None)).where(~sub.exists())
    with src.connect() as conn:
        return {r[0] for r in conn.execute(stmt)}


def main() -> int:
    args = parse_args()

    sqlite_path = Path(args.sqlite)
    if not sqlite_path.is_file():
        log(f"[!!] 源库不存在：{sqlite_path}")
        return 1
    if not args.mysql and not args.orphans_only:
        log("[!!] 必须提供 --mysql（或环境变量 MYSQL_URL）；只想先看孤儿行就加 --orphans-only")
        return 1
    if "+aiomysql" in args.mysql:
        # 本脚本是同步的
        args.mysql = args.mysql.replace("+aiomysql", "+pymysql")
        log("[--] --mysql 里的 +aiomysql 已自动换成 +pymysql（本脚本走同步驱动）")

    log(f"源库：{sqlite_path}  ({sqlite_path.stat().st_size / 1024:.1f} KB)")
    if args.orphans_only:
        log("目标：（--orphans-only：完全不连目标库）")
        args.apply = False
        log("模式：只体检源库孤儿行")
    else:
        log(f"目标：{args.mysql.split('@')[-1]}")
        log(f"模式：{'写入（--apply）' if args.apply else '体检（dry-run，不写入）'}")
    log("")

    src = create_engine(f"sqlite+pysqlite:///{sqlite_path.as_posix()}", future=True)
    src_md = reflect(src, "源库")

    dst = None
    dst_md = None
    if not args.orphans_only:
        dst = create_engine(args.mysql, future=True, pool_pre_ping=True)
        try:
            with dst.connect() as conn:
                ver = conn.execute(text("SELECT VERSION()")).scalar()
            log(f"[ok] 目标库连通，MySQL 版本 {ver}")
        except Exception as exc:  # noqa: BLE001
            log(f"[!!] 连不上目标库：{type(exc).__name__}: {str(exc)[:200]}")
            return 1
        dst_md = reflect(dst, "目标库")

    only = {t.strip() for t in args.only.split(",") if t.strip()}
    tables = [
        t.name
        for t in src_md.sorted_tables
        if t.name not in SKIP_TABLES and (not only or t.name in only)
    ]

    # ---------- 体检 1：表与列的对应关系 ----------
    log("")
    log("=== 表与列检查 ===")
    blocking: list[str] = []
    plan: list[tuple[str, list[str], int]] = []  # (表名, 要搬的列, 源行数)
    dst_ctx = dst.connect() if dst is not None else nullcontext(None)
    with src.connect() as sconn, dst_ctx as dconn:
        for tname in tables:
            stable = src_md.tables[tname]
            n_src = sconn.execute(select(func.count()).select_from(stable)).scalar() or 0
            if dconn is None:
                # --orphans-only：不连目标库，整表原样列入清单，只为后面的孤儿检查提供表名
                log(f"  [--] {tname:<28} 源 {n_src:>6} 行（未与目标库比对）")
                if n_src:
                    plan.append((tname, [c.name for c in stable.columns], n_src))
                continue
            if tname not in dst_md.tables:
                if n_src:
                    blocking.append(f"{tname}：目标库没有这张表，但源库有 {n_src} 行")
                    log(f"  [!!] {tname:<28} 目标库缺表，源库 {n_src} 行 —— alembic 迁到 head 了吗？")
                else:
                    log(f"  [--] {tname:<28} 目标库缺表，但源库是空的，跳过")
                continue
            dtable = dst_md.tables[tname]
            scols = [c.name for c in stable.columns]
            dcols = {c.name for c in dtable.columns}
            shared = [c for c in scols if c in dcols]
            missing_in_dst = [c for c in scols if c not in dcols]
            extra_in_dst = [c for c in dcols if c not in scols]

            n_dst = dconn.execute(select(func.count()).select_from(dtable)).scalar() or 0
            note = ""
            if missing_in_dst:
                # 源里有、目标没有：这些列的数据会丢，属阻断（除非该表本来是空的）
                if n_src:
                    blocking.append(
                        f"{tname}：目标库缺列 {missing_in_dst}，这些数据搬不过去"
                    )
                note += f" 目标缺列={missing_in_dst}"
            if extra_in_dst:
                note += f" 目标多列(将取默认值)={extra_in_dst}"
            if n_dst and not args.allow_nonempty:
                blocking.append(f"{tname}：目标表已有 {n_dst} 行（要覆盖请加 --allow-nonempty）")
                note += f" [目标已有 {n_dst} 行]"

            flag = "[!!]" if (missing_in_dst and n_src) or (n_dst and not args.allow_nonempty) else "[ok]"
            log(f"  {flag} {tname:<28} 源 {n_src:>6} 行 → 目标 {n_dst:>6} 行{note}")
            if n_src:
                plan.append((tname, shared, n_src))

    # ---------- 体检 2：孤儿行 ----------
    log("")
    log("=== 孤儿行检查（源库外键从未被 SQLite 执行，可能有指向空气的引用）===")
    findings = find_orphans(src, src_md, [t for t, _, _ in plan])
    if not findings:
        log("  [ok] 没有孤儿行，外键在 MySQL 上打开也不会被拦")
    for f in findings:
        if f["error"]:
            log(f"  [--] {f['table']}.{f['column']} → {f['ref']} 检查失败：{f['error']}")
            continue
        if f["nullable"]:
            action = "写入时置 NULL" if args.fix_orphans else "阻断（加 --fix-orphans 可置 NULL）"
            level = "[!]" if args.fix_orphans else "[!!]"
        else:
            action = "无法自动修（该列 NOT NULL），需人工决定删行还是补父行"
            level = "[!!]"
        log(f"  {level} {f['table']}.{f['column']} → {f['ref']}：{f['count']} 行孤儿，{action}")
        if not f["nullable"] or not args.fix_orphans:
            blocking.append(
                f"{f['table']}.{f['column']} 有 {f['count']} 行孤儿引用 {f['ref']}"
            )

    # ---------- 汇总 ----------
    total = sum(n for _, _, n in plan)
    log("")
    log(f"=== 汇总：{len(plan)} 张有数据的表，共 {total} 行 ===")

    if blocking:
        log("")
        log("以下问题会阻断写入：")
        for b in blocking:
            log(f"  - {b}")
        if args.apply:
            log("")
            log("[!!] 已中止，一行都没写。请先处理上面的问题。")
            return 1

    if not args.apply:
        log("")
        if args.orphans_only:
            log("这是 --orphans-only 体检，没有连目标库、也没写任何东西。")
            log("下一步：建好 MySQL 并 alembic upgrade head 之后，去掉 --orphans-only 再跑一次全量体检。")
        else:
            log("这是体检模式，什么都没写。确认无误后加 --apply 再跑一次。")
        return 1 if blocking else 0

    # ---------- 真正搬迁 ----------
    fix_map: dict[tuple[str, str], set] = {}
    if args.fix_orphans:
        for f in findings:
            if f["nullable"] and not f["error"] and f["count"]:
                fix_map[(f["table"], f["column"])] = orphan_values(src, src_md, f)

    log("")
    log("=== 开始写入 ===")
    moved: dict[str, int] = {}
    with src.connect() as sconn, dst.begin() as dconn:
        # 关外键检查：搬迁顺序即使不完美也不会被拦；搬完立刻打开并复核
        dconn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            for tname, cols, n_src in plan:
                stable = src_md.tables[tname]
                dtable = dst_md.tables[tname]
                ins = dtable.insert()
                sel = select(*[stable.c[c] for c in cols])
                done = 0
                buf: list[dict] = []
                for row in sconn.execute(sel).mappings():
                    d = dict(row)
                    for col in cols:
                        bad = fix_map.get((tname, col))
                        if bad and d.get(col) in bad:
                            d[col] = None
                    buf.append(d)
                    if len(buf) >= args.batch:
                        dconn.execute(ins, buf)
                        done += len(buf)
                        buf = []
                if buf:
                    dconn.execute(ins, buf)
                    done += len(buf)
                moved[tname] = done
                log(f"  [ok] {tname:<28} 写入 {done:>6} / 源 {n_src:>6} 行")
        finally:
            dconn.execute(text("SET FOREIGN_KEY_CHECKS=1"))

    # ---------- 复核 ----------
    log("")
    log("=== 复核（外键检查已重新打开）===")
    bad = 0
    with dst.connect() as dconn:
        for tname, _, n_src in plan:
            dtable = dst_md.tables[tname]
            n_dst = dconn.execute(select(func.count()).select_from(dtable)).scalar() or 0
            ok = n_dst >= n_src
            if not ok:
                bad += 1
            log(f"  {'[ok]' if ok else '[!!]'} {tname:<28} 目标现有 {n_dst:>6} 行（源 {n_src}）")

    log("")
    if bad:
        log(f"[!!] {bad} 张表行数不对，请人工核对后再上线。")
        return 1
    log("[ok] 全部搬完，行数一致。")
    log("")
    log("接下来还要做的两件事（脚本不碰）：")
    log("  1. SECRET_KEY 必须和原来一致，否则库里已加密的 api_key / 数据库密码解不开；")
    log("     换了新 KEY 就得在界面上把这些 Key 重填一遍。")
    log("  2. backend/uploads 目录（技能源码、产物、知识库文件）要一并搬到新机器/卷上，")
    log("     那些是磁盘文件，不在数据库里。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
