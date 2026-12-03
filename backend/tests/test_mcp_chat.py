from types import SimpleNamespace

from app.api.v1.ai.chat import _user_has_permission
from app.api.v1.ai.uploads import ChatIn


def test_chat_payload_accepts_mcp_servers():
    payload = ChatIn(content="hello", mcp_server_ids=[3, 5])
    assert payload.mcp_server_ids == [3, 5]


def test_mcp_permission_comes_from_roles():
    user = SimpleNamespace(
        is_superuser=False,
        roles=[SimpleNamespace(permissions="ai:chat,mcp:use")],
    )
    assert _user_has_permission(user, "mcp:use") is True


def test_superuser_can_use_mcp():
    user = SimpleNamespace(is_superuser=True, roles=[])
    assert _user_has_permission(user, "mcp:use") is True
