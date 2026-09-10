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

    # 数据库。**默认 SQLite（本地文件 ./atp_dev.db）**：无 Docker、无 MySQL 也能
    # 零依赖跑起来（lifespan 自动建表 + 自举默认菜单/admin，见 main.py）。
    # compose/生产部署在 .env 显式指回 MySQL：
    #   DATABASE_URL=mysql+aiomysql://atp:atp_pass@mysql:3306/atp?charset=utf8mb4
    # 密码字段（LLM Key / 被测库密码）用 SECRET_KEY 派生的 Fernet 加密，换库迁移时
    # 密文跨库搬运不受影响（同一 SECRET_KEY 前提下）。
    DATABASE_URL: str = "sqlite+aiosqlite:///./atp_dev.db"
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10

    # Redis（可选加速：SSE 背板 / 限流计数）。**默认空 = 不用**，消费者各自有
    # 进程内兜底（exec_stream 的帧总线、ratelimit 的内存计数），零依赖形态不装 Redis。
    # compose 部署在 .env 显式给 REDIS_URL=redis://redis:6379/0（先 --profile redis 起）。
    REDIS_URL: str = ""

    # 认证 —— SECRET_KEY 无默认值：缺失或过弱则启动即失败（fail-fast），
    # 而不是静默用公开常量签发令牌。
    SECRET_KEY: str
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    ALGORITHM: str = "HS256"

    # 是否信任 X-Forwarded-For / X-Real-IP 来判定客户端 IP（登录限流用）。
    # 默认 false：这两个头是请求方随手就能伪造的字段，默认信任等于给攻击者一把
    # 绕过限流的钥匙（每次换个假 IP 即可）。只有前面确实有个会**重写**该头的反代
    # 时才开。注意默认 compose 部署下前端容器代理后端请求，peer IP 恒为前端容器，
    # 此时 IP 维度退化成"整个前端一个桶"，真正起作用的是 username 维度。
    TRUST_PROXY_HEADERS: bool = False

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

    # 知识库混合检索（阶段一）。URL/MODEL 任一为空 = 未配置重排，检索退回 RRF 融合序
    # （响应里 rerank_applied=False 如实标注）。协议兼容 Jina / Cohere / SiliconFlow
    # 的 POST {base}/rerank，实现见 services/rerank.py。
    RERANK_API_URL: str = ""
    RERANK_API_KEY: str = ""
    RERANK_MODEL: str = ""
    # RAG 上下文的地板与上限：语义路余弦低于地板的命中不进对话上下文（纯关键词强命中
    # 走全文路，不受它影响）；上下文总字符超上限时按序截断并显式标注。
    RAG_SEMANTIC_FLOOR: float = 0.15
    RAG_CONTEXT_MAX_CHARS: int = 6000
    # 父子分块窗口：检索/排序按子块（切片），RAG 上下文按连续 span 个切片拼成的父块
    RAG_PARENT_SPAN: int = 3

    # 出网代理白名单：列出的主机一律直连，不读系统代理（httpx trust_env=False）。
    # 逗号分隔，条目可写裸主机名、完整地址或带端口，归一化见 core/httpclient.py。
    # 为什么需要这个开关：系统代理（Clash 之类）把某个**公网**网关分流到了不通的
    # 节点时，目标自己是好的、代理也没坏，错误文本却只有一句 TLS/连接层报错
    # （实测 api.fengwind.com 走代理必现 TLSV1_ALERT_PROTOCOL_VERSION 或连接被掐，
    # 同一请求直连 3/3 返回 200），没有任何线索指向"代理"这个真因。
    PROXY_BYPASS_HOSTS: str = ""

    # 性能压测的安全护栏（可选）。**默认 0 = 不限制**——并发/时长上限默认交给
    # 压测者自己负责（阶梯场景的总并发与总时长由阶段表决定，写死上限会挡住真实场景；
    # 施压机自己扛不扛得住是压测者的事）。需要护栏的部署在 .env 给非零值
    # （如 PERF_MAX_USERS=500），clamp 才生效；同排 run 数闸门（CONCURRENT_RUNS）
    # 不是容量上限，与此无关，始终生效。前端经 GET /perf/limits 读同一组数，0 显示"无限制"。
    PERF_MAX_USERS: int = 0
    PERF_MAX_DURATION_SEC: int = 0
    PERF_MAX_CONCURRENT_RUNS: int = 1

    # 性能压测引擎选择：
    #   local       —— 单机 locust 子进程（默认，行为与历史完全一致）
    #   distributed —— 容器化 master/worker：backend 容器内起 master 子进程，
    #                  perf-worker 容器（compose profile "perf"）连 master 领配置施压。
    #                  worker 未就绪/中途掉线时如实降级单机引擎并在 engine_note 注明。
    PERF_ENGINE: str = "local"
    # master 监听地址与端口。默认 127.0.0.1（本地开发/单机 compose 全适用——worker
    # 在同一 compose 网络里经 backend 服务名 NAT 到容器口）；跨机 worker 部署才需要
    # 改 0.0.0.0。为什么不直接 0.0.0.0：pyzmq 的 IPV6 选项开着时（locust zmqrpc 写死），
    # 带 VPN/虚拟网卡的主机上 0.0.0.0 bind 会报 No such device（2026-09-08 真机取证）。
    PERF_MASTER_BIND_HOST: str = "127.0.0.1"
    PERF_MASTER_BIND_PORT: int = 5557
    # 等 worker 就绪（连上 master 且 ack 了配置）的秒数；超时降级单机引擎
    PERF_WORKER_WAIT_SEC: int = 30

    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=True, extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
