"""测试执行模型：执行记录、报告、性能测试、通知配置、CI 触发、定时任务。"""
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class ExecutionRecord(IDMixin, TimestampMixin, Base):
    """执行记录：可执行单个用例或套件。

    **这张表同时是异步执行的持久化队列**（§1.3）。`POST /execution/run-async` 建的行
    先落 ``status="queued"``，由进程内的消费循环（`services/exec_queue.py`）认领并推进到
    ``running`` → 终态。之所以不另起一张 `execution_jobs` 表：队列项与执行结果本就是同一个
    实体的两个阶段，分开会让「这条记录到底排没排上队」变成一次 join，而 SSE 总线、记录
    列表、通知归属全都已经以 `record_id` 为键。

    为什么必须落库：`asyncio.create_task` 是**单进程内存态**——进程一重启任务就没了，
    记录永远停在 `running`，前端日志面板一直转圈、通知永远不发。落库之后重启能恢复。
    """
    __tablename__ = "execution_records"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # 目标类型: case / suite
    target_type: Mapped[str] = mapped_column(String(16), default="case")
    target_id: Mapped[int] = mapped_column(Integer)
    env_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id"), nullable=True)
    # 状态: pending / queued / running / passed / failed / error
    #   pending —— 建了行但没入队（CI 同步路径 / 老库遗留），不进队列
    #   queued  —— 已入队、等消费循环认领（异步执行的起始态）
    #   running —— 已被认领，正在跑
    #   其余三个是终态。终态一旦落定不再被队列触碰（见 exec_queue.recover_stuck）。
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    # skipped：UI 用例未装 Playwright 时不伪装通过，单独统计不计入 failed。
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    triggered_by: Mapped[str] = mapped_column(String(32), default="manual")  # manual / ci / schedule
    logs: Mapped[str | None] = mapped_column(Text, nullable=True)
    # HTML 报告（§3.14）。存的是**可直接访问的 URL**（形如 /html-reports/record-1/report.html），
    # 不是磁盘路径——前端拿到就能开，不用自己拼前缀。老库由 main._heal_missing_columns 补列。
    report_html: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 报告来源：xhtml = 真 pytest-xhtml 产物；builtin = 平台自绘兜底页（这次没经 pytest）。
    # 必须区分：两者观感相近，不标注用户会把自绘页当 pytest 的产物读。
    report_html_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 计划期提示（JSON 数组）：参数化展开条数、数据集截断、装载了几个接口夹具。
    # **必须落库**：这些提示原先只在 /execution/run 的即时响应里，可人看一次失败执行
    # 最常见的姿态是事后点开那条记录（含铃铛深链），一进来提示就没了——而"装载了几个
    # 夹具"恰恰是把"夹具没装载"和"装载了但没生效"分开的唯一线索。老库由
    # main._heal_missing_columns 补列。
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # ── 异步执行的持久化队列字段（§1.3）────────────────────────────────────
    # 为什么执行参数要落库而不是留在内存里：进程重启后队列里那条待跑的任务只剩一行
    # 记录，没有参数就重建不出计划，只能把它判死。存的是 build_plan 的入参原样
    # （{"case_ids": [...], "suite_id": ..., "env_id": ...}），消费侧 `build_plan(db, **json.loads(...))`
    # 即可——刻意不存 ExecPlan 本身：那里面挂着从请求会话查出来的 ORM 对象，
    # 会话一关就是过期实例，反序列化回来一样是 DetachedInstanceError。
    plan_args: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 并发 worker 数。独立成列而不是塞进 plan_args：它是 RunRequest 的一等参数（1~16），
    # 且页面上的执行记录有理由显示"这次是几并发"。
    workers: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # 触发人 user_id。`execution_records` 原先不记触发人，站内通知的归属只能靠请求
    # 顺参数传（见 exec_engine.finalize 的长注释）；异步执行横跨进程重启，参数传丢了
    # 通知就变成广播，所以必须落库。
    run_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 已尝试次数（认领时 +1，不是跑完才加）。用它做退避与重试上限判定。
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 下次可被认领的时刻（UTC）。None = 立即可领。重试时设为 now + 指数退避，
    # 避免"基础设施刚坏就原地疯狂重试"把日志刷满。
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    # 基础设施失败原因（不是断言失败）。与 notes 分开：notes 是计划期提示（参数化展开
    # 几条、装载几个夹具），是给用户读的执行上下文；这一列是"任务为什么没跑起来"，
    # 是给运维读的。混在一起会让两种信息互相淹没。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class TestReport(IDMixin, TimestampMixin, Base):
    """测试报告（Allure / pytest-xhtml / JSON 摘要）。"""
    __tablename__ = "test_reports"

    record_id: Mapped[int] = mapped_column(ForeignKey("execution_records.id", ondelete="CASCADE"), index=True)
    # **落库**的取值（5 个）：json / allure / xhtml / builtin / native_html。
    #   注意与请求参数那一套**不同**：`POST /reports/generate` 可以传 `html`
    #   （"收编执行期已产出的 HTML"），但落库前会被翻译成 `report_html_kind or "builtin"`，
    #   所以库里出现的是 xhtml / builtin，**永远不会有 html**。
    #   取值域的唯一来源是 `core/exec_vocab.py::REPORT_TYPES`（读侧校验用）。
    report_type: Mapped[str] = mapped_column(String(16), default="allure")
    report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON


