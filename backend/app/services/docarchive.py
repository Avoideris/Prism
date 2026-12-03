"""知识库文档归档层：结构化内容 ⇄ 纯文本 ⇄ 切片。

检索链路（混合检索 / BM25 / RRF / RAG 溯源）只认 `KBChunk.content` 这一段纯文本；
在线编辑器（Notion 式 Markdown、腾讯文档式 Word/Excel）要的是结构化内容。两者之间
必须有**一个可测的、单向的**降级层——就是这里：

    content_json ──to_plain_text()──▶ 纯文本 ──chunk_blocks()──▶ 切片

三个刻意的设计：

1. **纯文本路径逐位不变**。`doc_type` 为 `text` / 未知时本模块一律返回 `None`，
   调用方落回 `file_path` 原文 + `embedding.chunk_text`。老库的检索结果因此完全不变——
   结构化切片是**新增函数**，不是改老函数。

2. **表格切片必须自带表头**。按字符盲切一张表，切出来的块没有列名，检索命中后模型
   看到的是一堆孤立数字，答不了"哪个订单金额最高"。所以 xlsx 走「工作表 → 行组」，
   每块前置表头行 + 块首写明 sheet 与行号区间，让**每个切片自解释**。

3. **降级要诚实**。`content_json` 解析不了、结构不认识，就返回 `None`，
   绝不"看着像解析成功、其实抽出一堆噪声"。

`None` 与 `[]` 的区别是有意的：`None` = 本层不认识/无法派生，调用方**必须**走文件原文；
`[]` = 派生跑通了但内容为空（例如整本工作簿没有任何非空单元格），是被信任的结果。
"""
from __future__ import annotations

import json
from typing import Any, Iterator

from app.services.embedding import chunk_text

# 三个在线编辑器各自的文档类型（与前端「新建 ▾」的三个入口一一对应）。
KNOWN_DOC_TYPES = ("md", "docx", "xlsx")
# 老库与 PDF 走既有纯文本路径。
PLAIN_DOC_TYPES = ("text", "pdf")

# 扩展名 → doc_type。上传时用它回填；老行没有 doc_type 时也用它认。
_EXT_DOC_TYPE: dict[str, str] = {
    ".md": "md",
    ".markdown": "md",
    ".mdx": "md",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
}

# 单元格文本上限。与 `skill_export._XLSX_CELL_LIMIT` 同一套口径与话术：Excel 单元格
# 本身允许 32767 字符，一个巨型单元格会把向量化撑爆，且它对检索没有任何增益。
# 截断而不是丢弃：留着前 2000 字，"这格里到底有什么"仍然可读。
_CELL_LIMIT = 2000
_CELL_TRUNCATED = "…（内容过长已截断）"

# 每块行数上限（字符上限之外的兜底）。行很短时靠它保证块不会被拉得太长。
DEFAULT_ROWS_PER_CHUNK = 20
# 块的最大字符数（表头行另计）。行很长时靠它提前分块。
DEFAULT_MAX_BLOCK_CHARS = 1600


# ==================== 类型识别 ====================
def detect_doc_type(filename: str) -> str:
    """按扩展名认文档类型；认不出的一律 `text`（走既有纯文本路径，行为不变）。"""
    import os

    ext = os.path.splitext(filename or "")[1].lower()
    return _EXT_DOC_TYPE.get(ext, "text")


# ==================== 纯文本派生 ====================
def _load(content_json: Any) -> dict | None:
    """content_json 可能是 dict（同进程）或 str（从库/HTTP 来）。取不出 dict 就 None。"""
    if isinstance(content_json, dict):
        return content_json
    if isinstance(content_json, (str, bytes, bytearray)):
        try:
            loaded = json.loads(content_json)
        except (ValueError, TypeError):
            return None
        return loaded if isinstance(loaded, dict) else None
    return None


