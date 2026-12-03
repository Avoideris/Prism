from app.config import Settings


def test_settings_repr_omits_credentials():
    secrets = [
        "mysql+aiomysql://audit_user:dummy-db-password@localhost/audit",
        "dummy-signing-secret-0123456789abcdef",
        "dummy-openai-api-key",
        "dummy-rerank-api-key",
        "dummy-agent-token",
    ]
    settings = Settings(
        DATABASE_URL=secrets[0],
        SECRET_KEY=secrets[1],
        OPENAI_API_KEY=secrets[2],
        RERANK_API_KEY=secrets[3],
        PERF_AGENT_REGISTER_TOKEN=secrets[4],
        _env_file=None,
    )
    rendered = repr(settings)
    assert all(secret not in rendered for secret in secrets)
    assert settings.DATABASE_URL == secrets[0]
    assert settings.SECRET_KEY == secrets[1]
