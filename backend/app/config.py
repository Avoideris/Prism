"""应用配置管理。

通过 pydantic-settings 从 .env 读取配置。使用 lru_cache 保证单例。
"""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 明确拒绝的弱密钥：占位符被带到生产等于没有密钥。
# SECRET_KEY 同时用于 JWT 签名与 core/crypto 的 Fernet 派生，
# 一旦泄露即可伪造任意用户令牌并解密库内 DB 密码，故必须强制。
_WEAK_SECRETS = {
    "change-me",
    "changeme",
    "secret",
    "your-secret-key",
    "your-secret-key-here",
    "atp-secret",
    "test",
    # 曾出现在仓库 .env / .env.example 中的占位符，长度够但公开可查
    "dev-secret-key-change-in-production",
    "your-secret-key-here-change-in-production",
}
_MIN_SECRET_LEN = 32


class Settings(BaseSettings):
    # 应用
    APP_NAME: str = "AutoTest Platform"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    # 服务监听（需求锁定后端 3088）
    HOST: str = "0.0.0.0"
    PORT: int = 3088

    # 数据库
    DATABASE_URL: str = "mysql+aiomysql://atp:atp_pass@localhost:3306/atp?charset=utf8mb4"
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # 认证 —— SECRET_KEY 无默认值：缺失或过弱则启动即失败（fail-fast），
    # 而不是静默用公开常量签发令牌。
    SECRET_KEY: str
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    ALGORITHM: str = "HS256"

    @field_validator("SECRET_KEY")
    @classmethod
    def _validate_secret(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError(
                "SECRET_KEY 未配置。请在 backend/.env 设置一个强随机值，例如：\n"
                "  python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        if s.lower() in _WEAK_SECRETS:
            raise ValueError(
                f"SECRET_KEY 使用了占位/弱默认值，拒绝启动。请改为强随机值（≥{_MIN_SECRET_LEN} 字符）。"
            )
        if len(s) < _MIN_SECRET_LEN:
            raise ValueError(
                f"SECRET_KEY 长度不足（当前 {len(s)}，要求 ≥{_MIN_SECRET_LEN}）。"
            )
        return s

    # CORS（按需求前端跑 3066）
    CORS_ORIGINS: list[str] = ["http://localhost:3066", "http://127.0.0.1:3066"]

    # 文件上传
    UPLOAD_DIR: str = "./uploads"
    MAX_UPLOAD_SIZE_MB: int = 100
    # 对外暴露上传文件的前缀（main.py 把 UPLOAD_DIR 挂到此前缀）
    UPLOAD_PUBLIC_PREFIX: str = "/uploads"

    # AI
    DEFAULT_LLM_PROVIDER: str = "openai"
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"

    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=True, extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
