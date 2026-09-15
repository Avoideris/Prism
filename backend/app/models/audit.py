"""操作审计（§1.12b · PRD `OBS-01`）。

改动前全仓**没有审计表**（36 张表里一张都没有）、没有写入钩子、没有查询接口：
"谁在什么时候改了权限 / 轮换了 CI token / 登录失败了"在库里查不到。这张表补上它。

写入一律经 `app/core/audit.py` 的 `AuditMiddleware` / `write_audit`，
**不要在别处直接 `db.add(AuditLog(...))`** —— 独立会话、脱敏、响亮失败这三条纪律
都在那个模块里，绕过去就等于把"审计丢数据没人知道"请回来。

## 为什么是 append-only 流水账

一条操作一行，**不更新、不级联删除**。因此：

  - **actor_id / target_id 刻意不加外键**：删掉一个用户不该把"他当初做过什么"
    一起抹掉 —— 那正是审计要保住的东西（照 `notifications.source_id` 的先例）。
  - `actor_name` 另存一份**当时的**名字快照：用户改名或删号之后，
    `actor_id` 还是那个稳定的主键，而 `actor_name` 让这条记录仍读得懂。
  - 只有 `created_at`，没有 `updated_at`（`TimestampMixin` 那一列在这里永远是噪声）。

## outcome 是派生列

`outcome` 由 `status_code` 推出来（`core/audit.outcome_of`），存下来只是为了
让"有没有人在越权试探"变成一句 `WHERE outcome = 'denied'`，而不是让运维记住
401/403 的枚举。派生关系由 `tests/test_audit.py` 钉住，不构成第二份事实来源。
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
    # 执行链路（`exec-<记录 id>`）。HTTP 请求侧通常为空 —— 它在这里的用途是
    # "把这条审计和它触发的那次执行串起来"，不是给每个请求编一个。
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ── 谁 ──────────────────────────────────────────────────────────────────
    # user / ci_token / record_token / anonymous / system，取值域见 core/audit.py。
    actor_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ACTOR_ANONYMOUS
    )
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # ── 做了什么 ────────────────────────────────────────────────────────────
    # 语义动作（`user.create`）优先；端点没标注时回落到**路由函数名**
    # （`create_user`），见 core/audit.build_entry。
    action: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 字符串而非整数：不是所有资源的主键都是 int（录制 id、CI token 名……），
    # 而且它**没有外键**，不受目标表主键类型约束。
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
