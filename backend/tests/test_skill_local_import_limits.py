import io
import struct
import zipfile

import pytest
from starlette.datastructures import UploadFile

from app.api.v1.skills import market
from app.api.v1.skills._shared import _safe_extract_zip
from app.core.exceptions import BadRequestError


def _zip(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return out.getvalue()


def test_safe_extract_zip_accepts_valid_archive(tmp_path):
    raw = _zip([("skill/main.py", b"print('ok')")])
    assert _safe_extract_zip(raw, str(tmp_path)) == 1
    assert (tmp_path / "skill/main.py").read_bytes() == b"print('ok')"


def test_safe_extract_zip_rejects_expanded_size_before_writing(tmp_path, monkeypatch):
    import app.api.v1.skills._shared as shared

    monkeypatch.setattr(shared, "_MAX_SKILL_ZIP_EXPANDED_BYTES", 32)
    with pytest.raises(BadRequestError, match="解压后"):
        _safe_extract_zip(_zip([("large.bin", b"x" * 64)]), str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_safe_extract_zip_rejects_too_many_members(tmp_path, monkeypatch):
    import app.api.v1.skills._shared as shared

    monkeypatch.setattr(shared, "_MAX_SKILL_ZIP_FILES", 1)
    with pytest.raises(BadRequestError, match="文件数"):
        _safe_extract_zip(_zip([("a", b"1"), ("b", b"2")]), str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def _eocd(entries, directory_size=0, directory_offset=0):
    signature = b"PK" + bytes((5, 6))
    return struct.pack(
        "<4s4H2LH",
        signature,
        0,
        0,
        entries,
        entries,
        directory_size,
        directory_offset,
        0,
    )


def test_safe_extract_zip_rejects_directory_metadata_before_zipfile(tmp_path, monkeypatch):
    import app.api.v1.skills._shared as shared

    monkeypatch.setattr(
        shared.zipfile,
        "ZipFile",
        lambda *_args, **_kwargs: pytest.fail("ZipFile must not parse an over-limit directory"),
    )
    with pytest.raises(BadRequestError, match="条目数"):
        _safe_extract_zip(_eocd(shared._MAX_SKILL_ZIP_ENTRIES + 1), str(tmp_path))
    with pytest.raises(BadRequestError, match="中央目录"):
        _safe_extract_zip(
            _eocd(0, shared._MAX_SKILL_ZIP_CENTRAL_DIR_BYTES + 1), str(tmp_path)
        )
    with pytest.raises(BadRequestError, match="ZIP64"):
        _safe_extract_zip(_eocd(0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF), str(tmp_path))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_local_import_removes_partial_directory_on_extraction_error(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setattr(
        market,
        "_safe_extract_zip",
        lambda _raw, dest: (_ for _ in ()).throw(OSError("disk error")),
    )
    upload = UploadFile(filename="broken.zip", file=io.BytesIO(b"not-empty"))

    with pytest.raises(OSError, match="disk error"):
        await market.import_local(file=upload, _=None, db=None)
    assert not (tmp_path / "skills" / "broken").exists()
