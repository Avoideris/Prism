"""项目配置相关 schemas。"""
from datetime import datetime

from pydantic import BaseModel


# ---------- 项目 ----------
class ProjectCreate(BaseModel):
    name: str
    description: str | None = None


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str | None
    owner_id: int | None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # 统计字段（列表时聚合注入）
    env_count: int = 0
    case_count: int = 0

    class Config:
        from_attributes = True


# ---------- 环境 ----------
class EnvCreate(BaseModel):
    name: str
    base_url: str
    headers: str | None = None


class EnvUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    headers: str | None = None


class EnvOut(BaseModel):
    id: int
    project_id: int
    name: str
    base_url: str
    headers: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True
