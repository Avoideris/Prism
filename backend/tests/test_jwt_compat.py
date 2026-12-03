from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.core import security


TEST_SECRET = "prism-jwt-compat-test-only-key-00000000"


@pytest.fixture(autouse=True)
def configure_jwt(monkeypatch):
    monkeypatch.setattr(security.settings, "SECRET_KEY", TEST_SECRET)
    monkeypatch.setattr(security.settings, "ALGORITHM", "HS256")
    monkeypatch.setattr(security.settings, "ACCESS_TOKEN_EXPIRE_MINUTES", 5)


def test_access_token_preserves_subject_and_password_fingerprint():
    fingerprint = security.password_fingerprint("test-password-hash")
    claims = security.decode_access_token(security.create_access_token(42, {"pwd": fingerprint}))
    assert claims is not None
    assert claims["sub"] == "42"
    assert claims["pwd"] == fingerprint
    assert claims["exp"] > datetime.now(timezone.utc).timestamp()


def test_expired_access_token_is_rejected():
    token = security.create_access_token(42, {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)})
    assert security.decode_access_token(token) is None


def test_invalid_access_tokens_are_rejected():
    claims = {"sub": "42"}
    wrong_signature = jwt.encode(claims, "different-test-signing-key-000000000000000", algorithm="HS256")
    wrong_algorithm = jwt.encode(claims, TEST_SECRET, algorithm="HS384")
    for token in ("invalid", wrong_signature, wrong_algorithm):
        assert security.decode_access_token(token) is None


def test_pyjwt_accepts_python_jose_compatibility_fixture():
    legacy = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiI0MiIsInB3ZCI6ImZpeHR1cmUifQ."
        "1rwoTqQH02RzRIADILXYnRN8W-3O2aazIGiD6RHCSdM"
    )
    claims = security.decode_access_token(legacy)
    assert claims is not None
    assert claims["sub"] == "42"
    assert claims["pwd"] == "fixture"
