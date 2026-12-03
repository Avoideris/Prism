"""知识库结构化归档层（`services/docarchive`）的回归钉。

这一组锁的是三件会**静默**出错的事：

1. **老库的检索结果一个字节都不许变。** `doc_type` 为 text / pdf / 未识别时本层必须
   返回 `None`（把活交回 `file_path` 原文 + `chunk_text`），而不是"尽力而为"地
   自己抽一份文本——后者会让同一份文档在迁移前后召回不同的切片，且全链路无一处报错。
2. **表格切片必须自带表头。** 断言每块都带 `[Sheet: …]` 定位头与表头行。少了表头，
   命中的切片就是一堆没有列名的数字，模型答不出"哪个订单金额最高"。
3. **降级要诚实。** 坏 JSON / 不是 dict / 结构不认识 → `None`，不许"看着像解析成功"。
   与它配对的是 `[]`：派生跑通了但确实没内容，这是**可信**的结果，调用方不该再回退。
"""
from __future__ import annotations

import json

import pytest

from app.services.docarchive import (
    DEFAULT_ROWS_PER_CHUNK,
    cell_text,
    chunk_blocks,
    detect_doc_type,
    to_plain_text,
)
from app.services.embedding import chunk_text
from app.services.skill_export import parse_blocks


# ==================== 造 PM 文档的小工具 ====================
def _text(value: str) -> dict:
    return {"type": "text", "text": value}


def _para(value: str) -> dict:
    return {"type": "paragraph", "content": [_text(value)]}


def _heading(level: int, value: str) -> dict:
    return {"type": "heading", "attrs": {"level": level}, "content": [_text(value)]}


def _doc(*blocks: dict) -> dict:
    return {"type": "doc", "content": list(blocks)}


def _pm_table(rows: list[list[str]]) -> dict:
    return {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [_para(cell)]} for cell in row
                ],
            }
            for row in rows
        ],
    }


def _workbook(*sheets: tuple[str, list[list]]) -> dict:
    return {
        "kind": "workbook",
        "sheets": [{"name": name, "rows": rows} for name, rows in sheets],
    }


# ==================== 类型识别 ====================
@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("笔记.md", "md"),
        ("笔记.MARKDOWN", "md"),
        ("组件.mdx", "md"),
        ("规范.docx", "docx"),
        ("订单.xlsx", "xlsx"),
        ("订单.xlsm", "xlsx"),
        ("说明.txt", "text"),
        ("白皮书.pdf", "text"),   # PDF 继续走既有纯文本路径
        ("没有扩展名", "text"),
        ("", "text"),
        ("老格式.doc", "text"),    # .doc/.xls 不在支持范围，诚实落回纯文本
    ],
)
def test_detect_doc_type(filename, expected):
    assert detect_doc_type(filename) == expected


# ==================== 老路径零回归 ====================
@pytest.mark.parametrize("doc_type", ["text", "pdf", "", "unknown", "html"])
def test_non_structured_types_are_left_to_the_plain_path(doc_type):
    """非结构化类型必须两手都空：本层不认识，调用方照旧读文件。

    这里传的是**合法**的 PM JSON —— 断言的重点是"类型不对就不接活"，
    而不是"内容解析不了"。两者混淆会让老库悄悄换一条切片路径。
    """
    doc = _doc(_para("一些正文"))
    assert to_plain_text(doc_type, doc) is None
    assert chunk_blocks(doc_type, doc) is None


@pytest.mark.parametrize(
    "broken",
    [
        None,
        "",
        "not json at all",
        "{unclosed",
        json.dumps([1, 2, 3]),      # 合法 JSON 但不是对象
        json.dumps("just a string"),
        12345,
    ],
)
def test_broken_content_json_degrades_instead_of_guessing(broken):
    assert to_plain_text("md", broken) is None
    assert chunk_blocks("md", broken) is None


def test_valid_json_string_is_accepted_like_a_dict():
    """content_json 从库里/HTTP 来是 str，同进程里是 dict —— 两条路必须同结果。"""
    doc = _doc(_heading(1, "标题"), _para("正文"))
    assert to_plain_text("md", json.dumps(doc)) == to_plain_text("md", doc) == "# 标题\n正文"


