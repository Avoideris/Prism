"""参数化数据集（§3.7）的解析、归一化与取数——数据管理页与执行引擎的唯一实现口。

数据集 = 列 + 行，对应 pytest 参数化：列 → argnames（用例里写 ``${列名}``），行 → argvalues（一行=一个测试项）。
行带两个编译成 pytest mark 的开关：enabled=False → skip（仍作为测试项出现），expect_fail=True → xfail。

存储形态（ParamDataset.columns / rows 两个 Text 列，JSON 字符串）：
    columns: [{"name": "username", "description": "账号"}]
    rows:    [{"id": 1, "values": {...}, "enabled": true, "expect_fail": false, "note": "..."}]
行 id 由 :func:`normalize` 补齐并保证唯一（用例侧 param_row_ids 靠它指向，靠下标会插行时错位）。

本模块只碰纯数据（唯一例外是 :func:`fetch_sql_rows` 要连被测库），API 层与执行引擎共用同一份解析。
"""
from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

# 单个数据集最多驱动的行数（全局硬上限）。防一份脏数据把一次执行放大成上千条用例。
# 数据集自己的 max_rows 只能把它调**小**，不能突破。
PARAM_MAX_ROWS = 200

# 列名必须能当 ``${列名}`` 用：含 $ { } 或空白就渲染不出来，空名也不行。
_BAD_COLUMN_CHARS = re.compile(r"[\s${}]")

# SELECT-only 守卫：去掉注释后的首个关键字。with 放行（CTE 也是查询）。
_SQL_LEADING_KEYWORD = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_SQL_LINE_COMMENT = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


