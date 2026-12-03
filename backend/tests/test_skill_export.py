"""markdown → xlsx/docx/pdf/xmind 的转换保真：`<br>` 换行、单元格截断、sheet 名防护。

背景：markdown 表格的单元格内换行**只能**写 `<br>`（`| a<br>b |`），语法上放不进真实
换行。转换器早先只清理 `` ` ``/`**`/`*` 三种行内标记，`<br>` 原样落进产物——用户在
Excel 里看到的是字面量 "<br>"。

这些用例钉住的核心认知是：**三门库对 `\n` 的态度并不一致**，所以 `_clean` 只负责统一
成 `\n`，各转换器再按自己的载体承接：

| 载体 | 承接方式 | 若统一转 `<br/>` 会怎样 |
|---|---|---|
| xlsx 单元格 | `Alignment(wrap_text=True)` | 显示字面量 |
| docx（表格/段落/列表/标题） | python-docx 自动发 `<w:br/>` | 显示字面量 |
| ReportLab `Table` 单元格 | 自己按 `\n` 切行 | **显示字面量** |
| ReportLab `Paragraph` | 只认 `<br/>` | —— |

最后一行是唯一需要转换的地方。曾经的错误方案是"全局把 `\n` 转成 `<br/>`"，那会让
PDF 表格里出现一堆 `<br/>` 字样；反向的错误方案是"docx 按 `\n` 拆成多个 paragraph"，
那会把行内换行升级成段间距。两条都由下面的用例挡住。
"""
import io
import json
import os
import zipfile

import pytest

from app.services.skill_export import (
    _XLSX_CELL_LIMIT,
    _cell_value,
    _clean,
    _sheet_name,
    parse_blocks,
    to_docx,
    to_pdf,
    to_xlsx,
    to_xmind,
)

# 三种合法写法：无斜杠、自闭合、带空格且大写。模型三种都会吐。
BR_MD = """# 测试报告

| 用例 | 步骤 |
|---|---|
| 登录 | 1. 打开<br>2. 输入<BR />3. 提交 |
| 查询 | 单行 |

- 列表项<br/>第二行
正文段落<br>第二行
"""


def _has_font() -> bool:
    """to_pdf 硬编码 C:/Windows/Fonts 下的中文字体，缺字体会诚实抛 RuntimeError。"""
    return any(
        os.path.exists(p)
        for p in (
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "C:/Windows/Fonts/simsun.ttc",
        )
    )


needs_pdf_font = pytest.mark.skipif(
    not _has_font(), reason="缺中文系统字体，to_pdf 按设计会拒绝导出"
)


# --------------------------------------------------------------------------
# _clean：四条转换路径的共用入口
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["a<br>b", "a<br/>b", "a<BR />b", "a<br />b", "a< br >b"],
)
def test_all_br_spellings_become_real_newlines(raw):
    """五种写法都要还原成 `\\n`——模型不会只用一种。"""
    assert _clean(raw) == "a\nb"


def test_br_is_replaced_before_inline_markers_are_stripped():
    """`<br>` 承载结构，行内标记只是修饰，顺序反了会丢内容。

    `**粗**<br>`code`` 若先去标记再换 `<br>`，中间态是 `粗<br>code`，仍能换对；
    但 ``a`<br>`b`` 这类把 `<br>` 夹在反引号里的输入，先去标记会把 `<br>` 一起吞掉。
    """
    assert _clean("`a<br>b`") == "a\nb"
    assert _clean("**标题**<br>正文") == "标题\n正文"


def test_table_cell_carries_newline_into_the_block():
    rows = [b for b in parse_blocks(BR_MD) if b.kind == "table"][0].text
    assert rows[1][1] == "1. 打开\n2. 输入\n3. 提交"
    # 单行单元格不受影响
    assert rows[2][1] == "单行"


# --------------------------------------------------------------------------
# xlsx
# --------------------------------------------------------------------------


def test_xlsx_cell_holds_real_newline_and_wraps():
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(BR_MD, "技能")))
    ws = wb[wb.sheetnames[0]]
    assert ws["B2"].value == "1. 打开\n2. 输入\n3. 提交"
    # wrap_text 是换行真正显示出来的前提，少了它 Excel 只显示第一行。
    assert ws["B2"].alignment.wrap_text is True
    assert b"<br" not in to_xlsx(BR_MD, "技能")


def test_xlsx_column_width_uses_longest_line_not_whole_string():
    """多行单元格拿整串长度算宽会把列撑到离谱——按最长的那一行算。"""
    openpyxl = pytest.importorskip("openpyxl")
    md = "| 列 |\n|---|\n| " + "<br>".join(["短"] * 20) + " |"
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(md)))
    ws = wb[wb.sheetnames[0]]
    # 20 段 × 1 字，整串长 39；按最长行只有 1 字 → 宽度落在下限 8。
    assert ws.column_dimensions["A"].width == 8


def test_long_cell_is_not_truncated_at_200():
    """原实现截到 200，多行单元格一超就静默丢数据——那是丢用户内容，不是保护 Excel。"""
    openpyxl = pytest.importorskip("openpyxl")
    md = "| 列 |\n|---|\n| " + "x" * 300 + " |"
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(md)))
    assert len(wb[wb.sheetnames[0]]["A2"].value) == 300