# ==================== 单元格 ====================
def test_cell_text_covers_formula_scalar_and_blank():
    # None：xlsx 的合并单元格只有左上角有值，其余读出来就是 None
    assert cell_text(None) == ""
    assert cell_text("文本") == "文本"
    # 整数型浮点去掉多余的 .0 —— 金额列写成 1280.0 很刺眼
    assert cell_text(1280.0) == "1280"
    assert cell_text(3.5) == "3.5"
    assert cell_text(True) == "TRUE"
    assert cell_text(False) == "FALSE"
    # 公式：公式文本 + 缓存值都要。只留公式答不出数，只留值丢了"这是算出来的"
    assert cell_text({"f": "=SUM(B2:B10)", "v": 1280}) == "=SUM(B2:B10) → 1280"
    assert cell_text({"f": "=SUM(B2:B10)"}) == "=SUM(B2:B10)"
    assert cell_text({"v": 42}) == "42"
    assert cell_text({}) == ""


def test_cell_text_truncates_giant_cells_with_a_visible_marker():
    giant = "字" * 5000
    out = cell_text(giant)
    assert len(out) < len(giant)
    assert out.startswith("字" * 100)
    # 截断必须留痕，否则用户以为整格都进了索引
    assert out.endswith("（内容过长已截断）")


# ==================== PM → 文本 ====================
def test_pm_to_text_renders_the_structures_that_matter_for_retrieval():
    doc = _doc(
        _heading(1, "接口鉴权"),
        _para("所有请求都要带 token。"),
        _heading(2, "签名算法"),
        {
            "type": "bulletList",
            "content": [
                {"type": "listItem", "content": [_para("第一步")]},
                {"type": "listItem", "content": [_para("第二步")]},
            ],
        },
        {
            "type": "orderedList",
            "content": [
                {"type": "listItem", "content": [_para("甲")]},
                {"type": "listItem", "content": [_para("乙")]},
            ],
        },
        {"type": "blockquote", "content": [_para("注意时效")]},
        {"type": "codeBlock", "content": [_text("curl -X GET /api")]},
    )
    text = to_plain_text("md", doc)
    assert "# 接口鉴权" in text
    assert "## 签名算法" in text
    for expected in ("- 第一步", "- 第二步", "1. 甲", "2. 乙", "> 注意时效", "curl -X GET /api"):
        assert expected in text


def test_pm_to_text_keeps_images_and_hard_breaks_readable():
    doc = _doc(
        {"type": "paragraph", "content": [
            _text("上行"),
            {"type": "hardBreak"},
            _text("下行"),
        ]},
        {"type": "image", "attrs": {"alt": "架构图"}},
    )
    text = to_plain_text("md", doc)
    assert "上行\n下行" in text
    # 图片正文拿不到，但 alt 是它留给检索的唯一线索，不能丢
    assert "架构图" in text


def test_pm_table_text_stays_a_table_for_the_export_parser():
    """跨模块口径：PM 表格摊平后必须仍是 `parse_blocks` 认得出的表格。

    这条是刻意的。归档层与导出层（`skill_export`）对"什么算表格"若判定分歧，
    知识库检索命中的表格会与导出的 xlsx 长得不一样。`lib/markdownBlocks.ts`
    用 fixture 锁同一件事，这里用真函数锁。
    """
    doc = _doc(_para("下表是接口清单"), _pm_table([["接口", "方法"], ["/login", "POST"]]))
    text = to_plain_text("md", doc)
    blocks = parse_blocks(text)
    tables = [b for b in blocks if b.kind == "table"]
    assert len(tables) == 1
    assert tables[0].text == [["接口", "方法"], ["/login", "POST"]]


def test_pm_to_text_collapses_blank_line_noise_but_keeps_paragraph_gaps():
    doc = _doc(_para("甲"), _para(""), _para(""), _para(""), _para("乙"))
    # 段间空行要留（chunk_text 靠它分段），但 3+ 连续空行折成 2
    assert to_plain_text("md", doc) == "甲\n\n乙"


def test_pm_to_text_tolerates_unknown_blocks():
    """不认识的块取它的行内文本 —— 整块丢掉才是更坏的选择。"""
    doc = _doc({"type": "callout", "content": [_text("新增能力")]})
    assert "新增能力" in (to_plain_text("md", doc) or "")