def cell_text(cell: Any) -> str:
    """单元格 → 文本。

    三种形态：
    - `None` → 空串（xlsx 的合并单元格只在左上角有值，其余读出就是 None）
    - `{"f": "=SUM(B2:B10)", "v": 1280}` → **公式文本 + 缓存值**。只留公式，检索问
      "总金额多少"命中了也答不出数；只留值，就丢了"这格是算出来的"这条信息。
    - 其它标量 → `str`，整数型浮点去掉多余的 `.0`（金额列 `1280.0` 很刺眼）
    """
    if cell is None:
        return ""
    if isinstance(cell, dict):
        formula = cell.get("f")
        value = cell.get("v")
        if formula is not None and value is not None:
            text = f"{formula} → {_scalar(value)}"
        elif formula is not None:
            text = str(formula)
        elif value is not None:
            text = _scalar(value)
        else:
            text = ""
    else:
        text = _scalar(cell)
    if len(text) > _CELL_LIMIT:
        return text[:_CELL_LIMIT] + _CELL_TRUNCATED
    return text


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def to_plain_text(doc_type: str, content_json: Any) -> str | None:
    """结构化内容 → 纯文本。不认识/解析不了 → `None`（调用方落回文件原文）。"""
    if doc_type not in KNOWN_DOC_TYPES:
        return None
    doc = _load(content_json)
    if doc is None:
        return None
    if doc_type == "xlsx":
        return _workbook_to_text(doc)
    return _pm_to_text(doc)


def _workbook_to_text(wb: dict) -> str:
    """整本工作簿摊平成文本。每个 sheet 前面写一行 `## <sheet 名>`，让文本里看得出分页。"""
    parts: list[str] = []
    for sheet in wb.get("sheets") or []:
        if not isinstance(sheet, dict):
            continue
        rows = _trim_rows(sheet.get("rows") or [])
        if not rows:
            continue
        name = str(sheet.get("name") or "Sheet")
        parts.append(f"## {name}")
        parts.extend(_row_line(row) for row in rows if any(cell_text(c) for c in row))
    return "\n".join(parts)


def _trim_rows(rows: list) -> list[list]:
    """去掉尾部整行为空的行——从 Excel 里读出来的表常常拖着一串空行。"""
    out = [list(r) if isinstance(r, (list, tuple)) else [r] for r in rows]
    while out and not any(cell_text(c) for c in out[-1]):
        out.pop()
    return out


def _row_line(row: list) -> str:
    return " | ".join(cell_text(c) for c in row)


# ==================== ProseMirror → 文本 ====================
def _pm_inline(node: Any) -> str:
    """取行内文本：把一棵行内子树拼成一个字符串。"""
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text") or "")
    if kind == "hardBreak":
        return "\n"
    if kind == "image":
        return str((node.get("attrs") or {}).get("alt") or "")
    if kind == "mention":
        return str((node.get("attrs") or {}).get("label") or "")
    return "".join(_pm_inline(c) for c in node.get("content") or [])


def _heading_level(node: Any) -> int | None:
    if not isinstance(node, dict) or node.get("type") != "heading":
        return None
    level = (node.get("attrs") or {}).get("level") or 1
    try:
        return max(1, min(6, int(level)))
    except (TypeError, ValueError):
        return 1


