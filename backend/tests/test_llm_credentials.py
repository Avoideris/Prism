from app.services.llm_credentials import has_api_key, read_api_key, store_api_key


def test_new_credentials_are_encrypted_and_round_trip():
    stored = store_api_key("sk-live-secret")
    assert stored != "sk-live-secret"
    assert stored.startswith("gAAAA")
    assert read_api_key(stored) == "sk-live-secret"
    assert has_api_key(stored)


def test_legacy_plaintext_credentials_remain_usable():
    assert read_api_key("sk-legacy-secret") == "sk-legacy-secret"
    assert has_api_key("sk-legacy-secret")
    assert not has_api_key("")
    assert read_api_key(None) == ""


def test_whitespace_is_not_a_usable_credential():
    assert store_api_key("   ") == ""
    assert not has_api_key("   ")
