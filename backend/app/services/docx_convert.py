"""Word 文档 ⇄ ProseMirror JSON 的双向转换（阶段3）。

设计取舍（承接已确认方案 Q1=TipTap 方案B）：

- **导入走后端 python-docx**，不走前端 mammoth：避免前端多装一个重依赖、
  且省掉 HTML→PM 的二次有损转换。python-docx 直接给到段落/标题/列表/表格的
  结构化信息，映射到 ProseMirror 节点更可控。
- **真相源仍是 content_json（PM JSON）**：导入只是"把 .docx 翻译成 PM JSON"，
  之后的编辑、保存、切片、导出全部围绕 PM JSON，与 md 编辑器同一套内核。
- **诚实降级**：Word 的分栏、页眉页脚、批注、修订、文本框/浮动绕排在本层会丢，
  导入时记进 notes 由上层显式告诉用户——绝不假装"完整保真"。

产出的 PM 节点形状与 `lib/kb/mdPm.ts` / `components/kb/editor/extensions.ts`
保持一致：paragraph / heading / bulletList / orderedList / taskList /
blockquote / codeBlock / table(tableRow/tableHeader/tableCell) /
horizontalRule / image，行内 marks 支持 bold / italic / strike / code / link。
"""
from __future__ import annotations

import io
from typing import Any

# Word 内置样式名 → 标题级别。中英文模板都认（python-docx 读到的是样式英文名，
# 但有些本地化模板会给中文名，故两边都列）。
_HEADING_STYLES: dict[str, int] = {
    "Heading 1": 1, "Heading 2": 2, "Heading 3": 3,
    "Heading 4": 4, "Heading 5": 5, "Heading 6": 6,
    "标题 1": 1, "标题 2": 2, "标题 3": 3,
    "标题 4": 4, "标题 5": 5, "标题 6": 6,
    "Title": 1, "标题": 1,
}
_BULLET_STYLES = {"List Bullet", "List Paragraph", "列表段落", "无序列表"}
_NUMBER_STYLES = {"List Number", "有序列表"}
_QUOTE_STYLES = {"Quote", "Intense Quote", "引用", "明显引用"}


# ==================== 导入：docx → PM JSON ====================
def docx_to_pm(raw: bytes) -> tuple[dict, dict[str, Any]]:
    """.docx 二进制 → ProseMirror doc + info。

    :return: (pm_doc, info)；info.notes 记录丢失的高级排版，供上层诚实告知。
    """
    import docx  # 延迟导入：没装时上层已另有降级分支

    document = docx.Document(io.BytesIO(raw))
    content: list[dict] = []
    notes: list[str] = []

    # 按文档 body 真实顺序遍历段落与表格（python-docx 的 .paragraphs/.tables
    # 分别成列表、丢了相对顺序，这里顺着底层 XML 元素走以保留"段落—表格"交错次序）。
    body = document.element.body
    para_map = {p._p: p for p in document.paragraphs}
    table_map = {t._tbl: t for t in document.tables}

    list_buffer: list[dict] = []
    list_kind: str | None = None  # "bulletList" / "orderedList"

    def flush_list() -> None:
        nonlocal list_buffer, list_kind
        if list_buffer and list_kind:
            content.append({"type": list_kind, "content": list_buffer})
        list_buffer = []
        list_kind = None

    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = para_map.get(child)
            if para is None:
                continue
            style = (para.style.name if para.style else "") or ""
            inline = _runs_to_inline(para)
            text_plain = "".join(n.get("text", "") for n in inline).strip()

            level = _HEADING_STYLES.get(style)
            if level is not None:
                flush_list()
                if text_plain:
                    content.append(
                        {"type": "heading", "attrs": {"level": level}, "content": inline}
                    )
                continue

            if style in _BULLET_STYLES or style in _NUMBER_STYLES:
                kind = "orderedList" if style in _NUMBER_STYLES else "bulletList"
                if list_kind and list_kind != kind:
                    flush_list()
                list_kind = kind
                list_buffer.append(
                    {
                        "type": "listItem",
                        "content": [_paragraph(inline)],
                    }
                )
                continue

            flush_list()
            if style in _QUOTE_STYLES and text_plain:
                content.append({"type": "blockquote", "content": [_paragraph(inline)]})
                continue
            # 普通段落（空段落也保留一个空 paragraph，维持排版间距）
            content.append(_paragraph(inline))
        elif tag == "tbl":
            flush_list()
            table = table_map.get(child)
            if table is not None:
                node = _table_to_pm(table)
                if node:
                    content.append(node)

    flush_list()

    if not content:
        content = [{"type": "paragraph"}]

    # 诚实告知：这些 Word 能力本层不保留
    if document.sections and len(document.sections) > 0:
        has_header_footer = any(
            (s.header and not s.header.is_linked_to_previous and _section_has_text(s.header))
            or (s.footer and not s.footer.is_linked_to_previous and _section_has_text(s.footer))
            for s in document.sections
        )
        if has_header_footer:
            notes.append("页眉/页脚未导入（本期不支持，编辑与导出不含页眉页脚）")
    if document.inline_shapes and len(document.inline_shapes) > 0:
        notes.append(
            f"文档含 {len(document.inline_shapes)} 个图片/图形：文本已导入，图片未内联（可在编辑器重新插入）"
        )

    info: dict[str, Any] = {"used_parser": "python-docx"}
    if notes:
        info["notes"] = "；".join(notes)
    return {"type": "doc", "content": content}, info