def test_cell_is_truncated_only_at_the_excel_hard_limit_and_says_so():
    over = "y" * (_XLSX_CELL_LIMIT + 100)
    out = _cell_value(over)
    assert len(out) == _XLSX_CELL_LIMIT
    assert out.endswith("…（内容过长已截断）")
    # 恰好等于上限时不截、不加后缀
    exact = _cell_value("z" * _XLSX_CELL_LIMIT)
    assert len(exact) == _XLSX_CELL_LIMIT and exact.endswith("z")


def test_heading_with_br_does_not_break_sheet_name():
    """`## 第一部分<br>补充` 经 _clean 后带 `\\n`，直接当 sheet 名既不可读也易触发写入异常。"""
    assert "\n" not in _sheet_name(_clean("第一部分<br>补充"), set())
    assert _sheet_name(_clean("第一部分<br>补充"), set()) == "第一部分 补充"

    openpyxl = pytest.importorskip("openpyxl")
    md = "## 报告<br>补充\n\n| a |\n|---|\n| 1 |"
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(md)))  # 不抛异常即通过
    assert all("\n" not in n for n in wb.sheetnames)


# --------------------------------------------------------------------------
# docx —— 反向防御：不许有人"顺手"把它改成多 paragraph
# --------------------------------------------------------------------------


def test_docx_keeps_newline_as_a_line_break_inside_one_paragraph():
    """python-docx 的 _RunContentAppender 遇 `\\n` 自动 add_br()。

    钉住 `paragraphs == 1`：拆成多个 paragraph 会把行内换行升级成段间距，
    表格行高突变、排版变形——那是"修复"造出来的新 bug。
    """
    docx = pytest.importorskip("docx")
    d = docx.Document(io.BytesIO(to_docx(BR_MD, "技能")))
    cell = d.tables[0].cell(1, 1)
    assert cell.text == "1. 打开\n2. 输入\n3. 提交"
    assert len(cell.paragraphs) == 1
    assert "<w:br" in cell._tc.xml


def test_docx_body_paragraphs_also_get_line_breaks():
    """段落/列表/标题四条路径与表格单元格行为一致，无需各自转换。"""
    docx = pytest.importorskip("docx")
    d = docx.Document(io.BytesIO(to_docx(BR_MD, "技能")))
    assert any("<w:br" in p._p.xml for p in d.paragraphs)


# --------------------------------------------------------------------------
# pdf —— 表格与段落走**不同**分支，这里各钉一条
# --------------------------------------------------------------------------


@needs_pdf_font
def test_pdf_never_contains_literal_br_tags():
    """ReportLab Table 自己按 `\\n` 切行；对表格转 `<br/>` 会让用户在 PDF 里看到字面量。"""
    reportlab = pytest.importorskip("reportlab")  # noqa: F841
    out = to_pdf(BR_MD, "技能")
    assert out and out[:4] == b"%PDF"
    assert b"<br" not in out


@needs_pdf_font
def test_pdf_survives_unclosed_html_in_body_text():
    """Paragraph 把入参当迷你 HTML 解析，未闭合标签会抛 ValueError 让整份导出失败。

    模型回复里出现半截 HTML 不稀奇，所以 Paragraph 分支统一走 XML 转义。
    """
    reportlab = pytest.importorskip("reportlab")  # noqa: F841
    out = to_pdf("正文 <b>重要 与 a & b < c<br>第二行", "标题 <i>斜")
    assert out and out[:4] == b"%PDF"


@needs_pdf_font
def test_pdf_table_with_br_builds():
    reportlab = pytest.importorskip("reportlab")  # noqa: F841
    md = "| 用例 | 步骤 |\n|---|---|\n| 登录 | 1. 打开<br>2. 输入 |"
    assert to_pdf(md, "技能")[:4] == b"%PDF"


# --------------------------------------------------------------------------
# xmind
# --------------------------------------------------------------------------


def test_xmind_preserves_column_indexes_when_cells_are_empty():
    md = "| A | B | C |\n|---|---|---|\n| x |  | z |"
    z = zipfile.ZipFile(io.BytesIO(to_xmind(md)))
    content = json.loads(z.read("content.json").decode("utf-8"))
    serialized = json.dumps(content, ensure_ascii=False)
    assert '"title": "x"' in serialized
    assert '"title": "C: z"' in serialized
    assert "B: z" not in serialized

    xml = z.read("content.xml").decode("utf-8")
    assert "C: z" in xml
    assert "B: z" not in xml


def test_xmind_node_titles_keep_newlines():
    """XMind 两种格式都原生承载 `\\n`：JSON 走 json.dumps 转义，XML 里换行是合法文本。"""
    z = zipfile.ZipFile(io.BytesIO(to_xmind(BR_MD, "技能")))
    content = json.loads(z.read("content.json").decode("utf-8"))
    titles = json.dumps(content, ensure_ascii=False)
    assert "1. 打开\\n2. 输入" in titles
    assert "<br" not in titles

    xml = z.read("content.xml").decode("utf-8")
    assert "<br" not in xml


# --------------------------------------------------------------------------
# 回归护栏：没有 <br> 的输入，四种格式的产物与从前一致
# --------------------------------------------------------------------------


PLAIN_MD = "# 标题\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- 项目\n正文\n"


def test_plain_markdown_is_unaffected():
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(io.BytesIO(to_xlsx(PLAIN_MD)))
    ws = wb[wb.sheetnames[0]]
    assert [ws["A1"].value, ws["B1"].value, ws["A2"].value] == ["a", "b", "1"]
    assert "\n" not in (ws["A2"].value or "")
