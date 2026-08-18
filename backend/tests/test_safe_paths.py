"""文件名消毒 / 路径拼接的安全语义锁定（目录穿越加固）。

背景：Skills 本地导入、产物上传、知识库文档上传三处都曾直接
`os.path.join(某目录, file.filename)`——客户端把文件名写成 `../../x` 或 `C:\\x`
就能写到仓库外；Skills 导入那处更狠，install_path 会先被 _force_rmtree 清空。
"""
from __future__ import annotations

import os

import pytest

from app.core.exceptions import BadRequestError
from app.core.paths import MAX_FILENAME_LEN, safe_filename, safe_join


# ==================== safe_filename ====================
@pytest.mark.parametrize(
    "raw",
    [
        "../../etc/passwd",
        "..\\..\\windows\\passwd",
        "/etc/passwd",
        "dir/sub/passwd",
    ],
)
def test_directory_components_are_stripped(raw: str):
    """任何目录成分都被丢掉，只剩最后那一段文件名。"""
    assert safe_filename(raw) == "passwd"


def test_windows_drive_letter_is_stripped():
    assert safe_filename("C:\\Windows\\System32\\evil.txt") == "evil.txt"


@pytest.mark.parametrize("raw", ["", None, ".", "..", "../", "   ", "..."])
def test_empty_or_dot_names_fall_back(raw):
    """空名/纯点名不能拿去拼路径，一律换成 fallback。"""
    assert safe_filename(raw, fallback="artifact") == "artifact"


def test_illegal_characters_are_replaced():
    """冒号在 Windows 上会被当成 NTFS 备用数据流，管道/问号等同样不能留。"""
    assert safe_filename('re:port|v?1*.txt') == "re_port_v_1_.txt"


def test_control_characters_are_replaced():
    assert safe_filename("a\r\nb.txt") == "a__b.txt"


def test_trailing_dots_and_spaces_are_trimmed():
    """Windows 会静默忽略结尾的点和空格，留着会让"记录的名字"和实际文件不一致。"""
    assert safe_filename("report.txt. ") == "report.txt"


def test_windows_device_names_are_defused():
    """open("CON","wb") 写的是控制台设备而不是文件。"""
    assert safe_filename("CON") == "_CON"
    assert safe_filename("nul.txt") == "_nul.txt"
    assert safe_filename("console.txt") == "console.txt", "只防设备名，别误伤正常文件"


def test_overlong_name_is_truncated_keeping_extension():
    name = safe_filename("x" * 500 + ".html")
    assert len(name) <= MAX_FILENAME_LEN
    assert name.endswith(".html"), "扩展名要留住，否则内容类型推断和下载都会变形"


def test_normal_names_pass_through_untouched():
    for ok in ["skill.zip", "报告-2026.html", "a_b-c.1.tar.gz"]:
        assert safe_filename(ok) == ok


# ==================== safe_join ====================
def test_join_allows_names_inside_base(tmp_path):
    got = safe_join(str(tmp_path), "sub", "a.txt")
    assert got == os.path.join(str(tmp_path), "sub", "a.txt")


@pytest.mark.parametrize(
    "part",
    ["../outside.txt", "sub/../../outside.txt", "..", os.path.abspath(os.sep + "abs.txt")],
)
def test_join_rejects_escapes(tmp_path, part: str):
    """越界一律报错，而不是"悄悄写到别处"。"""
    with pytest.raises(BadRequestError):
        safe_join(str(tmp_path), part)


def test_join_is_the_second_line_of_defense(tmp_path):
    """消毒过的名字必然能通过 safe_join——两道防线不该互相打架。"""
    hostile = ["../../etc/passwd", "C:\\evil.txt", "..", "CON", "a\r\nb"]
    for raw in hostile:
        assert safe_join(str(tmp_path), safe_filename(raw)).startswith(str(tmp_path))