class PerfPlan(IDMixin, TimestampMixin, Base):
    """性能测试计划（Locust）。"""
    __tablename__ = "perf_plans"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 被测端指标采集端点（可选）。指向一个返回 {"cpu": 0~100} 的 JSON 接口，
    # 例如自建的指标网关或 node_exporter 经 Prometheus 的 `/api/v1/query`（另做适配）。
    metrics_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # —— SSH 采集通道（可选，与 metrics_url 二选一）——
    # 被测服务器没有暴露指标接口时，直接 SSH 上去跑命令取数（top/uptime 等）。
    # 密码必须加密存储（core/crypto，与 LLM Key/被测库密码同机制）；密钥是
    # SECRET_KEY 派生的 Fernet，支持私钥登录时此列留空。
    ssh_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ssh_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ssh_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ssh_password_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 私钥文件路径（可选，与密码二选一）：路径存**后端服务器本地**的文件路径
    # （asyncssh client_keys 直接读），不是密钥本体——密钥文件由运维放到后端机器上。
    ssh_key_path: Mapped[str | None] = mapped_column(String(512), nullable=True)

    thread_groups: Mapped[list["PerfThreadGroup"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", lazy="selectin"
    )


class PerfThreadGroup(IDMixin, Base):
    """线程组：并发用户数、加压、持续时间、目标 RPS、参数化数据集。"""
    __tablename__ = "perf_thread_groups"

    plan_id: Mapped[int] = mapped_column(ForeignKey("perf_plans.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    users: Mapped[int] = mapped_column(Integer, default=10)
    spawn_rate: Mapped[int] = mapped_column(Integer, default=1)
    duration_sec: Mapped[int] = mapped_column(Integer, default=60)
    # 引用接口，JSON 两种形状（读侧兼容，见 perf._parse_group_apis）：
    #   [1,2]                              —— 全部权重 1（旧形状，新写入仅在无自定义权重时用）
    #   [{"api_id":1,"weight":3}, ...]     —— 加权轮转（2026-09-08 起）
    apis: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 目标 RPS（可选）：设置后压测从"全速压"切到"吞吐量目标"，均摊到每个并发用户
    # （locust constant_throughput(rps/users)）。None = 不限速，按最快速度压。
    rps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 参数化数据集（可选）：一个虚拟用户绑定一行（user_index % 行数），用户即账号。
    # 刻意不建外键：数据集可被单独删除，压测配置不该被级联牵连（与 PerfResult.group_id 同心智）。
    param_dataset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 阶梯加压场景（可选，JMeter Custom Thread Groups 风格）。JSON 数组：
    #   [{"users": 50, "ramp_sec": 10, "hold_sec": 60}, ...]
    # 累计并发语义：阶段 i 先在 ramp_sec 秒内把并发从上一阶段的值爬到 users，
    # 再持住 hold_sec 秒；总时长 = Σ(ramp+hold)。非空时优先生效，users/spawn_rate/
    # duration_sec 退化为遗留字段（简单模式仍用它们）。回落（后段 users 更低）合法，
    # 引擎按段表自然 ramp-down。
    stages: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 前置条件执行时机。``on_start``（默认）= 每个虚拟用户开跑前执行一次，之后整场复用
    # 结果；``per_request`` = 每次请求前都重跑一遍，与自动化那条路一致（接口资产级
    # pre_script 每次被步骤引用都跑一次，见 runner/fixtures.py）。
    #
    # 默认必须是 on_start：既有场景多是“先登录拿 token 再压”，改成每请求重登录会性能雪崩。
    # 一次性凭据（验证码、nonce、一次性 token）才需要 per_request——on_start 下第二个
    # 请求起就在拿已被消费的凭据打，服务端只会回业务错误码，而 HTTP 仍是 200。
    #
    # 代价要说清：per_request 下每请求多付一次前置开销（验证码 OCR 实测约 107ms），
    # 此时 TPS 天花板是**压测机的前置处理能力**，不是被测系统的能力。
    pre_mode: Mapped[str] = mapped_column(String(16), default="on_start", server_default="on_start")
    # —— SLA 门限（三列全空 = 不设门槛，压完即过；任一越线 → 终态判 failed 并进通知）——
    # tps 下限：吞吐量低于它算不达标（容量回退的信号）
    sla_tps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # P95 响应上限（ms）
    sla_p95_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 错误率上限（百分比 0~100）
    sla_error_rate: Mapped[float | None] = mapped_column(Float, nullable=True)

    plan: Mapped["PerfPlan"] = relationship(back_populates="thread_groups")


class PerfResult(IDMixin, TimestampMixin, Base):
    """性能测试结果指标。"""
    __tablename__ = "perf_results"

    plan_id: Mapped[int] = mapped_column(ForeignKey("perf_plans.id", ondelete="CASCADE"), index=True)
    # 发起本次压测的线程组。刻意不建外键：线程组可被单独删除，历史结果不该跟着消失；
    # 展示时组名查不到就显示 id（与 ScheduleTask.last_record_id 同一心智）。
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 运行状态: running / done / failed / stopped。/perf/run 改后台执行后，结果行在
    # **开跑前**就落库（前端靠它挂 SSE 流），跑完由后台任务回写终态；历史行由迁移补 "done"。
    status: Mapped[str] = mapped_column(String(16), default="done", server_default="done", index=True)
    # 指标 JSON: cpu / rt / tps / concurrency / error_rate 时序
    metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 失败原因（failed 行往往没有 metrics 可读，原因必须单独有落点）。
    # 引擎降级说明仍走 metrics.engine_note——那是「跑完了但换了个引擎」，不是失败。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    avg_rt_ms: Mapped[int] = mapped_column(Integer, default=0)
    tps: Mapped[int] = mapped_column(Integer, default=0)
    error_rate: Mapped[float] = mapped_column(Float, default=0.0)  # 百分比（0~100），与 metrics 内 error_rate 一致
    # 刻意**不**建 PerfPlan.results 关系：那需要 lazy="selectin" 才能在 async 下级联删除
    # （否则删计划时懒加载炸 MissingGreenlet），而计划列表 `select(PerfPlan)` 会因此把
    # 每个计划的所有结果 JSON 一起拉出来。删计划时由 perf.delete_plan 显式清这张表，
    # 与 project_purge 的做法一致；ondelete 在 SQLite 上是死的（没开 foreign_keys pragma）。


class NotifyConfig(IDMixin, TimestampMixin, Base):
    """通知配置：邮箱 / 钉钉 / 飞书。"""
    __tablename__ = "notify_configs"

    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    channel: Mapped[str] = mapped_column(String(16), default="email")  # email / dingtalk / feishu
    config: Mapped[str] = mapped_column(Text)  # JSON: webhook/secret/recipients
    enabled: Mapped[int] = mapped_column(Integer, default=1)


class CiTrigger(IDMixin, TimestampMixin, Base):
    """CI 触发配置。"""
    __tablename__ = "ci_triggers"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    token: Mapped[str] = mapped_column(String(64), index=True)
    target_type: Mapped[str] = mapped_column(String(16), default="suite")  # suite / case / perf
    target_id: Mapped[int] = mapped_column(Integer)  # perf 时是 perf_thread_groups.id
    # 压测触发时选用的执行环境（case/suite 走 build_plan 的 env 参数）。可空 = 不指定。
    env_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 状态回调地址：执行完成后平台主动 POST 终态 JSON 过去。可空 = 不回调
    # （老行天然如此，所以迁移不需要回填）。形状见 `services/ci_callback.build_payload`。
    # 存 URL 而不存"回调配置 JSON"：这里只有一个字段，JSON 会让它无法被校验、也无法查询。
    callback_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[int] = mapped_column(Integer, default=1)


class ScheduleTask(IDMixin, TimestampMixin, Base):
    """定时任务：按随机时间重复执行用例/套件。

    为何不用 cron 表达式：需求是「随机范围」而 cron 只能表达确定时刻。两种模式共用一张表：
    ``interval`` 用 min/max_minutes，``daily`` 用 daily_time + jitter_max_minutes，两组字段互不干扰。
    拆两张表会把「同一个定时任务换个调度方式」变成删了重建，而目标/浏览器/环境那几列是共用的。
    """
    __tablename__ = "schedule_tasks"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))

    # —— 调度语义 ——
    # interval：下次 = now + random(min_minutes, max_minutes)
    # daily：下次 = 今/明日 daily_time + random(0, jitter_max_minutes)
    mode: Mapped[str] = mapped_column(String(16), default="interval")
    min_minutes: Mapped[int] = mapped_column(Integer, default=30)
    max_minutes: Mapped[int] = mapped_column(Integer, default=60)
    # 本地声明时间 "HH:mm"（服务器时区）。存字符串而不存分钟数：页面上填的就是这个形状，
    # 转成分钟数存会让「库里到底约定的是几点」靠反推，跳时区时无法自查。
    daily_time: Mapped[str] = mapped_column(String(5), default="02:00")
    jitter_max_minutes: Mapped[int] = mapped_column(Integer, default=30)

    # —— 执行目标（三选一，与 CiTrigger 同一心智模型）——
    # cases：case_ids 生效；suite：suite_id 生效；perf：perf_group_id 生效（定时压测）。
    target_type: Mapped[str] = mapped_column(String(16), default="cases")
    case_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 整数数组
    suite_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 定时压测的目标线程组。刻意不建外键：线程组可被单独删除，定时任务不该跟着消失
    # （与 last_record_id 同心智）；删除时由调度器分支报 NotFoundError 写进 last_error。
    perf_group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    env_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id"), nullable=True)

    # —— 浏览器（多选，每个各跑一遍）——
    # JSON 字符串数组，元素取值 edge / chrome / none（none = 不启动本地浏览器，走无头 chromium）。
    # 存数组而不是三个布尔列：执行侧要的是「按勾选顺序依次跑」，布尔列抽不出顺序。
    browsers: Mapped[str] = mapped_column(Text, default='["none"]')
    workers: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[int] = mapped_column(Integer, default=1)

    # —— 调度状态（由调度循环回写）——
    # next_run_at 建索引：调度循环每轮都按它 + enabled 抓到期任务。
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # 不建外键：执行记录可以被删（DELETE /execution/records/{id}），而定时任务不应跟着消失。
    last_record_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
