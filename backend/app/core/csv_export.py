"""CSV 导出（§1.12h）。

把"一批行"变成能直接被 Excel 打开的 CSV 响应（或同数据的 JSON，见⑤）。审计与用量共用，避免
"一个有 BOM 一个没有"这类要 Excel 打开才看得见的分歧。

五个刻意的决定：
① NULL 是空单元格，不是 0 也不是 "None"（total_tokens IS NULL 可能"没连上"或"计量有洞"，导出用于对账）。
② 上限 + 响亮报错，绝不静默截断：超过 EXPORT_MAX_ROWS 直接 400（静默截断是另一种谎）。
③ CSV 公式注入防护：以 = + - @ 开头的单元格加前导 '（Excel 文本标记，不显示），防 =cmd|... 被当公式执行。
④ 文件名用 ASCII：前端只认 filename="..."，不认 RFC 5987 的 filename*=UTF-8''，中文名会变百分号编码。
⑤ JSON 是同一份数据的机读形态：?format=json 与 CSV 共用同一批行、同一上限、同一审计标注；
   差别是键用稳定英文名、值保留原始类型（不过 csv_cell 那道字符串化）。

不用流式响应：StreamingResponse 发送时请求 session 已结束（见 ai/chat.py 的坑），上限内一次性构建代价可控。
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from fastapi import Response

from app.config import settings
from app.core.exceptions import BadRequestError

__all__ = [
    "EXPORT_FORMATS",
    "EXPORT_MAX_ROWS",
    "csv_cell",
    "csv_response",
    "json_response",
    "ensure_exportable",
    "stamped_filename",
]

#: 单次导出行数上限，超过 400（见 docstring ②）。值来自 Settings，保留模块级名字为兼容测试 monkeypatch。
EXPORT_MAX_ROWS = settings.EXPORT_MAX_ROWS

#: 导出格式取值域。端点用 check_vocabulary 校验，域外 400 而非静默按 CSV 导。
EXPORT_FORMATS = frozenset({"csv", "json"})

#: Excel 会把以这些字符开头的单元格当公式（见模块 docstring ③）。
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def csv_cell(value: Any) -> str:
    """把一个值转成 CSV 单元格文本。

    - `None` → **空串**（不是 `"None"`、也不是 `0`）；
    - `bool` → `"true"` / `"false"`（`str(True)` 是 `"True"`，在 Excel 里认不出是布尔）；
    - 其余 `str(value)`；
    - 以 `= + - @` 开头的**加前导 `'`**（Excel 的文本标记，不显示）。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def ensure_exportable(total: int, *, what: str) -> None:
    """行数超上限就 400，并把"匹配多少、上限多少、该怎么办"一次说清。"""
    if total > EXPORT_MAX_ROWS:
        raise BadRequestError(
            f"匹配 {total} 条{what}，超过单次导出上限 {EXPORT_MAX_ROWS} 条。"
            "请缩小时间范围或加筛选条件后再导出 —— 这里刻意**不做静默截断**："
            "少给的那部分不会以任何形式告诉你。"
        )


def csv_response(
    filename: str,
    header: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> Response:
    """表头 + 行 → CSV 响应（UTF-8 BOM，Excel 打开中文不乱码）。

    `lineterminator` 用 `\\r\\n`（RFC 4180 的要求，也是 Excel 最稳的那个）。
    """
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(list(header))
    for row in rows:
        writer.writerow([csv_cell(v) for v in row])

    # BOM：不带的话 Excel 会按本地编码解释，中文全是乱码。
    body = "\ufeff" + buf.getvalue()
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def json_response(
    filename: str,
    keys: Sequence[str],
    rows: Iterable[Sequence[Any]],
) -> Response:
    """键 + 行 → JSON 导出响应（对象数组）。

    与 csv_response 吃同一批 rows（见 docstring ⑤）：keys[i] 对应每行第 i 个值，键用稳定英文名，
    值保持原始类型（None → null，时间等由 default=str 兜底成 ISO 文本）。
    """
    data = [dict(zip(keys, row)) for row in rows]
    return Response(
        content=json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def stamped_filename(prefix: str, *, ext: str = "csv") -> str:
    """带时间戳的 ASCII 文件名，如 audit-logs-20260917-200530.csv。

    时间戳取 UTC（文件名的时间不该随服务器时区变）。ext 只接受导出格式名（csv/json）。
    """
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{ts}.{ext}"
