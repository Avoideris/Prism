"""测试执行模型：执行记录、报告、性能测试、通知配置、CI 触发。"""
from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class ExecutionRecord(IDMixin, TimestampMixin, Base):
    """执行记录：可执行单个用例或套件。"""
    __tablename__ = "execution_records"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # 目标类型: case / suite
    target_type: Mapped[str] = mapped_column(String(16), default="case")
    target_id: Mapped[int] = mapped_column(Integer)
    env_id: Mapped[int | None] = mapped_column(ForeignKey("environments.id"), nullable=True)
    # 状态: pending / running / passed / failed / error
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    # skipped：UI 用例未装 Playwright 时不伪装通过，单独统计不计入 failed。
    skipped: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    triggered_by: Mapped[str] = mapped_column(String(32), default="manual")  # manual / ci / schedule
    logs: Mapped[str | None] = mapped_column(Text, nullable=True)


class TestReport(IDMixin, TimestampMixin, Base):
    """测试报告（Allure）。"""
    __tablename__ = "test_reports"

    record_id: Mapped[int] = mapped_column(ForeignKey("execution_records.id", ondelete="CASCADE"), index=True)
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

    thread_groups: Mapped[list["PerfThreadGroup"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", lazy="selectin"
    )


class PerfThreadGroup(IDMixin, Base):
    """线程组：并发用户数、加压、持续时间。"""
    __tablename__ = "perf_thread_groups"

    plan_id: Mapped[int] = mapped_column(ForeignKey("perf_plans.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    users: Mapped[int] = mapped_column(Integer, default=10)
    spawn_rate: Mapped[int] = mapped_column(Integer, default=1)
    duration_sec: Mapped[int] = mapped_column(Integer, default=60)
    # 引用接口，JSON 数组：[{"api_id":1,"weight":1}]
    apis: Mapped[str | None] = mapped_column(Text, nullable=True)

    plan: Mapped["PerfPlan"] = relationship(back_populates="thread_groups")


class PerfResult(IDMixin, TimestampMixin, Base):
    """性能测试结果指标。"""
    __tablename__ = "perf_results"

    plan_id: Mapped[int] = mapped_column(ForeignKey("perf_plans.id", ondelete="CASCADE"), index=True)
    # 指标 JSON: cpu / rt / tps / concurrency / error_rate 时序
    metrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    avg_rt_ms: Mapped[int] = mapped_column(Integer, default=0)
    tps: Mapped[int] = mapped_column(Integer, default=0)
    error_rate: Mapped[float] = mapped_column(Float, default=0.0)  # 百分比（0~100），与 metrics 内 error_rate 一致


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
    target_type: Mapped[str] = mapped_column(String(16), default="suite")
    target_id: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
