from app.api.v1.knowledge import _storage_filename


def test_storage_filename_keeps_extension_without_exceeding_filesystem_limit(tmp_path):
    display_name = '\u200b' * 120 + '-report.html'
    stored = _storage_filename(display_name)

    assert stored.endswith('.html')
    assert len(stored.encode('utf-8')) <= 255
    assert stored != display_name
    (tmp_path / stored).write_bytes(b'content')
    assert (tmp_path / stored).read_bytes() == b'content'


def test_storage_filename_is_unique_and_handles_non_ascii_extension():
    assert _storage_filename('report.pdf') != _storage_filename('report.pdf')
    assert _storage_filename('report.' + '\u6587' * 100).isascii()
