"""站内通知（收件箱）模型。

与 :mod:`app.models.execution` 里的 ``NotifyConfig`` 是两件事：那个管**站外**投递
（邮件 / 钉钉 / 飞书），这张表是**站内**收件箱，供右上角铃铛读。
"""
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime

# 事件分类
CATEGORY_EXECUTION = "execution"
CATEGORY_AI_CHAT = "ai_chat"
# 事件级别
LEVEL_SUCCESS = "success"
LEVEL_FAILURE = "failure"


class Notification(IDMixin, TimestampMixin, Base):
    """一条站内通知，一个收件人一行（扇出模型）。

    不建「通知 + 已读关联表」：通知都是给具体人看的运行结果，扇出后未读数是一句
    count(*) where user_id=? and read_at is null，删用户也随外键走干净。
    """

    __tablename__ = "notifications"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    category: Mapped[str] = mapped_column(String(16))  # execution / ai_chat
    level: Mapped[str] = mapped_column(String(16))  # success / failure
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 事件源 id：execution_records.id 或 chat_sessions.id。不加外键：通知是流水账而非投影，
    # 删源记录不该抹掉通知；点进去取不到时前端退化成"只标已读、不跳转"。
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NULL = 未读。已读状态按行存，所以"点开就是已读"只是一次 UPDATE。
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    __table_args__ = (
        # 铃铛角标每 20 秒查一次未读数，是这张表最热的查询
        Index("ix_notifications_user_read", "user_id", "read_at"),
        # AI 成功通知的"同会话只留最新一条"要先按这三列找旧条目
        Index("ix_notifications_user_source", "user_id", "category", "source_id"),
    )