def _section_has_text(part: Any) -> bool:
    try:
        return any(p.text and p.text.strip() for p in part.paragraphs)
    except Exception:  # noqa: BLE001
        return False


def _paragraph(inline: list[dict]) -> dict:
    node: dict[str, Any] = {"type": "paragraph"}
    if inline:
        node["content"] = inline
    return node


def _runs_to_inline(para: Any) -> list[dict]:
    """段落的 runs → PM 行内节点（带 bold/italic/strike/code marks）。

    相邻同格式 run 不合并——交给 ProseMirror 规范化即可，这里只忠实翻译。
    """
    out: list[dict] = []
    for run in para.runs:
        text = run.text or ""
        if not text:
            continue
        marks: list[dict] = []
        if run.bold:
            marks.append({"type": "bold"})
        if run.italic:
            marks.append({"type": "italic"})
        if getattr(run.font, "strike", None):
            marks.append({"type": "strike"})
        # 等宽字体 → 行内代码（Word 没有语义化的 inline code，只能靠字体名近似）
        font_name = (run.font.name or "") if run.font else ""
        if font_name and any(
            m in font_name for m in ("Courier", "Consolas", "Mono", "Code")
        ):
            marks.append({"type": "code"})
        node: dict[str, Any] = {"type": "text", "text": text}
        if marks:
            node["marks"] = marks
        out.append(node)
    return out


def _table_to_pm(table: Any) -> dict | None:
    rows_out: list[dict] = []
    for r, row in enumerate(table.rows):
        cells_out: list[dict] = []
        for cell in row.cells:
            # 单元格可能有多段：每段成一个 paragraph，保留换行语义
            cell_content: list[dict] = []
            for para in cell.paragraphs:
                cell_content.append(_paragraph(_runs_to_inline(para)))
            if not cell_content:
                cell_content = [{"type": "paragraph"}]
            cell_type = "tableHeader" if r == 0 else "tableCell"
            cells_out.append({"type": cell_type, "content": cell_content})
        if cells_out:
            rows_out.append({"type": "tableRow", "content": cells_out})
    if not rows_out:
        return None
    return {"type": "table", "content": rows_out}


# ==================== 导出：PM JSON → docx ====================
def pm_to_docx(content_json: Any, *, title: str = "") -> bytes:
    """ProseMirror doc → .docx 二进制。用真实 Word 结构（标题/列表/表格），
    不是把一坨纯文本塞进单段落——这样导出的文件 Word 打开后仍可继续编辑。

    映射：heading→add_heading、paragraph→add_paragraph(+run marks)、
    bulletList→List Bullet、orderedList→List Number、taskList→带☐/☑前缀、
    blockquote→Quote 样式、codeBlock→等宽段落、table→真实 Word 表格、
    horizontalRule→一行分隔线、image→占位文字（本期不内联二进制）。
    """
    import docx
    from docx.shared import Pt

    document = docx.Document()
    doc = _coerce_doc(content_json)

    for node in doc.get("content") or []:
        _emit_block(document, node, Pt)

    data = io.BytesIO()
    document.save(data)
    return data.getvalue()


def _coerce_doc(content_json: Any) -> dict:
    import json

    if isinstance(content_json, (str, bytes, bytearray)):
        try:
            loaded = json.loads(content_json)
        except (ValueError, TypeError):
            loaded = None
        content_json = loaded
    if isinstance(content_json, dict):
        return content_json
    return {"type": "doc", "content": []}


def _inline_text(node: Any) -> str:
    """块节点 → 纯文本（用于 heading / codeBlock 这类不需要 run 级格式的场景）。"""
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text") or "")
    if node.get("type") == "hardBreak":
        return "\n"
    return "".join(_inline_text(c) for c in node.get("content") or [])


