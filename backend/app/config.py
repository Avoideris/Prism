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

    # 知识库向量后端。当前只注册了 `json`（切片向量以 JSON 存 kb_chunks.embedding，
    # 进程内 numpy 矩阵化打分，零迁移）。这个键存在的意义是**换后端时不用改调用方**：
    # 新增 pgvector / SQLite-vec / 外部向量库 = 实现 `vector_index.VectorBackend`
    # 并注册进 `BACKENDS`，再把这里改成对应的名字。
    # 认不出的值**响亮报错**（`vector_index.backend()`），不静默回退——静默回退会让
    # "我明明配了 pgvector"变成"实际还在全量扫描"，且没有任何一处报错。
    VECTOR_BACKEND: str = "json"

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

    # ── Skills 执行沙箱（§1.2）──────────────────────────────────────────────
    # 技能是用户从 git 导入的第三方代码，由 services/skill_runtime.py 以**后端同权限**
    # 跑在子进程里。这组配置给它套上资源上限与文件系统边界（实现见 core/skill_sandbox.py）：
    # CPU/内存/进程数/单文件上限 + 一次性 scratch 目录（TEMP 与 HOME 都指过去，
    # 第三方代码因此读不到 ~/.ssh、~/.aws、~/.netrc）。
    #
    # 默认开启。OS 不给能力时自动降级、**不阻断执行**——沙箱是加固而非前置条件。
    # 上限给得宽松是刻意的：技能要装依赖、要跑 pandas，卡太紧会把正常技能误杀，
    # 而这类误杀的现场（"技能莫名其妙失败了"）极难归因。
    #
    # 注意 SKILL_SANDBOX_ALLOW_NETWORK：进程级没有可移植的网络隔离，置 False 只是把
    # 代理指向黑洞端口，挡得住守规矩的 HTTP 客户端、挡不住裸 socket。真正的网络白名单
    # 与低权限用户需要容器部署（--network none / 非 root），见任务清单 §1.2。
    SKILL_SANDBOX_ENABLED: bool = True
    SKILL_SANDBOX_CPU_SECONDS: int = 3600
    SKILL_SANDBOX_MEMORY_MB: int = 4096
    SKILL_SANDBOX_MAX_PROCESSES: int = 64
    SKILL_SANDBOX_MAX_FILE_MB: int = 512
    SKILL_SANDBOX_ALLOW_NETWORK: bool = True

    # ── 异步执行的持久化队列（§1.3）──────────────────────────────────────────
    # `POST /execution/run-async` 此前用 `asyncio.create_task` 把执行丢到后台，那是
    # **单进程内存态**：进程一重启任务就没了，记录永远停在 running。现在「待跑的任务」
    # 落进 execution_records（status=queued），由进程内消费循环认领，重启能恢复。
    # 实现与取舍见 services/exec_queue.py 的模块 docstring。
    #
    # 为什么不是 Celery/RQ：本平台默认零依赖（SQLite、REDIS_URL 默认空），后端是单进程
    # uvicorn（main.py 末尾的 uvicorn.run 没有 workers=N）。引入外部 broker 会把
    # "装完依赖就能 python -m app.main" 这条底线破掉。
    #
    # 置 False 会退回改动前的行为（端点自己 create_task 就地起后台任务）：仅用于
    # 排障与"消费循环不该在测试里跑"的场景。**关掉它不会丢任务**——入队照旧落库，
    # 只是由端点自己就地跑（见 api/v1/execution.run_tests_async 的退路分支）。
    EXEC_QUEUE_ENABLED: bool = True
    # 消费循环的并发度。**默认 1 = 串行**：一次 pytest 执行本身就吃满 CPU（还可能开有头
    # 浏览器），并发起多场只会互相抢资源、把各自的耗时都拉长。认领用条件 UPDATE 做乐观
    # 锁，调高也不会重复跑同一条。
    EXEC_QUEUE_WORKERS: int = 1
    # 空转轮询间隔（秒）。2 秒是「点了执行几乎立刻开跑」与「没任务时别空转刷库」的折中。
    EXEC_QUEUE_POLL_SECONDS: float = 2.0
    # 基础设施失败（**不是**断言失败）的重试上限。默认 2 = 首次 + 重试 1 次。
    # 为什么重试的是基础设施失败而不是用例失败：用例断言挂了重跑一遍只会得到同样的红，
    # 还多烧一遍资源、多发一轮通知；而"进程重启 / 连库瞬断"这类失败重跑一次常常就好了。
    EXEC_QUEUE_MAX_ATTEMPTS: int = 2
    # 退避基数（秒）：第 n 次失败后等 BASE * 2^(n-1) 秒再试。避免基础设施刚坏就原地疯狂
    # 重试，把日志刷满、把数据库压住。
    EXEC_QUEUE_BACKOFF_SECONDS: int = 10

    # ── 可观测性：结构化日志与请求链路（§1.12a · PRD OBS-01）────────────────
    # 改动前整个后端**没配置过 logging**（root 无 handler，全仓一处 logger.error），
    # uvicorn 的 access log 是纯文本且不带请求 id。这组配置把 root 接到结构化
    # formatter 上，并让每条记录自动带上 request_id / user_id / trace_id。
    # 实现与两个坑（纯 ASGI 中间件、contextvar 传不回 BaseHTTPMiddleware）见
    # core/logging.py 的模块 docstring。
    #
    # LOG_FORMAT 只有两个合法值，都是**机器可解析**的：
    #   logfmt（默认）—— `k=v`，人眼可读、grep/awk 得动，适合本机与 compose 直接看；
    #   json          —— 一行一个对象，投喂 ELK / Loki / 云日志用。
    # 不提供"纯文本"选项：那正是这条要修的东西。
    LOG_FORMAT: str = "logfmt"
    LOG_LEVEL: str = "INFO"
    # 访问日志要跳过的路径（逗号分隔）。默认只跳 /health：compose 的 healthcheck 与
    # 本机探活每几秒一次，全记会把真正的请求淹掉。**跳过的只是那一行访问日志**，
    # X-Request-Id 响应头照给、上下文照设 —— 不是"这段请求没有链路"。
    LOG_ACCESS_SKIP_PATHS: str = "/health"

    # ── 可观测性：操作审计（§1.12b · PRD OBS-01）────────────────────────────
    # 改动前全仓**没有审计表**、没有写入钩子、没有查询接口：谁改了权限、谁轮换了
    # CI token、谁登录失败了，库里都查不到。这组配置管的是审计的**开关**与**保留期**。
    # 实现（中间件兜底 + 端点标注、独立会话、脱敏、响亮失败）见 core/audit.py。
    #
    # 关掉它只停"写入"，表与查询接口照旧 —— 排障时能静默掉审计噪声，
    # 且不会让历史审计消失（那是不可逆的）。
    AUDIT_ENABLED: bool = True
    # 审计保留天数。**默认 180 天**；设 0 = 永久保留（不自动删）。
    # 为什么要有这个开关：审计表是唯一一张**只增不减**的表，不设保留期，
    # 它最终会把库撑爆——而"因为审计把服务拖垮"比"没有审计"更糟。
    # 删审计数据本身是敏感动作，所以这里的取舍必须显式写出来，不能靠默认值悄悄发生。
    # 清理在启动时按批执行（见 core/audit.purge_expired_audits）。
    AUDIT_RETENTION_DAYS: int = 180

    # 导出：单次导出行数上限（CSV/JSON 共用）。超过直接 400 让用户缩小范围，
    # 绝不静默截断（理由见 app/core/csv_export.py 模块 docstring ②）。
    EXPORT_MAX_ROWS: int = 20_000

    # ── 脚本录制器（服务器端浏览器）──────────────────────────────────────
    # 录制 = 服务端起一个 headless chromium（独立进程，见 services/browser_recorder.py），
    # 画面经 CDP 出帧、前端轮询回显，输入反向转发 —— 用户本机不需要装任何东西，
    # 录出来的脚本也是在服务器上跑的（收敛掉「自带录制器导入」与「本机 helper 上传」两条路）。
    #
    # headless 默认 true；设 false 是排障手段（服务器上必须真有显示器，容器里通常没有）。
    RECORDER_HEADLESS: bool = True
    # 视口 `宽x高`。出帧的上限也取它（bridge 用 maxWidth/maxHeight 直接交给 chromium 缩放），
    # 换分辨率只改这一处；1280x720 是「一屏能看全一个后台页面」与出帧体积的折中。
    RECORDER_VIEWPORT: str = "1280x720"
    # 同时进行的录制场次上限。每场都要一整个 chromium（约 200~400MB），
    # 这是防呆不是配额：到顶时接口回 4xx，让用户先停一场。
    RECORDER_MAX_SESSIONS: int = 3
    # 已结束会话在内存里保留多久（秒），便于前端在停止后仍能拉到最后一帧与最终步骤。
    # 最小 60 秒（sweep 里兜底），别调到 0 —— 那会让「停止」的响应先于前端最后一轮轮询。
    RECORDER_SESSION_TTL: int = 300

    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=True, extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
