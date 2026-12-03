"""外部提供的文件名 → 安全落盘路径。所有上传/产物落盘入口共用这一份。

目录穿越是"一处漏判即全漏"的漏洞：任一处直接 join(目录, 客户端文件名)，../../ 或盘符路径就能写到仓库外。
故只提供两个函数：safe_filename 先压成纯文件名，safe_join 再兜一次底。
"""
from __future__ import annotations

import os
import re

from app.core.exceptions import BadRequestError

# 控制字符 + Windows 路径保留字符：留在文件名里要么写不进去，要么被系统重新解释
_ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')

# Windows 设备名：open("CON","wb") 写的是控制台设备而不是文件（本项目跑在 Windows 上）
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_FILENAME_LEN = 120


def safe_filename(value: str | None, fallback: str = "file") -> str:
    """把外部文件名压成"纯文件名"：无目录、无盘符、无非法字符。

    - ../../etc/passwd → passwd、Windows 盘符路径 → 纯文件名（正反斜杠都当分隔符）；
    - "" / . / .. → fallback；控制字符与 <>:"|?* 换成 _；结尾的点和空格去掉；
    - Windows 设备名加 _ 前缀；超长按扩展名保留尾部截断。
    """
    raw = (value or "").replace("\\", "/")
    name = _ILLEGAL.sub("_", os.path.basename(raw).strip()).rstrip(". ")
    if name in {"", ".", ".."}:
        return fallback
    stem, ext = os.path.splitext(name)
    if stem.upper() in _RESERVED:
        name = f"_{name}"
        stem = f"_{stem}"
    if len(name) > MAX_FILENAME_LEN:
        ext = ext[:16]
        name = stem[: MAX_FILENAME_LEN - len(ext)] + ext
    return name


def safe_join(base_dir: str, *parts: str) -> str:
    """在 base_dir 下拼出绝对路径；任何越界（.. / 绝对路径 / 盘符）直接拒绝。

    与 _safe_extract_zip 的 zip-slip 判定同口径：算出绝对路径后必须仍在 base 之内。
    """
    base = os.path.abspath(base_dir)
    target = os.path.abspath(os.path.join(base, *parts))
    if target != base and not target.startswith(base + os.sep):
        raise BadRequestError("非法文件路径")
    return target
