"""知识型技能的回复产物化：把模型回复转换成 xlsx / docx / pdf 落入 Skills 产物库。

纯知识型技能（只有 SKILL.md、无可执行脚本）靠 prism.skill.json 的 `"export"` 字段
声明格式，对话收口后把最终回复文本转成对应格式。转换尽力而为（回复是 Markdown，解析
标题/表格/列表/段落做结构化渲染），追求文件可打开、内容不丢。转换库没装则诚实报错、不静默。
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Union
from xml.sax.saxutils import escape as _xml_escape

# markdown 表格行的最简单形态：| a | b |。分隔行 |---|---| 单独识别。
_TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.+)$")
_ORDERED = re.compile(r"^\s*\d+[.、)]\s+(.+)$")
# 表内与正文共用的清理：去行内代码/加粗/斜体，留下的纯文本才适合放进单元格。
_INLINE = re.compile(r"`([^`]*)`|\*\*([^*]+)\*\*|\*([^*]+)\*")
# 表格单元格内换行只能写 <br>，不还原成 \n 会原样落进产物文件。写法五花八门（<br>/<br/>/</br>/
# 带属性/转义过的 &lt;br&gt;），正则覆盖全部变体；转义形先经 _unescape_minimal 还原再匹配。
_BR_ALL = re.compile(
    r"<\s*(?:br|/br)\b[^<>]*/?\s*>?|</\s*br\s*>",
    re.IGNORECASE,
)
# 模型偶尔会输出 HTML 转义后的文本（&lt;br&gt; / &amp; 等），先还原再清理。
_ESCAPED = re.compile(r"&(?:lt|gt|amp|quot|#39|#x27);", re.IGNORECASE)


def _unescape_minimal(text: str) -> str:
    """把模型输出的 HTML 转义实体还原成字符（只处理常见五个，避免过度解码）。"""
    return re.sub(
        r"&(lt|gt|amp|quot|#39|#x27);",
        lambda m: {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "#39": "'", "#x27": "'"}[
            m.group(1).lower()
        ],
        text,
        flags=re.IGNORECASE,
    )


def _clean(text: str) -> str:
    """去行内标记（`code`、**粗**、*斜*），并把 <br> 变体还原成真实换行。

    处理顺序：HTML 反转义（&lt;br&gt; → <br>）→ br 变体 → \n → 行内标记剥离。
    <br> 承载的是结构（换行），_INLINE 处理的只是修饰。
    这里统一产出 \n，各转换器再按自己的载体承接——三门库对 \n 的态度并不一致：
    xlsx 靠 Alignment(wrap_text=True)、docx 与 ReportLab Table 原生认 \n、
    只有 ReportLab Paragraph 要 <br/>。所以**不能**在这里统一转成 <br/>。
    """
    text = _unescape_minimal(text)
    text = _BR_ALL.sub("\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)  # 连续 br 折叠，别在单元格里留成片空行
    return _INLINE.sub(lambda m: m.group(1) or m.group(2) or m.group(3) or "", text).strip()


# table 块的 text 字段是 list[list[str]]，其余块是 str——转换器各自窄化。
TableRows = list[list[str]]


@dataclass
class Block:
    kind: str  # "h1".."h6" | "table" | "bullet" | "oli" | "para"
    text: Union[str, TableRows]


def parse_blocks(md: str) -> list[Block]:
    """把 markdown 切成标题/表格/列表/段落的扁平块序列。

    只切模型高频产出的四种结构，其余（代码块、引用）整块按段落兜底——
    转换器宁可降级成"能读的文本"，也不丢内容。
    """
    blocks: list[Block] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        hm = _HEADING.match(line)
        if hm:
            blocks.append(Block(f"h{len(hm.group(1))}", _clean(hm.group(2))))
            i += 1
            continue
        if _TABLE_ROW.match(line):
            rows: list[list[str]] = []
            while i < len(lines) and (m := _TABLE_ROW.match(lines[i])):
                if not _TABLE_SEP.match(lines[i]):
                    # 单元格按 | 切。行内转义的 \| 先换成占位再切回来。
                    raw = m.group(1).replace("\\|", "\x00")
                    cells = [_clean(c.replace("\x00", "|")) for c in raw.split("|")]
                    rows.append(cells)
                i += 1
            if rows:
                # 补齐各行列数：xlsx 写入与 docx 表格都要求行宽一致。
                width = max(len(r) for r in rows)
                rows = [r + [""] * (width - len(r)) for r in rows]
                blocks.append(Block("table", rows))
            continue
        bm = _BULLET.match(line)
        if bm:
            blocks.append(Block("bullet", _clean(bm.group(1))))
            i += 1
            continue
        om = _ORDERED.match(line)
        if om:
            blocks.append(Block("oli", _clean(om.group(1))))
            i += 1
            continue
        if line.strip():
            blocks.append(Block("para", _clean(line)))
        i += 1
    return blocks


def _sheet_name(heading: str, used: set[str]) -> str:
    """Excel sheet 名：禁字符清掉、空白压成单格、31 字符封顶、与已用名不重。

    压空白是因为 _clean 会把标题里的 <br> 转成 \n（`## 第一部分<br>补充`），
    而带换行的 sheet 名既不可读也易触发写入异常。
    """
    name = re.sub(r"[\\/*?:\[\]]", "", heading)
    name = re.sub(r"\s+", " ", name).strip()[:28] or "Sheet"
    base, n = name, 2
    while name.lower() in used:
        name = f"{base[:26]}_{n}"
        n += 1
    used.add(name.lower())
    return name


# Excel 单元格的硬上限是 32767 字符。原实现截到 200，多行单元格（正是用 <br> 那些）
# 一超就被静默砍掉且无任何提示——那是在丢用户数据，不是在保护 Excel。
_XLSX_CELL_LIMIT = 32767
_XLSX_TRUNCATED = "…（内容过长已截断）"


def _cell_value(cell: object) -> str:
    """xlsx 单元格取值：只在真的超出 Excel 硬上限时才截，并在末尾明说截过。"""
    s = str(cell)
    if len(s) <= _XLSX_CELL_LIMIT:
        return s
    return s[: _XLSX_CELL_LIMIT - len(_XLSX_TRUNCATED)] + _XLSX_TRUNCATED


def _widest_line(cell: object) -> int:
    """单元格里最长一行的字符数，用于算列宽。"""
    return max((len(seg) for seg in str(cell).split("\n")), default=0)


def _rl_text(text: object) -> str:
    """ReportLab Paragraph 的入参：先转义 XML，再把 \n 换成 <br/>。

    Paragraph 把入参当迷你 HTML 解析。实测：`a & b < c`、`C<T>` 这类它能容忍，
    但**未闭合标签**直接抛 ValueError（`<b>重要` → Parse error），整份 PDF 导出随之失败。
    模型回复里出现半截的 HTML 不稀奇，所以统一转义——代价是 `<b>x</b>` 不再渲染成粗体
    而是原样显示，这是有意为之：正文本就是 markdown 清洗后的纯文本，
    渲染 HTML 本属意外，而“整份导出失败”比“少一个粗体”严重得多。
    转义必须在前：先拼 <br/> 再转义会把标签本身转掉，换行就没了。

    **Table 单元格不要用这个**：ReportLab Table 自己按 \n 切行（已实测），
    喂它 <br/> 反而让用户在 PDF 里看到字面量标签。
    """
    return _xml_escape(str(text)).replace("\n", "<br/>")


def to_xlsx(md: str, title: str = "") -> bytes:
    """markdown → xlsx。表格逐个成 sheet：多表格回复（用例库场景）正好一表一页。

    sheet 名取表格前最近的标题；没有表格时全文按行写单个 sheet，保证永远有产物。
    """
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    blocks = parse_blocks(md)
    sheets: list[tuple[str, TableRows]] = []
    current_title = title or "Sheet"
    for b in blocks:
        if b.kind.startswith("h") and isinstance(b.text, str):
            current_title = b.text
        elif b.kind == "table":
            sheets.append((current_title, b.text))  # type: ignore[arg-type]
    if not sheets:
        rows: TableRows = [[_clean(l)] for l in md.splitlines() if l.strip()]
        sheets.append((title or "Sheet", rows))

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    for heading, rows in sheets:
        ws = wb.create_sheet(title=_sheet_name(heading, used))
        for r, row in enumerate(rows, 1):
            for c, cell in enumerate(row, 1):
                ws.cell(row=r, column=c, value=_cell_value(cell)).alignment = Alignment(
                    wrap_text=True, vertical="top"
                )
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        ws.sheet_view.showGridLines = False
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.print_title_rows = "1:1"
        thin = Side(style="thin", color="D9E2EA")
        for row_index, row_cells in enumerate(ws.iter_rows(), 1):
            for cell in row_cells:
                cell.font = Font(name="Aptos", size=10, bold=(row_index == 1),
                                 color="FFFFFF" if row_index == 1 else "243242")
                if row_index == 1:
                    cell.fill = PatternFill("solid", fgColor="13243A")
                elif row_index % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="F2F6FA")
                cell.border = Border(bottom=thin)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        if ws.max_row > 1 and ws.max_column > 0:
            ws.row_dimensions[1].height = 24
        width = max((len(row) for row in rows), default=1)
        for c in range(1, width + 1):
            # 多行单元格按**最长的那一行**算宽：拿整串长度会把列撑得离谱。
            longest = max(
                (_widest_line(r[c - 1]) if c <= len(r) else 0 for r in rows),
                default=8,
            )
            ws.column_dimensions[get_column_letter(c)].width = min(max(longest + 2, 8), 60)
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def to_pptx(md: str, title: str = "") -> bytes:
    """把 Markdown 转为简洁的商务演示：深色封面、清晰层级、分段内容和页脚。"""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.shapes import MSO_SHAPE

    NAVY = RGBColor(0x13, 0x24, 0x3A)
    ACCENT = RGBColor(0x16, 0x8B, 0xC4)
    INK = RGBColor(0x24, 0x32, 0x42)
    MUTED = RGBColor(0x68, 0x76, 0x86)
    PALE = RGBColor(0xF2, 0xF6, 0xFA)
    WHITE = RGBColor(0xFF, 0xFF, 0xFF)
    BORDER = RGBColor(0xD9, 0xE2, 0xEA)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    def rect(slide, x, y, w, h, color):
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        shape.fill.solid()
        shape.fill.fore_color.rgb = color
        shape.line.fill.background()
        return shape

    def textbox(slide, x, y, w, h, text, *, size, color=INK, bold=False, align=None):
        shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = shape.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.margin_left = Inches(0.02)
        tf.margin_right = Inches(0.02)
        tf.margin_top = Inches(0.01)
        tf.margin_bottom = Inches(0.01)
        p = tf.paragraphs[0]
        if align is not None:
            p.alignment = align
        p.space_after = Pt(0)
        run = p.add_run()
        run.text = text
        run.font.name = "Aptos"
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color
        return shape

    # Cover: high contrast, one accent rule and generous whitespace.
    cover = prs.slides.add_slide(blank)
    cover.background.fill.solid()
    cover.background.fill.fore_color.rgb = NAVY
    rect(cover, 0.82, 1.35, 0.10, 4.7, ACCENT)
    textbox(cover, 1.25, 1.65, 10.5, 0.45, "PRISM  /  AI PRESENTATION", size=12, color=RGBColor(0xA8, 0xD9, 0xF0), bold=True)
    cover_title = title.strip() or "AI 产出"
    textbox(cover, 1.22, 2.45, 10.8, 2.0, cover_title, size=36, color=WHITE, bold=True)
    textbox(cover, 1.25, 6.35, 10.5, 0.35, "清晰结构 · 重点优先 · 便于演示", size=13, color=RGBColor(0xC2, 0xCD, 0xD8))

    blocks = parse_blocks(md)
    specs: list[dict] = []
    current: dict | None = None
    for block in blocks:
        if block.kind == "h1":
            continue
        if block.kind == "h2":
            current = {"title": str(block.text), "items": []}
            specs.append(current)
        else:
            if current is None:
                current = {"title": "内容", "items": []}
                specs.append(current)
            current["items"].append(block)
    if not specs:
        specs = [{"title": "内容", "items": []}]

    page = 0
    for spec in specs:
        slide = None
        cursor = 1.72
        continuation = False

        def new_content_slide(cont=False):
            nonlocal page
            page += 1
            out = prs.slides.add_slide(blank)
            out.background.fill.solid()
            out.background.fill.fore_color.rgb = WHITE
            rect(out, 0, 0, 13.333, 0.10, ACCENT)
            label = spec["title"] + ("（续）" if cont else "")
            textbox(out, 0.78, 0.48, 11.6, 0.68, label, size=25, color=NAVY, bold=True)
            rect(out, 0.80, 1.30, 0.82, 0.045, ACCENT)
            rect(out, 0.78, 7.08, 11.75, 0.012, BORDER)
            textbox(out, 0.80, 7.13, 9.8, 0.22, "PRISM  ·  AI PRESENTATION", size=8, color=MUTED)
            textbox(out, 11.65, 7.11, 0.7, 0.24, f"{page:02d}", size=9, color=MUTED, align=PP_ALIGN.RIGHT)
            return out

        slide = new_content_slide()
        # 长段落拆成连续文本框再分页，避免 PowerPoint 把内容挤出页面。
        display_items = []
        for item in spec["items"]:
            if item.kind != "table" and len(str(item.text)) > 260:
                text = str(item.text)
                while text:
                    cut = min(260, len(text))
                    if cut < len(text) and item.kind not in ("bullet", "oli"):
                        boundary = text.rfind("。", 0, cut)
                        if boundary > 120:
                            cut = boundary + 1
                    display_items.append((item.kind, text[:cut]))
                    text = text[cut:]
            else:
                display_items.append((item.kind, item.text))
        for kind, content in display_items:
            is_heading = kind in ("h3", "h4", "h5", "h6")
            is_table = kind == "table"
            if is_table:
                rows = content
                row_h = 0.34
                height = max(0.65, min(2.5, len(rows) * row_h))
                needed = height + 0.20
            else:
                text = str(content)
                lines = max(1, (len(text) + 76) // 77)
                height = min(1.15, max(0.32, lines * (0.25 if is_heading else 0.22)))
                needed = height + (0.15 if is_heading else 0.10)
            if cursor + needed > 6.82:
                slide = new_content_slide(cont=True)
                cursor = 1.72
            if is_table:
                rows = content
                nrows = len(rows)
                ncols = len(rows[0]) if rows else 1
                tbl_shape = slide.shapes.add_table(nrows, ncols, Inches(0.82), Inches(cursor), Inches(11.65), Inches(height))
                tbl = tbl_shape.table
                for ci in range(ncols):
                    tbl.columns[ci].width = Inches(11.65 / ncols)
                for ri, row in enumerate(rows):
                    for ci, value in enumerate(row):
                        cell = tbl.cell(ri, ci)
                        cell.text = str(value)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = NAVY if ri == 0 else (PALE if ri % 2 else WHITE)
                        cell.margin_left = Inches(0.10)
                        cell.margin_right = Inches(0.08)
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        for para in cell.text_frame.paragraphs:
                            for run in para.runs:
                                run.font.name = "Aptos"
                                run.font.size = Pt(11)
                                run.font.bold = ri == 0
                                run.font.color.rgb = WHITE if ri == 0 else INK
                cursor += height + 0.20
                continue
            text = str(content)
            if kind == "bullet":
                text = "•  " + text
            elif kind == "oli":
                text = "›  " + text
            if is_heading:
                rect(slide, 0.84, cursor + 0.04, 0.05, 0.26, ACCENT)
                textbox(slide, 1.02, cursor, 11.2, height, text, size=16, color=NAVY, bold=True)
            else:
                textbox(slide, 0.92, cursor, 11.35, height, text, size=14 if kind in ("bullet", "oli") else 13,
                        color=INK if kind in ("bullet", "oli") else MUTED)
            cursor += needed

    data = io.BytesIO()
    prs.save(data)
    return data.getvalue()

def to_docx(md: str, title: str = "", template: str = "standard") -> bytes:
    """markdown → docx。标题降一级进文档，表格用真实 Word 表格。

    _clean 产出的 \n 在这里**无需任何转换**：python-docx 的 _RunContentAppender
    遇 \n 就发 add_br()，表格单元格、add_paragraph、List Bullet、add_heading
    四条路径实测均产出 <w:br/>。别再手动拆成多个 paragraph——
    那会把行内换行升级成段间距，反而改坏排版。
    """
    import docx
    from docx.shared import Inches, Pt, RGBColor
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = docx.Document()
    section = doc.sections[0]
    if template == "compact":
        section.top_margin = section.bottom_margin = Inches(0.55)
        section.left_margin = section.right_margin = Inches(0.6)
    normal = doc.styles["Normal"]
    normal.font.name = "Aptos"
    normal.font.size = Pt(10 if template == "compact" else 10.5)
    normal.font.color.rgb = RGBColor(0x24, 0x32, 0x42)
    normal.paragraph_format.space_after = Pt(3 if template == "compact" else 6)
    for level, size in ((1, 22), (2, 17), (3, 13)):
        style = doc.styles[f"Heading {level}"]
        style.font.name = "Aptos Display"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor(0x13, 0x4D, 0x70)
        style.paragraph_format.space_before = Pt(12)
        style.paragraph_format.space_after = Pt(5)
    doc.core_properties.title = title or "技能产出"
    doc.add_heading(title or "技能产出", level=0)
    for b in parse_blocks(md):
        if b.kind.startswith("h") and isinstance(b.text, str):
            doc.add_heading(b.text, level=min(int(b.kind[1]) + 1, 6))
        elif b.kind == "table":
            rows = b.text
            table = doc.add_table(rows=len(rows), cols=len(rows[0]))
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    cell = table.cell(r, c)
                    cell.text = str(value)
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), "13243A" if r == 0 else ("F2F6FA" if r % 2 else "FFFFFF"))
                    cell._tc.get_or_add_tcPr().append(shade)
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            run.font.name = "Aptos"
                            run.font.size = Pt(9 if template == "compact" else 10)
                            run.font.bold = r == 0
                            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF) if r == 0 else RGBColor(0x24, 0x32, 0x42)
            header_props = table.rows[0]._tr.get_or_add_trPr()
            repeat = OxmlElement("w:tblHeader")
            repeat.set(qn("w:val"), "true")
            header_props.append(repeat)
        elif b.kind == "bullet":
            doc.add_paragraph(str(b.text), style="List Bullet")
        elif b.kind == "oli":
            doc.add_paragraph(str(b.text), style="List Number")
        else:
            doc.add_paragraph(str(b.text))
    data = io.BytesIO()
    doc.save(data)
    return data.getvalue()


def to_pdf(md: str, title: str = "", template: str = "standard") -> bytes:
    """markdown → pdf（ReportLab，注册中文系统字体）。

    逐候选找可用字体：Linux 文泉驿或 Windows 微软雅黑/黑体/宋体；都没有就报错，
    由调用方把提示接进回复——宁缺毋滥，不生成乱码 PDF。
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (
        Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
    )

    font_ok = False
    for regular, bold in (
        ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
        ("C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/simhei.ttf"),
        ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/simsun.ttc"),
    ):
        try:
            pdfmetrics.registerFont(TTFont("CJK", regular, subfontIndex=0))
            pdfmetrics.registerFont(TTFont("CJK-Bold", bold, subfontIndex=0))
            font_ok = True
            break
        except Exception:  # noqa: BLE001
            continue
    if not font_ok:
        raise RuntimeError(
            "PDF 导出需要中文字体：未找到可用的文泉驿/微软雅黑/黑体/宋体字体，"
            "可改用 xlsx/docx 导出"
        )

    styles = getSampleStyleSheet()
    compact = template == "compact"
    body = ParagraphStyle("cn-body", parent=styles["Normal"], fontName="CJK", fontSize=9 if compact else 10.5,
                          leading=12 if compact else 16, textColor=colors.HexColor("#243242"),
                          spaceAfter=6 if not compact else 3)
    heads = {
        n: ParagraphStyle(
            f"cn-h{n}",
            parent=styles["Heading3"],
            fontName="CJK-Bold",
            fontSize=20 - n * 2,
            leading=24 - n,
            textColor=colors.HexColor("#134D70"),
            spaceBefore=10,
            spaceAfter=5,
        )
        for n in range(1, 7)
    }

    buf = io.BytesIO()
    margins = {"leftMargin": 40, "rightMargin": 40, "topMargin": 36, "bottomMargin": 36} if compact else {}
    doc = SimpleDocTemplate(buf, pagesize=A4, title=title or "技能产出", **margins)
    story: list = [Paragraph(_rl_text(_clean(title)) or "技能产出", heads[1]), Spacer(1, 8)]
    for b in parse_blocks(md):
        if b.kind.startswith("h") and isinstance(b.text, str):
            n = min(int(b.kind[1]), 6)
            story.append(Paragraph(_rl_text(b.text), heads[n]))
            story.append(Spacer(1, 4))
        elif b.kind == "table":
            # 单元格保留裸 \n：ReportLab Table 自己按 \n 切行（已实测），
            # 这里**不能**走 _rl_text——转成 <br/> 会在 PDF 里显示成字面量标签。
            rows = [[str(c) for c in r] for r in b.text]
            page_width = A4[0] - doc.leftMargin - doc.rightMargin
            t = Table(rows, colWidths=[page_width / max(1, len(rows[0]))] * len(rows[0]), repeatRows=1, hAlign="LEFT")
            t.setStyle(TableStyle([
                ("FONTNAME", (0, 0), (-1, -1), "CJK"),
                ("FONTSIZE", (0, 0), (-1, -1), 8 if compact else 9),
                ("FONTNAME", (0, 0), (-1, 0), "CJK-Bold"),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#13243A")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F6FA")]),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D9E2EA")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.append(t)
            story.append(Spacer(1, 6))
        elif b.kind in ("bullet", "oli"):
            story.append(Paragraph(f"• {_rl_text(b.text)}", body))
        else:
            story.append(Paragraph(_rl_text(b.text), body))
    def draw_page(canvas, document):
        canvas.saveState()
        width, _ = A4
        canvas.setStrokeColor(colors.HexColor("#D9E2EA"))
        canvas.setLineWidth(0.5)
        canvas.line(doc.leftMargin, 25, width - doc.rightMargin, 25)
        canvas.setFont("CJK", 8)
        canvas.setFillColor(colors.HexColor("#687686"))
        canvas.drawString(doc.leftMargin, 14, "PRISM  ·  AI 产物")
        canvas.drawRightString(width - doc.rightMargin, 14, str(document.page))
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    return buf.getvalue()


def _xmind_row_topics(headers: list[str], row: list[str]) -> tuple[str, list[str]]:
    values = [(i, str(value)) for i, value in enumerate(row) if str(value).strip()]
    if not values:
        return "", []

    first_index, first_value = values[0]
    first_header = str(headers[first_index]).strip() if first_index < len(headers) else ""
    title = f"{first_header}: {first_value}" if first_index and first_header else first_value
    children = [
        f"{str(headers[i])}: {value}"
        for i, value in values[1:]
        if i < len(headers)
    ]
    return title, children


def to_xmind(md: str, title: str = "") -> bytes:
    """markdown → xmind（XMind 8 与 2021+ 双格式兼容的 zip 包）。

    层级映射：每个表格一个"画布"（根主题=表格前的最近标题），行=一级子主题，
    单元格=叶子。前端 XmindPreview 对两种格式都能解析，双写是为了用户下载后
    无论用哪个版本的 XMind 打开都不落空。
    """
    import json as _json
    from xml.sax.saxutils import escape as _xml_escape

    import zipfile

    blocks = parse_blocks(md)
    sheets: list[tuple[str, TableRows]] = []
    current_title = title or "思维导图"
    for b in blocks:
        if b.kind.startswith("h") and isinstance(b.text, str):
            current_title = b.text
        elif b.kind == "table":
            sheets.append((current_title, b.text))  # type: ignore[arg-type]
    if not sheets:
        # 没有表格：按标题/列表/段落直接成树，内容不丢。
        children: list[dict] = []
        for b in blocks:
            if isinstance(b.text, str) and b.text.strip():
                children.append({"title": b.text.strip()})
        if not children:
            children = [{"title": "（空回复）"}]
        sheets.append((title or "思维导图", children))  # type: ignore[list-item]

    # ---- XMind 2021+ content.json ----
    json_sheets = []
    for heading, rows in sheets:
        root_children: list[dict] = []
        if isinstance(rows, list) and rows and isinstance(rows[0], list):
            headers = rows[0]
            for row in rows[1:]:
                row_title, row_children = _xmind_row_topics(headers, row)
                if not row_title:
                    continue
                node = {"title": row_title}
                if row_children:
                    node["children"] = {"attached": [{"title": text} for text in row_children]}
                root_children.append(node)
        else:
            root_children = rows  # type: ignore[assignment]
        json_sheets.append({
            "id": f"sheet{len(json_sheets) + 1}",
            "class": "sheet",
            "title": heading,
            "rootTopic": {
                "id": f"root{len(json_sheets) + 1}",
                "class": "topic",
                "title": heading,
                "children": {"attached": root_children},
            },
        })

    # ---- XMind 8 content.xml ----
    xml_sheets = []
    for idx, (heading, rows) in enumerate(sheets, 1):
        def topic_xml(text: str, kids: str = "") -> str:
            return f'<topic id="t{idx}_{abs(hash(text)) % 99999}"><title>{_xml_escape(text)}</title>{kids}</topic>'

        if isinstance(rows, list) and rows and isinstance(rows[0], list):
            headers = rows[0]
            items = []
            for row in rows[1:]:
                row_title, row_children = _xmind_row_topics(headers, row)
                if not row_title:
                    continue
                subs = "".join(topic_xml(text) for text in row_children)
                kids = f'<children><topics type="attached">{subs}</topics></children>' if subs else ""
                items.append(topic_xml(row_title, kids))
            inner = "".join(items)
        else:
            # 非表格分支的 rows 是 [{"title": ...}]（见上方"没有表格"的构造），
            # 必须取 title 字段——直接 str(r) 会把 dict 字面量 {'title': ...} 渲染进标题。
            inner = "".join(
                topic_xml(str(r.get("title", "") if isinstance(r, dict) else r))
                for r in rows
            )  # type: ignore[union-attr]
        xml_sheets.append(
            f'<sheet id="s{idx}"><topic id="r{idx}"><title>{_xml_escape(heading)}</title>'
            f'<children><topics type="attached">{inner}</topics></children></topic></sheet>'
        )

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
        f'<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2:0" version="2.0">'
        + "".join(xml_sheets) + "</xmap-content>"
    )

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", _json.dumps(json_sheets, ensure_ascii=False))
        zf.writestr("content.xml", content_xml)
        zf.writestr("metadata.json", '{"creator":{"name":"Prism"}}')
    return data.getvalue()


def export_reply(reply: str, formats: list[str], title: str = "", template: str = "standard") -> tuple[list[dict], list[str]]:
    """把回复转成声明的格式。返回 (产物列表, 失败说明列表)。

    产物条目 {filename, content_type, data}；某个格式失败不拖累其它格式，
    失败原因原样返回——调用方负责把提示接进回复，不静默吞掉。
    """
    produced: list[dict] = []
    errors: list[str] = []
    for fmt in formats:
        entry = EXPORTERS.get(fmt.lower())
        if entry is None:
            errors.append(f"不支持的导出格式：{fmt}（支持 pptx/xlsx/docx/pdf/xmind）")
            continue
        func, ext, mime = entry
        try:
            data = func(reply, title, template=template) if fmt.lower() in {"docx", "pdf"} else func(reply, title)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{fmt} 导出失败：{exc}")
            continue
        base = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", (title or "技能产出")).strip("_")[:60] or "技能产出"
        produced.append({"filename": f"{base}{ext}", "content_type": mime, "data": data})
    return produced, errors


# 格式名 → (转换函数, 扩展名, MIME)。export 契约只认这四种，加格式在这里加一行。
EXPORTERS: dict[str, tuple] = {
    "pptx": (to_pptx, ".pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    "xlsx": (to_xlsx, ".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "docx": (to_docx, ".docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "pdf": (to_pdf, ".pdf", "application/pdf"),
    "xmind": (to_xmind, ".xmind", "application/vnd.xmind.workbook"),
}
