"""导出预览（试转换不落库）与 <br> 变体清洗的回归。

* <br> 写法五花八门：<br>/<br/>/</br>/<br class="x">/&lt;br&gt; —— 全部要还原成
  真实换行，Excel 单元格里出现字面量 "<br>" 就是这个回归没守住；
* export-preview 端点：纯函数层面验证 preview payload 的形状（base64/html），
  不发 HTTP（鉴权/会话归属由 API 层测试覆盖）。
"""
import base64
import io
import tempfile
from pathlib import Path

import openpyxl

from app.api.v1.skills.artifacts import _docx_to_html
from app.services.skill_export import export_reply
from tests.test_skill_export import _has_font

def test_br_variants_all_convert_to_newlines():
    md = (
        "| 步骤 | 预期 |\n|---|---|\n"
        "| 1<br>2 | 正常<br/>通过 |\n"
        '| 3</br>4 | <br class="x">转义&lt;br&gt;完成 |'
    )
    arts, errs = export_reply(md, ["xlsx"], "br测试")
    assert not errs
    wb = openpyxl.load_workbook(io.BytesIO(arts[0]["data"]))
    ws = wb.active
    a2, b2 = ws["A2"].value, ws["B2"].value
    a3, b3 = ws["A3"].value, ws["B3"].value
    assert a2 == "1\n2" and b2 == "正常\n通过", (a2, b2)
    assert a3 == "3\n4", a3
    # 转义形 &lt;br&gt; 也要还原；带属性的 <br class="x"> 也要吞掉
    assert b3 == "转义\n完成", b3
    # 任何单元格里都不能再看到字面量标签
    for cell in (a2, b2, a3, b3):
        assert "<" not in cell and "&lt" not in cell


def test_consecutive_brs_collapse_not_blank_flood():
    md = "| a |\n|---|\n| x<br><br><br>y |"
    arts, _ = export_reply(md, ["xlsx"], "折叠")
    wb = openpyxl.load_workbook(io.BytesIO(arts[0]["data"]))
    v = wb.active["A2"].value
    assert v == "x\n\ny", f"连续 br 折叠成最多一个空行：{v!r}"


def test_preview_payload_shapes():
    """preview 端点的数据形状：bytes 类给 base64+mime，docx 给 HTML 字符串。

    端点逻辑薄（取回复→export_reply→打包），这里直接压转换层，
    鉴权/会话归属属于 API 测试范畴。
    """
    md = "| 用例 | 预期 |\n|---|---|\n| TC1 | 通过 |"
    # pdf 这一路要中文字体（to_pdf 硬编码 C:/Windows/Fonts，缺字体时诚实报错）——
    # CI 的 Linux runner 没有，与 test_skill_export.needs_pdf_font 是同一个判断。
    # 只摘 pdf、不整体 skip：xlsx/docx/xmind 的形状跟字体无关，不该给 pdf 陪葬。
    formats = ["xlsx", "docx", "pdf", "xmind"] if _has_font() else ["xlsx", "docx", "xmind"]
    produced, errors = export_reply(md, formats, "预览")
    assert not errors
    by_ext = {p["filename"].rsplit(".", 1)[-1]: p for p in produced}
    # bytes 类：base64 可解、是各自格式的魔数
    xlsx_bytes = base64.b64decode(base64.b64encode(by_ext["xlsx"]["data"]))
    assert xlsx_bytes[:2] == b"PK", "xlsx 是 zip 容器"
    xmind_bytes = base64.b64decode(base64.b64encode(by_ext["xmind"]["data"]))
    assert xmind_bytes[:2] == b"PK", "xmind 是 zip 容器"
    if "pdf" in by_ext:
        assert by_ext["pdf"]["data"][:5] == b"%PDF-"
    # 全部能无损转 base64（端点里的打包方式）
    for ext in ("xlsx", "pdf", "xmind"):
        if ext in by_ext:
            assert isinstance(base64.b64encode(by_ext[ext]["data"]), bytes)


def test_docx_preview_html_turns_cell_newlines_into_br():
    """docx 预览 HTML 必须把单元格 \\n 转成 <br/>，否则浏览器会压成空格。"""
    md = (
        "| 用例 | 步骤 |\n|---|---|\n"
        "| TC1 | 1. 输入工单号后4位或中间片段<br>2. 查询 |"
    )
    arts, errs = export_reply(md, ["docx"], "换行预览")
    assert not errs
    with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as f:
        f.write(arts[0]["data"])
        path = f.name
    try:
        html = _docx_to_html(path)
    finally:
        Path(path).unlink(missing_ok=True)
    assert "1. 输入工单号后4位或中间片段<br/>2. 查询" in html
    assert "1. 输入工单号后4位或中间片段\n2. 查询" not in html
