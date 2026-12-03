"""应用配置管理。

通过 pydantic-settings 从 .env 读取配置。使用 lru_cache 保证单例。
"""
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 拒绝弱密钥：SECRET_KEY 同时用于 JWT 签名与 Fernet 派生，泄露即可伪造令牌、解密库内密码。
_WEAK_SECRETS = {
    "change-me",
    "changeme",
    "secret",
    "your-secret-key",
    "your-secret-key-here",
    "atp-secret",
    "test",
    # .env.example 里的占位符，长度够但公开可查
    "dev-secret-key-change-in-production",
    "your-secret-key-here-change-in-production",
}
_MIN_SECRET_LEN = 32


class Settings(BaseSettings):
    # 应用
    APP_NAME: str = "AutoTest Platform"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    # 服务监听
    HOST: str = "0.0.0.0"
    PORT: int = 3088

    # 默认 SQLite（零依赖，lifespan 自动建表）；生产在 .env 显式指回 MySQL。
    # 密码字段用 SECRET_KEY 派生的 Fernet 加密，同一 SECRET_KEY 下密文可跨库搬运。
    DATABASE_URL: str = Field(default="sqlite+aiosqlite:///./atp_dev.db", repr=False)
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10

    # Redis 可选（SSE 背板/限流计数）。默认空 = 不用，消费者各自有进程内兜底。
    REDIS_URL: str = ""

    # 认证。SECRET_KEY 无默认值：缺失或过弱则启动即失败。
    SECRET_KEY: str = Field(repr=False)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24
    ALGORITHM: str = "HS256"

    # 是否信任 X-Forwarded-For / X-Real-IP 判定客户端 IP（登录限流用）。默认 false：
    # 这两个头可被伪造，信任等于放开限流；仅当前面有会重写该头的反代时才开。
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

    # CORS
    CORS_ORIGINS: list[str] = ["http://localhost:3066", "http://127.0.0.1:3066"]

    # 文件上传
    UPLOAD_DIR: str = "./uploads"
    MAX_UPLOAD_SIZE_MB: int = 100
    # 对外暴露上传文件的前缀（main.py 挂载）
    UPLOAD_PUBLIC_PREFIX: str = "/uploads"

    # AI
    DEFAULT_LLM_PROVIDER: str = "openai"
    OPENAI_API_KEY: str = Field(default="", repr=False)
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"

    # 知识库向量后端。当前只注册 `json`（向量存 kb_chunks.embedding，进程内 numpy 打分）。
    # 换后端 = 实现 vector_index.VectorBackend 并注册。认不出的值响亮报错，不静默回退。
    VECTOR_BACKEND: str = "json"

    # 知识库混合检索重排。URL/MODEL 任一为空 = 未配置，退回 RRF 融合序。
    # 协议兼容 Jina/Cohere/SiliconFlow 的 POST {base}/rerank。
    RERANK_API_URL: str = ""
    RERANK_API_KEY: str = Field(default="", repr=False)
    RERANK_MODEL: str = ""
    # RAG 上下文的语义地板与字符上限：余弦低于地板不进上下文；超上限按序截断并标注。
    RAG_SEMANTIC_FLOOR: float = 0.15
    RAG_CONTEXT_MAX_CHARS: int = 6000
    # 父子分块窗口：检索/排序按子块（切片），RAG 上下文按连续 span 个切片拼成的父块
    RAG_PARENT_SPAN: int = 3

    # 出网直连白名单：列出的主机不读系统代理（httpx trust_env=False）。逗号分隔，
    # 归一化见 core/httpclient.py。用于系统代理把可用网关分流到坏节点、
    # 却只报一句 TLS/连接层错误、没有线索指向代理的场景。
    PROXY_BYPASS_HOSTS: str = ""

    # 性能压测护栏（可选）。默认 0 = 不限制；给非零值时 clamp 才生效。
    # 前端经 GET /perf/limits 读同一组数，0 显示"无限制"。
    PERF_MAX_USERS: int = 0
    PERF_MAX_DURATION_SEC: int = 0
    PERF_MAX_CONCURRENT_RUNS: int = 1

    # 压测引擎：local = 单机 locust 子进程（默认）；distributed = 容器化 master/worker，
    # worker 未就绪/掉线时降级单机并在 engine_note 注明。
    PERF_ENGINE: str = "local"
    # master 监听地址/端口。默认 127.0.0.1（单机适用）；跨机 worker 才改 0.0.0.0。
    # 注意 0.0.0.0 在带 VPN/虚拟网卡的主机上会因 pyzmq IPV6 选项报 No such device。
    PERF_MASTER_BIND_HOST: str = "127.0.0.1"
    PERF_MASTER_BIND_PORT: int = 5557
    # 等 worker 就绪（连上 master 且 ack 了配置）的秒数；超时降级单机引擎
    PERF_WORKER_WAIT_SEC: int = 30

    # 施压机（PPA）机群：守护进程跑在每台施压机上（`python -X utf8 -m app.services.perf_agent`），
    # **出站**长轮询后端领任务。REGISTER_TOKEN 是共享登记密钥：守护进程没有用户凭据，
    # 只能靠它登记；留空 = 关闭登记端点（fail closed，而不是放开给任何人注册）。
    PERF_AGENT_REGISTER_TOKEN: str = Field(default="", repr=False)

    # Skills 执行沙箱：给第三方技能子进程套资源上限与文件系统边界（见 core/skill_sandbox.py）：
    # CPU/内存/进程数/单文件上限 + 一次性 scratch 目录（TEMP/HOME 指过去，读不到 ~/.ssh 等）。
    # 默认开启，OS 不给能力时降级不阻断。上限刻意宽松，避免误杀装依赖/跑 pandas 的正常技能。
    # ALLOW_NETWORK 置 False 只把代理指向黑洞端口，挡不住裸 socket；真正隔离需容器部署。
    SKILL_SANDBOX_ENABLED: bool = True
    SKILL_SANDBOX_CPU_SECONDS: int = 3600
    SKILL_SANDBOX_MEMORY_MB: int = 4096
    SKILL_SANDBOX_MAX_PROCESSES: int = 64
    SKILL_SANDBOX_MAX_FILE_MB: int = 512
    SKILL_SANDBOX_ALLOW_NETWORK: bool = True

    # 异步执行的持久化队列：待跑任务落 execution_records（status=queued），进程内消费循环
    # 认领，重启能恢复。实现见 services/exec_queue.py。不用 Celery/RQ 是为保持零依赖。
    # 置 False 退回端点就地 create_task 的行为（仅排障用），不会丢任务。
    EXEC_QUEUE_ENABLED: bool = True
    # 消费并发度。默认 1 = 串行：单场 pytest 已吃满 CPU，并发只会互相抢资源。
    # 认领用条件 UPDATE 乐观锁，调高不会重复跑同一条。
    EXEC_QUEUE_WORKERS: int = 1
    # 空转轮询间隔（秒）。2 秒是「立刻开跑」与「别空转刷库」的折中。
    EXEC_QUEUE_POLL_SECONDS: float = 2.0
    # 基础设施失败（非断言失败）的重试上限。默认 2 = 首次 + 重试 1 次。
    # 只重试基础设施失败：断言失败重跑只会得到同样的红，还多烧资源、多发通知。
    EXEC_QUEUE_MAX_ATTEMPTS: int = 2
    # 退避基数（秒）：第 n 次失败后等 BASE * 2^(n-1) 秒再试。
    EXEC_QUEUE_BACKOFF_SECONDS: int = 10

    # 结构化日志与请求链路：root 接结构化 formatter，每条记录带 request_id/user_id/trace_id。
    # 实现见 core/logging.py。LOG_FORMAT 两个值：logfmt（默认，k=v 可读）/ json（喂 ELK/Loki）。
    LOG_FORMAT: str = "logfmt"
    LOG_LEVEL: str = "INFO"
    # 访问日志跳过路径（逗号分隔）。默认跳 /health（探活太频繁会淹没真请求）。
    # 只跳那行访问日志，X-Request-Id 与上下文照设。
    LOG_ACCESS_SKIP_PATHS: str = "/health"

    # 操作审计的开关与保留期。实现见 core/audit.py。
    # 关掉只停写入，表与查询接口照旧，历史审计不消失。
    AUDIT_ENABLED: bool = True
    # 审计保留天数。默认 180；0 = 永久保留。审计表只增不减，不设保留期会撑爆库。
    # 清理在启动时按批执行（见 core/audit.purge_expired_audits）。
    AUDIT_RETENTION_DAYS: int = 180

    # 单次导出行数上限（CSV/JSON 共用）。超过直接 400，不静默截断。
    EXPORT_MAX_ROWS: int = 20_000

    # 脚本录制器：服务端起 headless chromium（见 services/browser_recorder.py），
    # 画面经 CDP 出帧、前端轮询回显。headless 默认 true，设 false 需服务器有显示器（排障用）。
    RECORDER_HEADLESS: bool = True
    # 视口 `宽x高`，出帧上限也取它。1280x720 是可视性与出帧体积的折中。
    RECORDER_VIEWPORT: str = "1280x720"
    # 同时录制场次上限（每场一个 chromium 约 200~400MB）。到顶回 4xx。
    RECORDER_MAX_SESSIONS: int = 3
    # 已结束会话在内存保留秒数，便于前端停止后仍能拉最后一帧。最小 60 秒，别调 0。
    RECORDER_SESSION_TTL: int = 300

    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=True, extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