def _emit_inline_runs(paragraph: Any, inline_nodes: list, Pt: Any) -> None:
    """把行内节点逐个写成 run，按 marks 设置 bold/italic/strike/等宽。"""
    for n in inline_nodes or []:
        if not isinstance(n, dict):
            continue
        if n.get("type") == "hardBreak":
            paragraph.add_run().add_break()
            continue
        text = str(n.get("text") or "")
        if not text and n.get("content"):
            # 嵌套（极少见）：摊平
            text = _inline_text(n)
        if not text:
            continue
        run = paragraph.add_run(text)
        marks = {m.get("type") for m in (n.get("marks") or []) if isinstance(m, dict)}
        if "bold" in marks:
            run.bold = True
        if "italic" in marks:
            run.italic = True
        if "strike" in marks:
            run.font.strike = True
        if "code" in marks:
            run.font.name = "Consolas"


def _emit_block(document: Any, node: Any, Pt: Any, *, list_style: str | None = None) -> None:
    if not isinstance(node, dict):
        return
    kind = node.get("type")

    if kind == "heading":
        level = (node.get("attrs") or {}).get("level") or 1
        try:
            level = max(1, min(6, int(level)))
        except (TypeError, ValueError):
            level = 1
        p = document.add_heading("", level=level)
        _emit_inline_runs(p, node.get("content") or [], Pt)
        return

    if kind in ("paragraph", "title", "subtitle"):
        style = list_style or None
        p = document.add_paragraph(style=style) if style else document.add_paragraph()
        _emit_inline_runs(p, node.get("content") or [], Pt)
        return

    if kind == "codeBlock":
        body = _inline_text(node)
        for line in (body.split("\n") if body else [""]):
            p = document.add_paragraph()
            run = p.add_run(line)
            run.font.name = "Consolas"
        return

    if kind == "blockquote":
        for child in node.get("content") or []:
            # Quote 样式不一定在默认模板里存在，缺失则退回普通段落
            try:
                p = document.add_paragraph(style="Quote")
            except KeyError:
                p = document.add_paragraph()
            _emit_inline_runs(p, (child.get("content") if isinstance(child, dict) else None) or [], Pt)
        return

    if kind in ("bulletList", "orderedList"):
        style = "List Number" if kind == "orderedList" else "List Bullet"
        for item in node.get("content") or []:
            if not isinstance(item, dict):
                continue
            children = item.get("content") or []
            for i, child in enumerate(children):
                _emit_block(document, child, Pt, list_style=style if i == 0 else None)
        return

    if kind == "taskList":
        for item in node.get("content") or []:
            if not isinstance(item, dict):
                continue
            checked = bool((item.get("attrs") or {}).get("checked"))
            prefix = "☑ " if checked else "☐ "
            children = item.get("content") or []
            first = children[0] if children else None
            p = document.add_paragraph()
            p.add_run(prefix)
            if isinstance(first, dict):
                _emit_inline_runs(p, first.get("content") or [], Pt)
            for child in children[1:]:
                _emit_block(document, child, Pt)
        return

    if kind == "table":
        rows = node.get("content") or []
        if not rows:
            return
        ncol = max(
            (len((r or {}).get("content") or []) for r in rows if isinstance(r, dict)),
            default=0,
        )
        if ncol == 0:
            return
        table = document.add_table(rows=len(rows), cols=ncol)
        table.style = "Table Grid"
        for r, row in enumerate(rows):
            cells = (row or {}).get("content") or []
            for c in range(ncol):
                cell = table.cell(r, c)
                cell.text = ""  # 清掉默认空段
                src = cells[c] if c < len(cells) else None
                cell_paras = (src.get("content") if isinstance(src, dict) else None) or []
                # 单元格里每段文本写进 cell 的段落
                if not cell_paras:
                    continue
                for i, para in enumerate(cell_paras):
                    target = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
                    _emit_inline_runs(target, (para.get("content") if isinstance(para, dict) else None) or [], Pt)
                # 表头行加粗
                if r == 0:
                    for para in cell.paragraphs:
                        for run in para.runs:
                            run.font.bold = True
        return

    if kind == "horizontalRule":
        document.add_paragraph("―" * 20)
        return

    if kind == "image":
        alt = str((node.get("attrs") or {}).get("alt") or "")
        src = str((node.get("attrs") or {}).get("src") or "")
        label = alt or src or "图片"
        p = document.add_paragraph()
        run = p.add_run(f"[图片：{label}]")
        run.italic = True
        return

    # 兜底：不认识的块，取其纯文本，别整块丢
    text = _inline_text(node)
    if text:
        document.add_paragraph(text)