def _pm_lines(node: Any, indent: int = 0) -> list[str]:
    """块级节点 → 若干文本行。口径与 `lib/markdownBlocks.ts` / `skill_export.parse_blocks`
    保持一致：表格写成 `| a | b |` + 分隔行，好让后端 `parse_blocks` 照样认得出表格。"""
    if not isinstance(node, dict):
        return []
    kind = node.get("type")
    pad = "  " * indent

    if kind == "doc":
        lines: list[str] = []
        for child in node.get("content") or []:
            lines.extend(_pm_lines(child, indent))
        return lines

    if kind == "heading":
        level = _heading_level(node) or 1
        return [f"{pad}{'#' * level} {_pm_inline(node)}".rstrip()]

    if kind in ("paragraph", "title", "subtitle"):
        return [pad + _pm_inline(node)]

    if kind == "codeBlock":
        # 不加围栏：围栏对检索是噪声，代码正文本身才是要召回的内容
        body = _pm_inline(node)
        return [pad + line for line in body.split("\n")] if body else []

    if kind == "blockquote":
        inner: list[str] = []
        for child in node.get("content") or []:
            inner.extend(_pm_lines(child, 0))
        return [f"{pad}> {line}".rstrip() for line in inner]

    if kind in ("bulletList", "orderedList", "taskList"):
        ordered = kind == "orderedList"
        out: list[str] = []
        for i, item in enumerate(node.get("content") or [], start=1):
            marker = f"{i}. " if ordered else "- "
            if kind == "taskList":
                checked = bool((item.get("attrs") or {}).get("checked"))
                marker = "- [x] " if checked else "- [ ] "
            sub = _pm_lines(item, 0)
            if sub:
                out.append(f"{pad}{marker}{sub[0]}")
                out.extend(f"{pad}  {line}" for line in sub[1:])
        return out

    if kind == "listItem":
        out = []
        for child in node.get("content") or []:
            out.extend(_pm_lines(child, 0))
        return out

    if kind == "table":
        rows: list[list[str]] = []
        for row in node.get("content") or []:
            cells: list[str] = []
            for cell in (row or {}).get("content") or []:
                cells.append(" ".join(_pm_lines(cell, 0)).strip())
            rows.append(cells)
        if not rows:
            return []
        width = max(len(r) for r in rows)
        out = ["|" + "|".join(c.ljust(0) for c in r + [""] * (width - len(r))) + "|"
               for r in rows]
        sep = "|" + "|".join(["---"] * width) + "|"
        return [pad + out[0], pad + sep] + [pad + line for line in out[1:]]

    if kind == "horizontalRule":
        return [f"{pad}---"]

    if kind == "image":
        alt = str((node.get("attrs") or {}).get("alt") or "")
        return [pad + alt] if alt else []

    if kind in ("hardBreak", "text"):
        return [pad + _pm_inline(node)]

    # 不认识的块：取它的行内文本，总比整块丢掉好
    inline = _pm_inline(node)
    return [pad + inline] if inline else []