# ==================== 值与结构归一化 ====================
def to_text(value: Any) -> str:
    """数据行的值统一转文本：${var} 替换与请求头/查询串都只吃字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _jload(raw: Any, default: Any) -> Any:
    """容错解析：str 走 json.loads，已是对象则原样返回，脏数据降级为 default。"""
    if raw is None:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return default


def validate_column_name(name: Any) -> str | None:
    """校验单个列名，合法返回 None，非法返回中文原因。"""
    text = "" if name is None else str(name).strip()
    if not text:
        return "列名不能为空"
    if _BAD_COLUMN_CHARS.search(text):
        return f"列名「{text}」不能包含空格或 $ {{ }} —— 用例里要以 ${{{text}}} 的形式引用它"
    return None


def validate_columns(columns: list[dict] | None) -> list[str]:
    """校验列定义，返回全部错误原因（空列表 = 合法）。"""
    errors: list[str] = []
    seen: set[str] = set()
    for col in columns or []:
        name = (col or {}).get("name") if isinstance(col, dict) else col
        err = validate_column_name(name)
        if err:
            errors.append(err)
            continue
        text = str(name).strip()
        if text in seen:
            errors.append(f"列名「{text}」重复")
        seen.add(text)
    return errors


def normalize(
    columns_raw: Any, rows_raw: Any
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """把库里/前端来的 columns / rows 归一化成规范结构。

    - 列：去重去空白，只保留 name / description 两个键。
    - 行：补 ``id``（缺的取当前最大值 +1）、值统一 ``to_text``、缺列补空串、
      ``enabled`` / ``expect_fail`` 强制 bool。
    - 行里出现列定义之外的键会被**保留**（列表里加过列又删掉列定义时不丢数据），
      但不会补进 columns —— 列定义是唯一的展示与引用依据。

    脏数据一律降级，绝不抛：一条坏数据不该让整个数据管理页白屏或整次执行炸掉。
    """
    cols_in = _jload(columns_raw, [])
    rows_in = _jload(rows_raw, [])

    columns: list[dict[str, str]] = []
    seen: set[str] = set()
    for col in cols_in if isinstance(cols_in, list) else []:
        if isinstance(col, dict):
            name = str(col.get("name") or "").strip()
            desc = str(col.get("description") or "")
        else:
            name, desc = str(col or "").strip(), ""
        if not name or name in seen:
            continue
        seen.add(name)
        columns.append({"name": name, "description": desc})

    rows: list[dict[str, Any]] = []
    used_ids: set[int] = set()
    for item in rows_in if isinstance(rows_in, list) else []:
        if isinstance(item, dict) and "values" in item:
            raw_values = item.get("values")
            raw_id = item.get("id")
            enabled = item.get("enabled", True)
            expect_fail = item.get("expect_fail", False)
            note = str(item.get("note") or "")
        elif isinstance(item, dict):
            # 裸对象也吃下（CSV/JSON 导入的中间形态、以及历史 param 变量的对象数组）
            raw_values, raw_id, enabled, expect_fail, note = item, None, True, False, ""
        else:
            continue

        values = {
            str(k): to_text(v)
            for k, v in (raw_values.items() if isinstance(raw_values, dict) else [])
        }
        for col in columns:
            values.setdefault(col["name"], "")

        rid = raw_id if isinstance(raw_id, int) and raw_id > 0 and raw_id not in used_ids else None
        rows.append(
            {
                "id": rid,
                "values": values,
                "enabled": bool(enabled),
                "expect_fail": bool(expect_fail),
                "note": note,
            }
        )
        if rid is not None:
            used_ids.add(rid)

    # 缺 id 的统一补号，保证同集内唯一且稳定（已有 id 不重排，免得用例勾选失效）
    next_id = (max(used_ids) + 1) if used_ids else 1
    for row in rows:
        if row["id"] is None:
            row["id"] = next_id
            next_id += 1

    return columns, rows


def column_names(columns: Any) -> list[str]:
    """取列名列表（供列表接口与前端提示用）。"""
    cols, _ = normalize(columns, [])
    return [c["name"] for c in cols]


# ==================== 导入解析（CSV / JSON） ====================
def parse_csv(text: str) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    """CSV 文本 → (列, 行, 提示)。首行表头即列名。

    表头里的非法列名（含空白或 ${}）不静默丢弃，而是在提示里点名，
    由调用方回给用户——静默丢列会让人以为数据导进来了。
    """
    notes: list[str] = []
    text = (text or "").lstrip("﻿")  # 去 Excel 导出的 BOM
    if not text.strip():
        return [], [], ["CSV 内容为空"]
    reader = csv.reader(io.StringIO(text))
    try:
        raw_rows = [r for r in reader]
    except Exception as exc:  # noqa: BLE001
        return [], [], [f"CSV 解析失败: {exc}"]
    if not raw_rows:
        return [], [], ["CSV 内容为空"]

    header = [str(h or "").strip() for h in raw_rows[0]]
    columns: list[dict[str, str]] = []
    keep_index: list[int] = []
    seen: set[str] = set()
    for idx, name in enumerate(header):
        err = validate_column_name(name)
        if err:
            notes.append(f"第 {idx + 1} 列已跳过：{err}")
            continue
        if name in seen:
            notes.append(f"第 {idx + 1} 列已跳过：列名「{name}」重复")
            continue
        seen.add(name)
        keep_index.append(idx)
        columns.append({"name": name, "description": ""})

    raw_data: list[dict[str, Any]] = []
    for line in raw_rows[1:]:
        if not any(str(c or "").strip() for c in line):
            continue  # 跳过全空行（Excel 导出常见尾部空行）
        values = {
            header[i]: (line[i] if i < len(line) else "")
            for i in keep_index
        }
        raw_data.append({"values": values})

    cols, rows = normalize(columns, raw_data)
    if not rows:
        notes.append("CSV 只有表头，没有数据行")
    return cols, rows, notes


def parse_json(text: str) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    """JSON 文本 → (列, 行, 提示)。

    吃三种形态：
    - 对象数组 ``[{"username":"a"}]``：键即列名（最常见的导出形态）。
    - 完整形态 ``{"columns":[...], "rows":[...]}``：本平台自己导出的样子。
    - 单个对象 ``{"username":"a"}``：当成一行。
    """
    notes: list[str] = []
    if not (text or "").strip():
        return [], [], ["JSON 内容为空"]
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return [], [], [f"JSON 解析失败: {exc}"]

    if isinstance(data, dict) and ("columns" in data or "rows" in data):
        cols, rows = normalize(data.get("columns"), data.get("rows"))
        return cols, rows, notes

    items = data if isinstance(data, list) else [data]
    names: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            notes.append("已跳过一个非对象元素（JSON 需要对象数组，键即列名）")
            continue
        source = item.get("values") if isinstance(item.get("values"), dict) else item
        for key in source:
            name = str(key).strip()
            if name in {"id", "enabled", "expect_fail", "note"} and "values" in item:
                continue  # 完整行形态的元信息键不是列
            if name in seen:
                continue
            err = validate_column_name(name)
            if err:
                notes.append(f"已跳过键：{err}")
                seen.add(name)
                continue
            seen.add(name)
            names.append(name)

    cols, rows = normalize([{"name": n} for n in names], items)
    if not rows:
        notes.append("JSON 里没有可用的数据行")
    return cols, rows, notes


# ==================== SQL 取数 ====================
def _strip_sql_comments(sql: str) -> str:
    return _SQL_LINE_COMMENT.sub(" ", _SQL_BLOCK_COMMENT.sub(" ", sql or ""))


def guard_select_only(sql: str) -> str | None:
    """SELECT-only 守卫。放行返回 None，拒绝返回中文原因（此时**不执行**）。

    参数化数据只该「读」被测库。写操作有后置处理那条明路（§3.11 Teardown），
    不该借取数的名义偷偷跑 DELETE/UPDATE。多语句一律拒——`select 1; delete ...`
    这种拼接是绕守卫的经典手法。
    """
    body = _strip_sql_comments(sql or "").strip()
    if not body:
        return "未填写 SQL"
    if not _SQL_LEADING_KEYWORD.match(body):
        first = body.split(None, 1)[0] if body.split() else body
        return f"取数只允许 SELECT / WITH 查询，当前语句以「{first}」开头已被拒绝"
    if ";" in body.rstrip().rstrip(";"):
        return "取数只允许单条 SELECT 语句，检测到多语句已被拒绝"
    return None


def fetch_sql_rows(
    url: str, sql: str, limit: int = PARAM_MAX_ROWS
) -> tuple[list[dict[str, str]], list[dict[str, Any]], str | None]:
    """连被测库跑 SELECT 取数据行 → (列, 行, 错误)。

    结果集的列名即数据集列名；最多取 ``limit`` 行。任何异常（驱动未装 / 连不上 /
    SQL 语法错）都转成错误字符串返回，不向上抛——与 db 断言的口径一致。
    """
    guard = guard_select_only(sql)
    if guard:
        return [], [], guard
    if not url:
        return [], [], "数据集未绑定数据库连接"

    try:
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import NullPool
    except Exception as exc:  # noqa: BLE001
        return [], [], f"SQLAlchemy 不可用: {exc}"

    def _connect():
        # 连接超时按方言给（sqlite3/oracledb 不收 connect_timeout，硬塞会 TypeError），共用 dbconn.sql_connect_args
        from app.services.dbconn import sql_connect_args

        engine = create_engine(url, poolclass=NullPool, connect_args=sql_connect_args(url))
        return engine, engine.connect()

    try:
        engine, conn = _connect()
    except Exception as exc:  # noqa: BLE001
        return [], [], f"连接数据库失败: {exc}"

    try:
        with conn:
            result = conn.execute(text(sql))
            keys = [str(k) for k in result.keys()]
            fetched = result.fetchmany(max(1, int(limit)))
    except Exception as exc:  # noqa: BLE001
        return [], [], f"SQL 执行失败: {exc}"
    finally:
        engine.dispose()

    columns: list[dict[str, str]] = []
    keep: list[int] = []
    seen: set[str] = set()
    skipped: list[str] = []
    for idx, key in enumerate(keys):
        err = validate_column_name(key)
        if err or key in seen:
            skipped.append(key)
            continue
        seen.add(key)
        keep.append(idx)
        columns.append({"name": key, "description": ""})
    if not columns:
        return [], [], f"结果集没有可用作列名的字段（{'、'.join(skipped) or '空结果集'}）"

    raw_rows = [
        {"values": {keys[i]: row[i] for i in keep}}
        for row in fetched
    ]
    cols, rows = normalize(columns, raw_rows)
    return cols, rows, None


# ==================== 执行侧统一出口 ====================
def pick_rows(
    rows: list[dict[str, Any]], row_ids: Any, name: str = ""
) -> tuple[list[dict[str, Any]], list[str]]:
    """按用例勾选的行 id 过滤数据行 → (行, 提示)。``row_ids`` 空 = 全要。

    勾选了但已不存在的 id 会在提示里点名（数据集改过、行被删了）——静默少跑几行
    是最难发现的那种故障。
    """
    wanted: set[int] = set()
    for i in row_ids or []:
        if isinstance(i, bool):
            continue
        if isinstance(i, int):
            wanted.add(i)
        elif isinstance(i, str) and i.strip().isdigit():
            wanted.add(int(i.strip()))
    if not wanted:
        return list(rows), []

    label = f"数据集「{name}」" if name else "数据集"
    notes: list[str] = []
    picked = [r for r in rows if r.get("id") in wanted]
    missing = wanted - {r.get("id") for r in rows}
    if missing:
        notes.append(f"{label}勾选的 {len(missing)} 行已不存在（行 id {sorted(missing)}），本次跳过")
    if not picked:
        notes.append(f"{label}勾选的行全部不存在")
    return picked, notes


def resolve_rows(
    dataset: Any,
    *,
    db_urls: dict[int, str] | None = None,
    row_ids: list[int] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """把一个 ParamDataset ORM 对象解析成本次要驱动的数据行。

    :param dataset: ParamDataset（只读 name/source/columns/rows/sql/db_conn_id/max_rows）
    :param db_urls: db_conn_id -> 已解密的连接串（source=sql 时用）
    :param row_ids: 用例勾选的行 id；None/空 = 全部行
    :return: (数据行, 提示)。行为空时提示里必有原因，调用方据此判 skipped。

    ``enabled=False`` 的行**不在这里剔除**——它要作为 pytest.mark.skip 的测试项
    出现在报告里。剔除只发生在勾选过滤与行数上限两处。
    """
    notes: list[str] = []
    name = getattr(dataset, "name", "") or "未命名数据集"
    source = (getattr(dataset, "source", "") or "manual").lower()

    if source == "sql":
        sql = getattr(dataset, "sql", "") or ""
        url = (db_urls or {}).get(getattr(dataset, "db_conn_id", None))
        limit = _row_limit(dataset)
        _, rows, err = fetch_sql_rows(url or "", sql, limit)
        if err:
            notes.append(f"数据集「{name}」SQL 取数失败：{err}")
            return [], notes
        if not rows:
            notes.append(f"数据集「{name}」SQL 取数返回 0 行")
            return [], notes
    else:
        _, rows = normalize(getattr(dataset, "columns", None), getattr(dataset, "rows", None))
        if not rows:
            notes.append(f"数据集「{name}」没有数据行")
            return [], notes

    if row_ids:
        rows, pick_notes = pick_rows(rows, row_ids, name)
        notes.extend(pick_notes)
        if not rows:
            return [], notes

    limit = _row_limit(dataset)
    if len(rows) > limit:
        notes.append(
            f"数据集「{name}」共 {len(rows)} 行，超过上限 {limit} 行，本次只取前 {limit} 行"
        )
        rows = rows[:limit]

    return rows, notes


def _row_limit(dataset: Any) -> int:
    """本集行数上限：数据集自己的 max_rows 只能把全局硬上限调小。"""
    own = getattr(dataset, "max_rows", None)
    if isinstance(own, int) and own > 0:
        return min(own, PARAM_MAX_ROWS)
    return PARAM_MAX_ROWS


def row_label(row: dict[str, Any], index: int) -> str:
    """数据行的展示标签：备注优先，其次首列值，最后退到行号。

    进 pytest 测试项 id 与结果名，所以要短且可辨识。
    """
    note = str(row.get("note") or "").strip()
    if note:
        return note[:40]
    values = row.get("values") or {}
    for value in values.values():
        text = str(value).strip()
        if text:
            return text[:40]
    return f"行{index}"