# ==================== md 切片：与既有纯文本路径同口径 ====================
def test_md_chunks_are_exactly_chunk_text_over_the_derived_text():
    doc = _doc(_heading(2, "订单"), _para("字" * 900))
    derived = to_plain_text("md", doc)
    assert chunk_blocks("md", doc) == chunk_text(derived)


def test_md_with_no_text_is_empty_list_not_none():
    """`[]` 是可信结果：派生跑通了，只是没内容。调用方不该再回退到文件原文。"""
    assert chunk_blocks("md", _doc()) == []


# ==================== docx 切片：补章节上下文 ====================
def test_docx_chunks_carry_the_section_path():
    """Word 的标题层级是**格式**，摊平后不留痕迹 —— 所以 docx 每节要补 `[章节: …]`。

    没有它，一份 40 页的规范被切碎后每块都像"孤立的条款"。
    """
    doc = _doc(
        _heading(1, "第三章 接口规范"),
        _para("本章定义全部接口。"),
        _heading(2, "3.1 鉴权"),
        _para("鉴权使用 Bearer token。"),
    )
    chunks = chunk_blocks("docx", doc)
    assert chunks
    assert all(c.startswith("[章节: ") for c in chunks)
    assert any("第三章 接口规范" in c and "3.1 鉴权" in c for c in chunks)
    assert any("Bearer token" in c for c in chunks)


def test_docx_section_path_pops_back_on_a_shallower_heading():
    doc = _doc(
        _heading(1, "甲"),
        _heading(2, "甲一"),
        _para("甲一的内容。"),
        _heading(1, "乙"),      # 回到一级：路径必须只剩「乙」，不能还挂着「甲一」
        _para("乙的内容。"),
    )
    chunks = chunk_blocks("docx", doc)
    assert any(c.startswith("[章节: 甲 > 甲一]") for c in chunks)
    assert any(c.startswith("[章节: 乙]") for c in chunks)
    assert not any("甲 > 甲一" in c and "乙的内容" in c for c in chunks)


def test_docx_preamble_before_any_heading_has_no_section_prefix():
    doc = _doc(_para("这是没有标题的开场白。"), _heading(1, "正文"), _para("有标题了。"))
    chunks = chunk_blocks("docx", doc)
    assert any(c == "这是没有标题的开场白。" for c in chunks)
    assert any(c.startswith("[章节: 正文]") for c in chunks)


# ==================== xlsx 切片 ====================
def test_xlsx_block_carries_locator_and_repeats_the_header():
    wb = _workbook(
        ("订单明细", [
            ["订单号", "客户", "金额"],
            ["A0001", "张三", 1280],
            ["A0002", "李四", 640],
        ])
    )
    assert chunk_blocks("xlsx", wb) == [
        "[Sheet: 订单明细 | 行 1-2 | 共 2 行]\n"
        "订单号 | 客户 | 金额\n"
        "A0001 | 张三 | 1280\n"
        "A0002 | 李四 | 640"
    ]


def test_xlsx_every_block_repeats_the_header():
    """核心不变式：任意一块**单独**拿出来都要能读懂。所以表头逐块重来。"""
    rows = [["id", "名称"]] + [[f"r{i}", f"名称{i}"] for i in range(1, 46)]
    chunks = chunk_blocks("xlsx", _workbook(("大表", rows)))
    assert len(chunks) > 1
    for chunk in chunks:
        lines = chunk.split("\n")
        assert lines[0].startswith("[Sheet: 大表 | 行 ")
        assert lines[1] == "id | 名称"


def test_xlsx_row_ranges_are_contiguous_and_complete():
    rows = [["id", "名称"]] + [[f"r{i}", f"名称{i}"] for i in range(1, 46)]
    chunks = chunk_blocks("xlsx", _workbook(("大表", rows)))
    seen: list[int] = []
    for chunk in chunks:
        head = chunk.split("\n")[0]
        # [Sheet: 大表 | 行 1-20 | 共 45 行]
        rng = head.split("行 ")[1].split(" |")[0]
        lo, hi = (int(x) for x in rng.split("-"))
        assert 1 <= lo <= hi <= 45
        seen.extend(range(lo, hi + 1))
    # 不重不漏：45 行数据行正好被覆盖一次
    assert seen == list(range(1, 46))


