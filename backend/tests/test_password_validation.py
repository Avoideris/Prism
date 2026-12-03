import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.exceptions import register_exception_handlers
from app.core.security import hash_password, verify_password
from app.schemas.system import PasswordChange, UserCreate, UserLogin, UserUpdate


@pytest.mark.parametrize("model,field,fields", [
    (UserCreate, "password", {"username": "test", "email": "test@example.com"}),
    (UserUpdate, "password", {}),
    (PasswordChange, "new_password", {"old_password": "旧" * 25}),
])
def test_new_password_utf8_boundary(model, field, fields):
    boundary = "密" * 24
    assert getattr(model(**fields, **{field: boundary}), field) == boundary
    with pytest.raises(ValidationError) as exc:
        model(**fields, **{field: boundary + "a"})
    assert exc.value.errors()[0]["type"] == "password_too_long"


def test_legacy_password_input():
    legacy = "旧" * 25
    assert UserLogin(username="test", password=legacy).password == legacy
    assert PasswordChange(old_password=legacy, new_password="new-password").old_password == legacy
    assert UserUpdate(password=None).model_dump(exclude_unset=True) == {"password": None}
    assert UserUpdate().model_dump(exclude_unset=True) == {}


@pytest.mark.parametrize("body_fields,expected_message", [
    ({"old_password": "another-value"}, "新密码最多 72 个 UTF-8 字节"),
    ({}, "原密码不能为空"),
])
def test_validation_response_omits_secret_input(body_fields, expected_message):
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/change-password")
    def change_password(data: PasswordChange):
        return {"ok": True}

    secret = "synthetic-password-" * 6
    response = TestClient(app).post("/change-password", json={**body_fields, "new_password": secret})
    assert response.status_code == 422
    assert expected_message in response.json()["message"]
    assert secret not in response.text
    assert all("input" not in error for error in response.json()["data"])


def test_bcrypt_password_byte_boundary():
    password = "x" * 72
    hashed = hash_password(password)

    assert verify_password(password, hashed)
    assert not verify_password(password + "suffix", hashed)
    assert not verify_password("x" * 73, hashed)
    with pytest.raises(ValueError, match="72 UTF-8 bytes"):
        hash_password("x" * 73)
