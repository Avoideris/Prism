"""知识库文档解析：从上传文件提取纯文本。

对应审计偏离「PDF/Word 假解析」：原 `raw.decode("utf-8")` 对二进制 PDF/Word
只会得到乱码。此处按文件类型探测式解析：
- PDF  → pypdf（未装则提示）
- DOCX → python-docx（未装则提示）
- txt/md/csv/JSON 等 → UTF-8 直读

未安装解析库时诚实降级为 UTF-8 文本提取（尽力保留可读内容），不诈称已解析。
**降级这件事只有一个报告口径**：`extract_text` 返回的 `info["notes"]`（`used_parser` 同时为
None），由上传端点原样回给前端、文档面板常驻显示。曾经还有个 `parser_status()`
（"供前端/日志了解可用解析器"）——它从没有调用方，且真给它接上就成了第二个口径：
pypdf 装着但这个 PDF 是加密的时候，全局"可用"与这份文件"降级了"会互相打脸。
要知道某份文档到底是怎么提出来的，看那次上传的 notes。
"""
from __future__ import annotations

import io
from typing import Any

_PDF_OK: bool | None = None
_DOCX_OK: bool | None = None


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


def _is_pdf(name: str, ctype: str | None) -> bool:
    return name.lower().endswith(".pdf") or (ctype or "").lower() == "application/pdf"


def _is_docx(name: str, ctype: str | None) -> bool:
    n = name.lower()
    return n.endswith(".docx") or (ctype or "").lower() in (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def extract_text(raw: bytes, filename: str, content_type: str | None = None) -> tuple[str, dict[str, Any]]:
    """从文件二进制提取纯文本。

    :return: (文本, info) —— info 含 used_parser/notes，供入库标注。
    """
    name = filename or ""
    info: dict[str, Any] = {"used_parser": None}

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

    # txt / md / csv / json 等纯文本：UTF-8 优先，降级 latin-1 兜底
    info["used_parser"] = "utf-8"
    return _decode_text(raw), info


def _decode_text(raw: bytes) -> str:
    """尽力把二进制解码为可读文本。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="ignore")
