"""操作审计的响应模型（§1.12b · PRD `OBS-01`）。"""
from datetime import datetime

from pydantic import BaseModel, ConfigDict

__all__ = ["AuditLogOut"]


class AuditLogOut(BaseModel):
    """一条审计（只读）。

    `detail` 保持**原始 JSON 文本**而不是解析成对象：这一列允许是
    `{"_truncated": true, ...}` 这种"内容被截断了"的标记（见 `core.audit._dump_detail`），
    解析再回吐会让接口对"库里到底存了什么"说假话。消费方自己 `JSON.parse`。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    request_id: str | None = None
    trace_id: str | None = None
    actor_type: str
    actor_id: int | None = None
    actor_name: str | None = None
    action: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    method: str
    path: str
    status_code: int
    outcome: str
    summary: str | None = None
    detail: str | None = None
    ip: str | None = None
    user_agent: str | None = None
    duration_ms: int