def _collapse(lines: list[str]) -> str:
    """拼行并把 3+ 连续空行折成 2 —— 空行对切片是纯噪声，但段间空行要留（
    `chunk_text` 靠空行分段）。"""
    import re

    text = "\n".join(line.rstrip() for line in lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _pm_to_text(doc: dict) -> str | None:
    if doc.get("type") not in (None, "doc"):
        # 不是 PM doc：也许是单个节点，也认
        return _collapse(_pm_lines(doc))
    return _collapse(_pm_lines(doc))


# ==================== 切片 ====================
def chunk_blocks(
    doc_type: str,
    content_json: Any,
    *,
    chunk_size: int = 400,
    overlap: int = 60,
    rows_per_chunk: int = DEFAULT_ROWS_PER_CHUNK,
    max_block_chars: int = DEFAULT_MAX_BLOCK_CHARS,
) -> list[str] | None:
    """结构化内容 → 检索切片。`None` = 本层不管，调用方走文件原文 + `chunk_text`。"""
    if doc_type not in KNOWN_DOC_TYPES:
        return None
    doc = _load(content_json)
    if doc is None:
        return None

    if doc_type == "xlsx":
        return _chunk_workbook(doc, rows_per_chunk=rows_per_chunk, max_block_chars=max_block_chars)

    # md / docx：先摊成文本，再走既有段落切片。md 的标题在文本里就是 `#`，上下文天然保留。
    if doc_type == "md":
        text = _pm_to_text(doc)
        return chunk_text(text, chunk_size=chunk_size, overlap=overlap) if text else []

    return _chunk_docx(doc, chunk_size=chunk_size, overlap=overlap)


def _iter_sections(doc: dict) -> Iterator[tuple[list[str], list[dict]]]:
    """把 PM 正文按 heading 切成 (标题路径, 该节节点)。

    Word 的标题层级是**格式**，摊平后不留痕迹——所以 docx 要单独走这条路，
    给每节补一句 `[章节: 一级 > 二级]`。否则一份 40 页的规范被切碎后，
    每块都长得像"孤立的条款"，模型不知道它属于哪一章。
    """
    path: list[str] = []
    buf: list[dict] = []
    for node in doc.get("content") or []:
        level = _heading_level(node)
        if level is not None:
            if buf:
                yield path, buf
                buf = []
            title = _pm_inline(node).strip()
            path = path[: level - 1] + [title] if title else path[: level - 1]
            continue
        if isinstance(node, dict):
            buf.append(node)
    if buf:
        yield path, buf


def _chunk_docx(doc: dict, *, chunk_size: int, overlap: int) -> list[str]:
    out: list[str] = []
    for path, nodes in _iter_sections(doc):
        lines: list[str] = []
        for node in nodes:
            lines.extend(_pm_lines(node))
        text = _collapse(lines)
        if not text:
            continue
        if path:
            text = f"[章节: {' > '.join(path)}]\n{text}"
        out.extend(chunk_text(text, chunk_size=chunk_size, overlap=overlap))
    return out


def _chunk_workbook(wb: dict, *, rows_per_chunk: int, max_block_chars: int) -> list[str]:
    out: list[str] = []
    for sheet in wb.get("sheets") or []:
        if isinstance(sheet, dict):
            out.extend(
                _chunk_sheet(
                    sheet, rows_per_chunk=rows_per_chunk, max_block_chars=max_block_chars
                )
            )
    return out


def _chunk_sheet(sheet: dict, *, rows_per_chunk: int, max_block_chars: int) -> list[str]:
    """一个工作表 → 若干自带表头的行组块。

    约定**首行是表头**（这正是人建表的常态）。首行整行为空时退回 `列1..列n` 占位命，
    这样"合并单元格只有左上角有值"也不会让某一列在切片里彻底匿名。
    """
    name = str(sheet.get("name") or "Sheet")
    rows = _trim_rows(sheet.get("rows") or [])
    if not rows:
        return []

    ncol = max((len(r) for r in rows), default=0)
    header_raw = rows[0]
    header = [
        cell_text(header_raw[i]) if i < len(header_raw) else "" for i in range(ncol)
    ]
    header_line = " | ".join(h or f"列{i + 1}" for i, h in enumerate(header))
    data = rows[1:]

    def block(start: int, end: int) -> str:
        """数据行区间 [start, end) → 一个块。行号是 1-based 的数据行号，人看得懂。"""
        head = f"[Sheet: {name} | 行 {start + 1}-{end} | 共 {len(data)} 行]"
        body = [header_line]
        body.extend(_row_line(r) for r in data[start:end])
        return "\n".join([head, *body])

    # 只有表头、没有数据行：仍然出一块。它是这份表的"字段说明"，有检索价值。
    if not data:
        return [f"[Sheet: {name} | 无数据行（仅表头）]\n{header_line}"]

    out: list[str] = []
    start = 0
    chars = 0
    for idx, row in enumerate(data):
        line_len = len(_row_line(row))
        # 行数到顶 或 字符到顶 → 先结算，再开新组。表头每块都重来一遍，
        # 代价是每块多一行，换来的是**任何一块单独拿出来都能读懂**。
        if idx > start and (
            idx - start >= rows_per_chunk
            or chars + line_len > max_block_chars
        ):
            out.append(block(start, idx))
            start = idx
            chars = 0
        chars += line_len
    out.append(block(start, len(data)))
    return out
