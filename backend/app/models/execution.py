"""测试执行模型：执行记录、报告、性能测试、通知配置、CI 触发、定时任务。"""
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class ExecutionRecord(IDMixin, TimestampMixin, Base):
    """执行记录：可执行单个用例或套件；同时是异步执行的持久化队列。

    run-async 建的行先落 status="queued"，由消费循环（services/exec_queue.py）认领推进到
    running → 终态。不另起 execution_jobs 表是因队列项与执行结果本就是同一实体的两个阶段。
    必须落库：asyncio.create_task 是单进程内存态，重启后任务丢失、记录永停 running。
    """
    __tablename__ = "execution_records"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # 目标类型: case / suite
    target_type: Mapped[str] = mapped_column(String(16), default="case")
    target_id: Mapped[int] = mapped_column(Integer)
    env_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id"), nullable=True)
    # 状态: pending（未入队）/ queued（待认领）/ running / passed / failed / error
    #   后三个是终态，落定后不再被队列触碰（见 exec_queue.recover_stuck）。
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    # skipped：UI 用例未装 Playwright 时不伪装通过，单独统计不计入 failed。
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    triggered_by: Mapped[str] = mapped_column(String(32), default="manual")  # manual / ci / schedule
    logs: Mapped[str | None] = mapped_column(Text, nullable=True)
    # HTML 报告：存可直接访问的 URL（非磁盘路径）。老库由 main._heal_missing_columns 补列。
    report_html: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 报告来源：xhtml = pytest-xhtml 产物；builtin = 平台自绘兜底页。两者观感相近须区分。
    report_html_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 计划期提示（JSON 数组）：参数化展开条数、数据集截断、装载几个接口夹具。
    # 落库以便事后点开记录仍可见。老库由 main._heal_missing_columns 补列。
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 异步执行队列字段：执行参数落库，重启后才能重建计划。存 build_plan 的入参原样
    # （{"case_ids":[...], "suite_id":..., "env_id":...}），消费侧 build_plan(db, **json.loads(...))。
    # 不存 ExecPlan 本身：里面的 ORM 对象跨会话反序列化即 DetachedInstanceError。
    plan_args: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 并发 worker 数（1~16）。独立成列便于执行记录展示。
    workers: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # 触发人 user_id：异步执行横跨进程重启，不落库通知会退化成广播。
    run_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 已尝试次数（认领时 +1，不是跑完才加）。用它做退避与重试上限判定。
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 下次可被认领的时刻（UTC）。None = 立即可领；重试时设为 now + 指数退避。
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    # 基础设施失败原因（非断言失败），给运维读；与 notes（给用户的计划期提示）分开。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class TestReport(IDMixin, TimestampMixin, Base):
    """测试报告（Allure / pytest-xhtml / JSON 摘要）。"""
    __tablename__ = "test_reports"

    record_id: Mapped[int] = mapped_column(ForeignKey("execution_records.id", ondelete="CASCADE"), index=True)
    # 落库取值：json / allure / xhtml / builtin / native_html（唯一来源 core/exec_vocab.REPORT_TYPES）。
    # 请求参数的 html 会先翻译成 report_html_kind or "builtin"，库里永不出现 html。
    report_type: Mapped[str] = mapped_column(String(16), default="allure")
    report_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON


