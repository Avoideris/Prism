"""Word 文档 ⇄ ProseMirror JSON 双向转换（阶段3）。

锁的行为契约：

1. **导入**：python-docx 读 .docx → PM doc。标题样式→heading(level)、
   List Bullet/Number→bulletList/orderedList、Quote→blockquote、
   表格→table(tableHeader/tableCell)、run 的 bold/italic→marks。
2. **段落—表格顺序**：按 body XML 真实次序，不是先所有段落再所有表格。
3. **导出**：PM doc → .docx，用真实 Word 结构（Heading/List/Table），
   不是把纯文本塞一个段落——导出件 Word 可继续编辑。
4. **往返不丢主结构**：导入→导出→再导入，标题层级/列表/表格/加粗保持。
5. **诚实降级**：含页眉页脚/图片时 notes 明示丢失，不假装完整保真。
6. **空与异常稳健**：空 doc / 非 dict content_json 不炸。
"""
from __future__ import annotations

import io

import pytest

from app.services import docx_convert


def _make_docx(builder) -> bytes:
    import docx

    d = docx.Document()
    builder(d)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_import_headings_and_paragraph():
    def build(d):
        d.add_heading("设计文档", level=1)
        d.add_heading("背景", level=2)
        d.add_paragraph("这是正文第一段。")

    pm, info = docx_convert.docx_to_pm(_make_docx(build))
    types = [(n["type"], n.get("attrs", {}).get("level")) for n in pm["content"]]
    assert ("heading", 1) in types
    assert ("heading", 2) in types
    assert ("paragraph", None) in types
    assert info["used_parser"] == "python-docx"


def test_import_run_marks():
    def build(d):
        p = d.add_paragraph("")
        r1 = p.add_run("粗")
        r1.bold = True
        r2 = p.add_run("斜")
        r2.italic = True

    pm, _ = docx_convert.docx_to_pm(_make_docx(build))
    para = next(n for n in pm["content"] if n["type"] == "paragraph")
    marks_by_text = {c["text"]: {m["type"] for m in c.get("marks", [])} for c in para["content"]}
    assert marks_by_text["粗"] == {"bold"}
    assert marks_by_text["斜"] == {"italic"}


def test_import_lists():
    def build(d):
        d.add_paragraph("要点一", style="List Bullet")
        d.add_paragraph("要点二", style="List Bullet")
        d.add_paragraph("步骤一", style="List Number")

    pm, _ = docx_convert.docx_to_pm(_make_docx(build))
    kinds = [n["type"] for n in pm["content"]]
    assert "bulletList" in kinds
    assert "orderedList" in kinds
    bullet = next(n for n in pm["content"] if n["type"] == "bulletList")
    assert len(bullet["content"]) == 2  # 两个要点合进同一个列表


def test_import_table_header_cells():
    def build(d):
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "订单号"
        t.cell(0, 1).text = "金额"
        t.cell(1, 0).text = "A001"
        t.cell(1, 1).text = "1280"

    pm, _ = docx_convert.docx_to_pm(_make_docx(build))
    table = next(n for n in pm["content"] if n["type"] == "table")
    rows = table["content"]
    assert rows[0]["content"][0]["type"] == "tableHeader"
    assert rows[1]["content"][0]["type"] == "tableCell"


def test_paragraph_table_order_preserved():
    """段落在表格前、表格在段落后的真实次序必须保留。"""
    def build(d):
        d.add_paragraph("表格前的说明")
        t = d.add_table(rows=1, cols=1)
        t.cell(0, 0).text = "表体"
        d.add_paragraph("表格后的说明")

    pm, _ = docx_convert.docx_to_pm(_make_docx(build))
    kinds = [n["type"] for n in pm["content"]]
    ti = kinds.index("table")
    assert kinds.index("paragraph") < ti < kinds.index("paragraph", ti)


def test_export_builds_word_structure():
    import docx

    pm = {
        "type": "doc",
        "content": [
            {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "标题"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "正文"}]},
            {"type": "bulletList", "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "项"}]}]},
            ]},
            {"type": "table", "content": [
                {"type": "tableRow", "content": [
                    {"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "列A"}]}]},
                    {"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "列B"}]}]},
                ]},
                {"type": "tableRow", "content": [
                    {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "1"}]}]},
                    {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "2"}]}]},
                ]},
            ]},
        ],
    }
    data = docx_convert.pm_to_docx(pm)
    d = docx.Document(io.BytesIO(data))
    styles = [p.style.name for p in d.paragraphs]
    assert any(s == "Heading 1" for s in styles)
    assert any(s == "List Bullet" for s in styles)
    assert len(d.tables) == 1
    assert [c.text for c in d.tables[0].rows[0].cells] == ["列A", "列B"]


def test_round_trip_preserves_structure():
    """导入 → 导出 → 再导入：标题/列表/表格/加粗结构不丢。"""
    def build(d):
        d.add_heading("一级", level=1)
        p = d.add_paragraph("")
        r = p.add_run("加粗文本")
        r.bold = True
        d.add_paragraph("项一", style="List Bullet")
        t = d.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "H1"
        t.cell(0, 1).text = "H2"
        t.cell(1, 0).text = "v1"
        t.cell(1, 1).text = "v2"

    pm1, _ = docx_convert.docx_to_pm(_make_docx(build))
    exported = docx_convert.pm_to_docx(pm1)
    pm2, _ = docx_convert.docx_to_pm(exported)

    def kinds(pm):
        return [n["type"] for n in pm["content"]]

    assert ("heading" in kinds(pm2)) and ("bulletList" in kinds(pm2)) and ("table" in kinds(pm2))
    # 加粗 mark 存活
    para = next(n for n in pm2["content"] if n["type"] == "paragraph")
    assert any("bold" in {m["type"] for m in c.get("marks", [])} for c in para.get("content", []))
    # 表头文本存活
    table = next(n for n in pm2["content"] if n["type"] == "table")
    header_texts = [
        cell["content"][0]["content"][0]["text"]
        for cell in table["content"][0]["content"]
    ]
    assert header_texts == ["H1", "H2"]


def test_export_handles_empty_and_malformed():
    # 空 doc 不炸
    assert docx_convert.pm_to_docx({"type": "doc", "content": []})
    # 非 dict / None 不炸（退回空文档）
    assert docx_convert.pm_to_docx(None)
    assert docx_convert.pm_to_docx("not json {")
    # str 形式的 content_json 也认
    import json

    s = json.dumps({"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "x"}]}]})
    assert docx_convert.pm_to_docx(s)


def test_import_header_footer_note():
    """含页眉页脚时 notes 明示（诚实降级）。"""
    def build(d):
        section = d.sections[0]
        section.header.paragraphs[0].text = "公司机密"
        d.add_paragraph("正文")

    pm, info = docx_convert.docx_to_pm(_make_docx(build))
    assert "notes" in info
    assert "页眉" in info["notes"] or "页脚" in info["notes"]
