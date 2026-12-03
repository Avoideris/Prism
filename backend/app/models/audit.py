"""操作审计（§1.12b · PRD `OBS-01`）。

记录"谁改了权限 / 轮换了 CI token / 登录失败"。写入一律经 app/core/audit.py 的
AuditMiddleware / write_audit（独立会话、脱敏、响亮失败），别在别处直接 db.add(AuditLog(...))。

append-only 流水账，一条操作一行，不更新、不级联删除：
- actor_id / target_id 不加外键：删用户不该抹掉他做过什么。
- actor_name 存当时的名字快照，用户改名/删号后仍读得懂。
- 只有 created_at，没有 updated_at。

outcome 是派生列：由 status_code 推出（core/audit.outcome_of），存下来让越权试探变成
一句 WHERE outcome = 'denied'。派生关系由 tests/test_audit.py 钉住。
"""
from datetime import datetime

from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.audit import ACTOR_ANONYMOUS, OUTCOME_SUCCESS
from app.database import Base
from app.models.mixins import IDMixin, UTCDateTime, utcnow


class AuditLog(IDMixin, Base):
    """一条操作审计。"""

    __tablename__ = "audit_logs"

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, nullable=False)

    # ── 关联 ────────────────────────────────────────────────────────────────
    # 与 §1.12a 的请求链路对齐：有了它，一条审计能直接 grep 到那次请求的全部日志。
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 执行链路（exec-<记录 id>）。HTTP 请求侧通常为空，用于把审计和它触发的执行串起来。
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ── 谁 ──────────────────────────────────────────────────────────────────
    # user / ci_token / record_token / anonymous / system，取值域见 core/audit.py。
    actor_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ACTOR_ANONYMOUS
    )
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ── 做了什么 ────────────────────────────────────────────────────────────
    # 语义动作（user.create）优先；端点没标注时回落到路由函数名（见 core/audit.build_entry）。
    action: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 字符串而非整数：不是所有资源主键都是 int（录制 id、CI token 名），且无外键。
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ── 从哪来、结果如何 ────────────────────────────────────────────────────
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(
        String(16), nullable=False, default=OUTCOME_SUCCESS
    )
    summary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 脱敏后的 JSON 文本（`core/audit.redact_detail`）。**绝不落请求体**。
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        # 审计列表的默认排序 + 保留期清理的扫描列（都是"按时间倒序/按时间早于"）
        Index("ix_audit_logs_created_at", "created_at"),
        # "某人最近做了什么" —— 审计最常被问的第二句
        Index("ix_audit_logs_actor", "actor_type", "actor_id"),
        # "谁改过权限" / "谁动过这条资源"
        Index("ix_audit_logs_action", "action"),
        Index("ix_audit_logs_target", "target_type", "target_id"),
        # "有没有人在越权试探"
        Index("ix_audit_logs_outcome", "outcome"),
    )
