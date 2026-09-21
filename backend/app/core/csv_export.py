"""CSV 导出（§1.12h）。

唯一职责：把"一批行"变成**能直接被 Excel 打开的 CSV 响应**。
审计与用量两个读侧共用这一份 —— 各写一遍的症状是"两个导出一个有 BOM 一个没有"、
"一个 NULL 是空单元格另一个是 `None`"，而这两种错都要等用户拿 Excel 打开才看得见。

## 四个刻意的决定

**① NULL 是空单元格，不是 `0` 也不是 `"None"`。**
与 §1.12f 同一条纪律：`total_tokens IS NULL` 可能"没连上"也可能"计量有洞"，
写成 0 会让两者与"真的用了 0 个"变成同一个数 —— 而导出唯一的用途就是对账。

**② 上限 + 响亮报错，绝不静默截断。**
审计表只增不减，不带筛选导出会拉全表。所以超过 `EXPORT_MAX_ROWS` 直接 **400**
并报出"匹配 N 条、上限 M 条、请缩小范围" —— **静默截断是另一种谎**
（`scripts/_clean_gate_records.py` 打印"复查：还剩 0 条"并以退出码 0 结束，就是那个教训）。

**③ CSV 公式注入防护。**
以 `= + - @` 开头的单元格加前导 `'`：Excel 把它当"这是文本"的标记（**不显示**），
于是显示值与真实值一致，而 `=cmd|'/c calc'!A1` 这类内容不会被当公式执行。
审计/用量的值大量来自用户输入（动作名、路径、操作者名）—— 不加这一层，
"导出给合规看"这个动作本身就是一个攻击面。

**④ 文件名用 ASCII。**
既有前端解析 `content-disposition` 用的是 `filename="?([^";]+)"?`，
**认不出 RFC 5987 的 `filename*=UTF-8''`** —— 中文名会变成一串百分号编码。
所以这里只发 ASCII 名（带时间戳区分多次导出），不做编码兜底：
兜底会让"有人传了中文名"悄悄过关，然后在前端变成一个乱码文件名。

## 为什么不用流式响应

`StreamingResponse` 在发送时**请求 session 已经结束**（`api/v1/ai/chat.py` 的注释
记过这个坑：要用独立 session 贯穿整个生成器）。上限内一次性构建的代价可控，
不值得为此再引入那个坑。
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from fastapi import Response

from app.config import settings
from app.core.exceptions import BadRequestError

__all__ = [
    "EXPORT_MAX_ROWS",
    "csv_cell",
    "csv_response",
    "ensure_exportable",
    "stamped_filename",
]

#: 单次导出的行数上限。超过就 400 让用户缩小范围（见模块 docstring ②）。
#: 值来自 Settings（env `EXPORT_MAX_ROWS` 可调）；保留模块级名字是为了既有引用
#: 与测试 monkeypatch 兼容 —— `ensure_exportable` 读的是模块全局，不是 settings。
EXPORT_MAX_ROWS = settings.EXPORT_MAX_ROWS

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


def stamped_filename(prefix: str) -> str:
    """`audit-logs-20260917-200530.csv` 这种带时间戳的 ASCII 文件名。

    时间戳取 **UTC**：文件名里的时间不该随服务器时区变，而导出内容里各行的
    时间字段已经带了自己的时区信息，两者不冲突。
    """
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{ts}.csv"
