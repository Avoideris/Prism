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
    """一条站内通知。**一个收件人一行**（扇出模型）。

    为什么不建「一条通知 + 一张已读关联表」：本平台的通知都是给具体人看的运行结果，
    没有"同一条内容给全员且要统计谁读了"的诉求。扇出成行之后，未读数就是一句
    ``count(*) where user_id=? and read_at is null``，不用联表；删用户也随外键一起走干净。
    """

    __tablename__ = "notifications"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    category: Mapped[str] = mapped_column(String(16))  # execution / ai_chat
    level: Mapped[str] = mapped_column(String(16))  # success / failure
    title: Mapped[str] = mapped_column(String(255))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 事件源 id：execution_records.id 或 chat_sessions.id。
    # **刻意不加外键**：删掉一条执行记录不该把"它当初失败过"这段历史一起抹掉，
    # 站内通知是流水账而非投影。点进去按 id 取不到时，前端退化成"只标已读、不跳转"。
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NULL = 未读。已读状态按行存，所以"点开就是已读"只是一次 UPDATE。
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    __table_args__ = (
        # 铃铛角标每 20 秒查一次未读数，是这张表最热的查询
        Index("ix_notifications_user_read", "user_id", "read_at"),
        # AI 成功通知的"同会话只留最新一条"要先按这三列找旧条目
        Index("ix_notifications_user_source", "user_id", "category", "source_id"),
    )
