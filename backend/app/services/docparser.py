"""知识库文档解析：从上传文件提取纯文本。

按文件类型探测式解析（不做 `raw.decode("utf-8")` 对二进制的假解析）：
PDF → pypdf、DOCX → python-docx、txt/md/csv/JSON → UTF-8 直读。
未装解析库时诚实降级为 UTF-8 提取、不诈称已解析。
降级只有一个报告口径：`extract_text` 返回的 `info["notes"]`（used_parser 同为 None），
由上传端点原样回前端。要知道某份文档怎么提出来的，看那次上传的 notes。
"""
from __future__ import annotations

import io
import re
from html.parser import HTMLParser
from typing import Any

_PDF_OK: bool | None = None
_DOCX_OK: bool | None = None
_XLSX_OK: bool | None = None


def _check_pdf() -> bool:
    global _PDF_OK
    if _PDF_OK is None:
        try:
            import pypdf  # noqa: F401
            _PDF_OK = True
        except Exception:  # noqa: BLE01
            _PDF_OK = False
    return _PDF_OK


def _check_docx() -> bool:
    global _DOCX_OK
    if _DOCX_OK is None:
        try:
            import docx  # noqa: F401
            _DOCX_OK = True
        except Exception:  # noqa: BLE01
            _DOCX_OK = False
    return _DOCX_OK


def _check_xlsx() -> bool:
    global _XLSX_OK
    if _XLSX_OK is None:
        try:
            import openpyxl  # noqa: F401
            _XLSX_OK = True
        except Exception:  # noqa: BLE01
            _XLSX_OK = False
    return _XLSX_OK



def _is_pdf(name: str, ctype: str | None) -> bool:
    return name.lower().endswith(".pdf") or (ctype or "").lower() == "application/pdf"


def _is_docx(name: str, ctype: str | None) -> bool:
    n = name.lower()
    return n.endswith(".docx") or (ctype or "").lower() in (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def _is_xlsx(name: str, ctype: str | None) -> bool:
    n = name.lower()
    return n.endswith(".xlsx") or (ctype or "").lower() in (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )



class _ReadableHTML(HTMLParser):
    _SKIP = {"head", "script", "style", "nav", "svg", "noscript", "template", "iframe"}
    _BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
              "section", "article", "main", "tr", "table", "blockquote", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping: str | None = None

    def handle_starttag(self, tag, attrs):
        if self.skipping:
            return
        if tag in self._SKIP:
            self.skipping = tag
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.skipping:
            if tag == self.skipping:
                self.skipping = None
            return
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def clean_html_text(source: str) -> str:
    parser = _ReadableHTML()
    parser.feed(source)
    parser.close()
    return "\n".join(line for part in "".join(parser.parts).splitlines()
                     if (line := re.sub(r"\s+", " ", part).strip()))


def extract_text(raw: bytes, filename: str, content_type: str | None = None) -> tuple[str, dict[str, Any]]:
    """从文件二进制提取纯文本。

    :return: (文本, info) —— info 含 used_parser/notes，供入库标注。
    """
    name = filename or ""
    info: dict[str, Any] = {"used_parser": None}

    if name.lower().endswith((".html", ".htm")) or (content_type or "").lower().startswith("text/html"):
        info["used_parser"] = "html"
        return clean_html_text(_decode_text(raw)), info

    if _is_pdf(name, content_type):
        if not _check_pdf():
            info["notes"] = "未安装 pypdf，PDF 文本提取降级为 UTF-8 直读（可能乱码）"
            info["used_parser"] = None
            return _decode_text(raw), info
        info["used_parser"] = "pypdf"
        try:
            import pypdf

            reader = pypdf.PdfReader(io.BytesIO(raw))
            parts = []
            for page in reader.pages:
                try:
                    parts.append(page.extract_text() or "")
                except Exception:  # noqa: BLE01
                    continue
            return "\n".join(parts), info
        except Exception as e:  # noqa: BLE01
            info["notes"] = f"pypdf 解析失败: {e}，回退 UTF-8"
            info["used_parser"] = None
            return _decode_text(raw), info

    if _is_docx(name, content_type):
        if not _check_docx():
            info["notes"] = "未安装 python-docx，DOCX 文本提取降级为 UTF-8 直读（可能乱码）"
            info["used_parser"] = None
            return _decode_text(raw), info
        info["used_parser"] = "python-docx"
        try:
            import docx

            doc = docx.Document(io.BytesIO(raw))
            parts = [p.text for p in doc.paragraphs if p and p.text]
            # 表格文本
            for tbl in doc.tables:
                for row in tbl.rows:
                    for cell in row.cells:
                        if cell.text:
                            parts.append(cell.text)
            return "\n".join(parts), info
        except Exception as e:  # noqa: BLE01
            info["notes"] = f"python-docx 解析失败: {e}，回退 UTF-8"
            info["used_parser"] = None
            return _decode_text(raw), info

    if _is_xlsx(name, content_type):
        if not _check_xlsx():
            info["notes"] = "未安装 openpyxl，XLSX 文本提取降级为 UTF-8 直读（几乎必乱码）"
            info["used_parser"] = None
            return _decode_text(raw), info
        info["used_parser"] = "openpyxl"
        try:
            import openpyxl

            # data_only：读公式的缓存计算值而非公式串，检索「金额最高」才命中数字
            wb = openpyxl.load_workbook(
                io.BytesIO(raw), read_only=True, data_only=True
            )
            parts: list[str] = []
            for ws in wb.worksheets:
                parts.append(f"## {ws.title}")
                for row in ws.iter_rows(values_only=True):
                    cells = [
                        "" if v is None else _xlsx_cell_text(v) for v in row
                    ]
                    if any(c for c in cells):
                        parts.append(" | ".join(cells))
            wb.close()
            return "\n".join(parts), info
        except Exception as e:  # noqa: BLE01
            info["notes"] = f"openpyxl 解析失败: {e}，回退 UTF-8"
            info["used_parser"] = None
            return _decode_text(raw), info

    # txt / md / csv / json 等纯文本：UTF-8 优先，降级 latin-1 兜底
    info["used_parser"] = "utf-8"
    return _decode_text(raw), info


def _xlsx_cell_text(v: Any) -> str:
    """单元格值 → 文本。整数型浮点去掉多余的 .0（金额列 1280.0 很刺眼）。"""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _decode_text(raw: bytes) -> str:
    """尽力把二进制解码为可读文本。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="ignore")