def test_xlsx_never_exceeds_rows_per_chunk():
    rows = [["id"]] + [[f"r{i}"] for i in range(1, 101)]
    chunks = chunk_blocks("xlsx", _workbook(("表", rows)), rows_per_chunk=10)
    for chunk in chunks:
        assert len(chunk.split("\n")) - 2 <= 10   # 去掉定位头与表头行


def test_xlsx_splits_early_when_rows_are_long():
    """行数没到顶但字符到顶也要先结算 —— 否则块会越长越离谱，向量被稀释。"""
    rows = [["id", "内容"]] + [[f"r{i}", "字" * 300] for i in range(1, 21)]
    chunks = chunk_blocks("xlsx", _workbook(("长表", rows)), max_block_chars=200)
    assert len(chunks) > 1
    for chunk in chunks:
        body = chunk.split("\n")[2:]      # 数据行
        assert len(body) >= 1
        assert len("\n".join(body)) <= 200 + 400   # 单行自身可能超预算，见实现说明


def test_xlsx_header_only_sheet_still_yields_the_field_list():
    """只有表头没有数据行：它是这份表的「字段说明」，有检索价值，不能丢。"""
    chunks = chunk_blocks("xlsx", _workbook(("空表", [["订单号", "金额"]])))
    assert chunks == ["[Sheet: 空表 | 无数据行（仅表头）]\n订单号 | 金额"]


def test_xlsx_fully_empty_sheet_yields_nothing_but_stays_a_list():
    """整本空 → `[]`（可信的空），不是 `None`（那会让调用方去读文件原文）。"""
    wb = _workbook(("空", [[], [None, None]]))
    assert to_plain_text("xlsx", wb) == ""
    assert chunk_blocks("xlsx", wb) == []


def test_xlsx_missing_header_cells_get_positional_placeholders():
    """合并单元格只有左上角有值 → 后面几列的表头是空的。给个占位名，
    否则那几列在切片里彻底匿名，检索时无从指认。"""
    wb = _workbook(("表", [["订单号", None, None], ["A1", "张三", 100]]))
    chunk = chunk_blocks("xlsx", wb)[0]
    assert chunk.split("\n")[1] == "订单号 | 列2 | 列3"


def test_xlsx_rows_are_padded_to_the_widest_row():
    wb = _workbook(("表", [["a", "b", "c"], ["1"], ["1", "2", "3"]]))
    chunk = chunk_blocks("xlsx", wb)[0]
    lines = chunk.split("\n")
    assert lines[1] == "a | b | c"
    assert lines[2] == "1"          # 短行不补竖线，读起来更干净
    assert lines[3] == "1 | 2 | 3"


def test_xlsx_multi_sheet_keeps_sheets_separate_and_labelled():
    wb = _workbook(
        ("第一季", [["月份", "额"], ["1月", 100]]),
        ("第二季", [["月份", "额"], ["4月", 200]]),
    )
    chunks = chunk_blocks("xlsx", wb)
    assert len(chunks) == 2
    assert chunks[0].startswith("[Sheet: 第一季 |")
    assert chunks[1].startswith("[Sheet: 第二季 |")
    assert "4月" in chunks[1] and "4月" not in chunks[0]


def test_xlsx_formula_cells_keep_both_formula_and_value():
    wb = _workbook(("汇总", [["项", "额"], ["合计", {"f": "=SUM(B2:B10)", "v": 1280}]]))
    chunk = chunk_blocks("xlsx", wb)[0]
    assert "=SUM(B2:B10) → 1280" in chunk


def test_xlsx_trailing_blank_rows_are_trimmed():
    """从 Excel 读出来的表常常拖着一串空行；它们会白白撑大「共 N 行」并稀释检索。"""
    wb = _workbook(("表", [["id"], ["r1"], [None], [] , None]))
    chunks = chunk_blocks("xlsx", wb)
    assert chunks == ["[Sheet: 表 | 行 1-1 | 共 1 行]\nid\nr1"]


def test_default_rows_per_chunk_is_a_sane_shared_constant():
    rows = [["id"]] + [[f"r{i}"] for i in range(1, DEFAULT_ROWS_PER_CHUNK * 2 + 1)]
    chunks = chunk_blocks("xlsx", _workbook(("表", rows)))
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk.split("\n")) - 2 <= DEFAULT_ROWS_PER_CHUNK