class PerfPlan(IDMixin, TimestampMixin, Base):
    """性能测试计划（Locust）。"""
    __tablename__ = "perf_plans"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 被测端指标采集端点（可选）：返回 {"cpu": 0~100} 的 JSON 接口。
    metrics_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # SSH 采集通道（可选，与 metrics_url 二选一）：SSH 上去跑命令取数（top/uptime）。
    # 密码用 core/crypto（Fernet）加密存储；私钥登录时此列留空。
    ssh_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ssh_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ssh_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ssh_password_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 私钥文件路径（可选，与密码二选一）：存后端服务器本地路径，非密钥本体。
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
    #   [1,2] —— 全部权重 1；[{"api_id":1,"weight":3}, ...] —— 加权轮转
    apis: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 目标 RPS（可选）：设置后切到吞吐量目标，均摊到每用户（locust constant_throughput）。None = 不限速。
    rps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 参数化数据集（可选）：一个虚拟用户绑定一行（user_index % 行数）。
    # 不建外键：数据集可单独删除，压测配置不该被级联牵连。
    param_dataset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 阶梯加压场景（可选，JSON 数组）：[{"users":50,"ramp_sec":10,"hold_sec":60}, ...]。
    # 累计并发：阶段 i 在 ramp_sec 内爬到 users 再持 hold_sec；总时长 = Σ(ramp+hold)。
    # 非空时优先生效，users/spawn_rate/duration_sec 退化为遗留字段；回落合法。
    stages: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 前置条件执行时机。on_start（默认）= 每虚拟用户开跑前执行一次并整场复用；
    # per_request = 每次请求前重跑，仅一次性凭据（验证码/nonce/一次性 token）需要。
    # per_request 下每请求多付一次前置开销，TPS 天花板变成压测机的前置处理能力。
    pre_mode: Mapped[str] = mapped_column(String(16), default="on_start", server_default="on_start")
    # SLA 门限（三列全空 = 不设门槛；任一越线 → 终态 failed 并进通知）。
    # tps 下限：吞吐量低于它算不达标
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
    # 发起本次压测的线程组。不建外键：线程组可单独删除，历史结果不该跟着消失。
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 运行状态: running / done / failed / stopped。结果行开跑前就落库（前端挂 SSE 流），
    # 跑完由后台任务回写终态。
    status: Mapped[str] = mapped_column(String(16), default="done", server_default="done", index=True)
    config_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 指标 JSON: cpu / rt / tps / concurrency / error_rate 时序
    metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 失败原因（failed 行常无 metrics 可读，须单独落点）。引擎降级走 metrics.engine_note。
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    avg_rt_ms: Mapped[int] = mapped_column(Integer, default=0)
    tps: Mapped[int] = mapped_column(Integer, default=0)
    error_rate: Mapped[float] = mapped_column(Float, default=0.0)  # 百分比（0~100），与 metrics 内 error_rate 一致
    # 不建 PerfPlan.results 关系：否则计划列表会把每个计划的所有结果 JSON 一起拉出。
    # 删计划时由 perf.delete_plan 显式清表（SQLite 未开 foreign_keys pragma，ondelete 无效）。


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
    # 压测触发选用的执行环境（case/suite 走 build_plan 的 env 参数）。可空。
    env_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 状态回调地址：执行完成后 POST 终态 JSON 过去，可空 = 不回调。
    # 形状见 services/ci_callback.build_payload。
    callback_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enabled: Mapped[int] = mapped_column(Integer, default=1)


class ScheduleTask(IDMixin, TimestampMixin, Base):
    """定时任务：按随机时间重复执行用例/套件。

    为何不用 cron：需求是「随机范围」，cron 只能表达确定时刻。interval 用 min/max_minutes，
    daily 用 daily_time + jitter_max_minutes，两组字段互不干扰，共用一张表。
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
    # 本地声明时间 "HH:mm"（服务器时区）。存字符串而非分钟数，便于直接自查。
    daily_time: Mapped[str] = mapped_column(String(5), default="02:00")
    jitter_max_minutes: Mapped[int] = mapped_column(Integer, default=30)

    # —— 执行目标（三选一，与 CiTrigger 同一心智模型）——
    # cases：case_ids 生效；suite：suite_id 生效；perf：perf_group_id 生效（定时压测）。
    target_type: Mapped[str] = mapped_column(String(16), default="cases")
    case_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 整数数组
    suite_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 定时压测的目标线程组。不建外键：线程组可单独删除，删除时调度器报 NotFoundError 写 last_error。
    perf_group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    env_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id"), nullable=True)

    # 浏览器（多选，每个各跑一遍）。JSON 字符串数组，取值 edge/chrome/none（none = 无头 chromium）。
    # 存数组而非布尔列：执行侧需按勾选顺序依次跑。
    browsers: Mapped[str] = mapped_column(Text, default='["none"]')
    workers: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[int] = mapped_column(Integer, default=1)

    # —— 调度状态（由调度循环回写）——
    # next_run_at 建索引：调度循环每轮都按它 + enabled 抓到期任务。
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # 不建外键：执行记录可被删，定时任务不应跟着消失。
    last_record_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
