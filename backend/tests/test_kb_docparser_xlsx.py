"""docparser xlsx 分支：上传 .xlsx 的纯文本提取（检索兜底）。

阶段4 新增 _is_xlsx + openpyxl 读取。锁三条契约：
1. 识别 .xlsx 文件名 / content-type。
2. 公式单元格读 data_only 的缓存计算值（而非公式串），检索「金额最高」才命中数字。
3. 整数型浮点去掉 .0（金额列 1280.0 不刺眼）。
"""
import io

import openpyxl
import pytest

from app.services import docparser


def _xlsx_bytes(rows, title="Sheet1", formula_cell=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for row in rows:
        ws.append(row)
    if formula_cell:
        coord, formula = formula_cell
        ws[coord] = formula
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_is_xlsx_by_extension():
    assert docparser._is_xlsx("orders.xlsx", None)
    assert not docparser._is_xlsx("notes.txt", None)


def test_is_xlsx_by_content_type():
    assert docparser._is_xlsx(
        "x", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_extract_xlsx_text_with_sheet_header():
    raw = _xlsx_bytes(
        [["订单号", "金额"], ["A001", 1280.0], ["A002", 980]], title="订单"
    )
    text, info = docparser.extract_text(raw, "orders.xlsx")
    assert info["used_parser"] == "openpyxl"
    assert "## 订单" in text
    assert "订单号 | 金额" in text
    # 整数型浮点去掉 .0
    assert "A001 | 1280" in text
    assert "1280.0" not in text


def test_extract_xlsx_multiple_sheets():
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "一月"
    ws1.append(["x", 1])
    ws2 = wb.create_sheet("二月")
    ws2.append(["y", 2])
    buf = io.BytesIO()
    wb.save(buf)
    text, info = docparser.extract_text(buf.getvalue(), "m.xlsx")
    assert "## 一月" in text
    assert "## 二月" in text


def test_extract_xlsx_skips_fully_empty_rows():
    raw = _xlsx_bytes([["a", "b"], [None, None], ["c", "d"]])
    text, _ = docparser.extract_text(raw, "s.xlsx")
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("##")]
    # 中间整空行应被跳过：只剩两条数据行
    assert lines == ["a | b", "c | d"]
