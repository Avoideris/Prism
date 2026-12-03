from types import SimpleNamespace

import pytest

from app.api.v1.skills import _shared
from app.core.exceptions import BadRequestError


@pytest.mark.parametrize("source,expected_url", [
    ("owner/tool", "https://github.com/owner/tool.git"),
    ("owner/tool.git", "https://github.com/owner/tool.git"),
    ("https://github.com/owner/tool.git", "https://github.com/owner/tool.git"),
    ("https://GITHUB.COM:443/owner/tool/tree/main/docs", "https://github.com/owner/tool"),
    ("git@github.com:owner/tool.git", "git@github.com:owner/tool.git"),
    ("ssh://git@github.com:22/owner/tool.git", "git@github.com:owner/tool.git"),
])
def test_github_source_normalization(source, expected_url):
    assert _shared._parse_github(source) == ("tool", expected_url)


@pytest.mark.parametrize("source", [
    "https://example.invalid/owner/tool",
    "https://github.com.example.invalid/owner/tool",
    "https://user@github.com/owner/tool",
    "https://github.com:8443/owner/tool",
    "http://github.com/owner/tool",
    "git@example.invalid:owner/tool.git",
    "ssh://git@github.com:2222/owner/tool.git",
    "https://github.com/owner/..",
    "owner/tool/unrecognized",
])
def test_invalid_source_is_rejected_for_import_and_update(source, monkeypatch):
    def unexpected_git(*args, **kwargs):
        pytest.fail("an unapproved source reached Git")

    monkeypatch.setenv("GITHUB_MIRROR", "https://mirror.example.invalid")
    monkeypatch.setattr(_shared.subprocess, "run", unexpected_git)
    with pytest.raises(BadRequestError):
        _shared._parse_github(source)
    sha, error = _shared._remote_sha(source)
    assert sha is None
    assert error and "GitHub" in error


def test_update_keeps_admin_configured_mirror(monkeypatch):
    def git(args, **kwargs):
        assert args == ["git", "ls-remote", "https://mirror.example.invalid/owner/tool", "HEAD"]
        return SimpleNamespace(stdout=b"0123456789\tHEAD\n")

    monkeypatch.setenv("GITHUB_MIRROR", "https://mirror.example.invalid")
    monkeypatch.setattr(_shared.subprocess, "run", git)
    assert _shared._remote_sha("https://github.com/owner/tool") == ("0123456789", None)
