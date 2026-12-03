"""阶段4：xlsx 导入/导出 content_json 双向转换（service 层纯函数）。

锁三条契约：
1. 公式格 → {f,v}（公式串 + 缓存值）；标量原样；整数型浮点去 .0。
2. 多工作表按序保留 name。
3. export：公式格写回公式串（Excel 打开自动重算）；标量原样。
"""
import io

import openpyxl

from app.services import knowledge as K


def _xlsx(rows_by_sheet, formulas=None):
    """rows_by_sheet: {sheet_name: [[...]]}；formulas: {(sheet,coord): formula}。"""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(title=name)
        for row in rows:
            ws.append(row)
    for (name, coord), f in (formulas or {}).items():
        wb[name][coord] = f
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_scalar_and_int_float():
    raw = _xlsx({"订单": [["号", "额"], ["A001", 1280.0], ["A002", 980]]})
    cj, notes = K._xlsx_to_workbook_json(raw)
    rows = cj["sheets"][0]["rows"]
    assert cj["sheets"][0]["name"] == "订单"
    assert rows[1] == ["A001", 1280]  # 1280.0 去 .0
    assert rows[2] == ["A002", 980]
    assert notes is None


def test_import_formula_cell_keeps_f_and_v():
    raw = _xlsx(
        {"S": [["a", "b"], [10, 20]]},
        formulas={("S", "C2"): "=A2+B2"},
    )
    cj, _ = K._xlsx_to_workbook_json(raw)
    cell = cj["sheets"][0]["rows"][1][2]
    assert isinstance(cell, dict)
    assert cell["f"] == "=A2+B2"
    assert "v" in cell  # 缓存值（无 Excel 计算时可能为 None）


def test_import_multiple_sheets_in_order():
    raw = _xlsx({"一月": [["x", 1]], "二月": [["y", 2]], "三月": [["z", 3]]})
    cj, _ = K._xlsx_to_workbook_json(raw)
    assert [s["name"] for s in cj["sheets"]] == ["一月", "二月", "三月"]


def test_import_trims_trailing_empty_rows():
    raw = _xlsx({"S": [["a", "b"], ["c", "d"], [None, None], [None, None]]})
    cj, _ = K._xlsx_to_workbook_json(raw)
    assert cj["sheets"][0]["rows"] == [["a", "b"], ["c", "d"]]


def test_json_cell_to_xlsx_formula_and_scalar():
    assert K._json_cell_to_xlsx({"f": "=B2*2", "v": 10}) == "=B2*2"
    assert K._json_cell_to_xlsx({"v": 5}) == 5
    assert K._json_cell_to_xlsx("txt") == "txt"
    assert K._json_cell_to_xlsx(42) == 42


def test_round_trip_formula_preserved():
    raw = _xlsx(
        {"订单": [["号", "额"], ["A001", 1280.0]]},
        formulas={("订单", "C2"): "=B2*2"},
    )
    cj, _ = K._xlsx_to_workbook_json(raw)
    # 模拟 export：content_json → xlsx
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sheet in cj["sheets"]:
        ws = wb.create_sheet(title=sheet["name"])
        for row in sheet["rows"]:
            ws.append([K._json_cell_to_xlsx(c) for c in row])
    buf = io.BytesIO()
    wb.save(buf)
    rt = openpyxl.load_workbook(io.BytesIO(buf.getvalue()), data_only=False)
    assert rt["订单"]["C2"].value == "=B2*2"
    assert rt["订单"]["B2"].value == 1280
