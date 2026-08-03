"""配置相关 schema（变量、数据库连接）。"""
from datetime import datetime

from pydantic import BaseModel


# ==================== 变量 ====================
class VariableCreate(BaseModel):
    project_id: int
    name: str
    value: str | None = None
    scope: str = "global"
    description: str | None = None


class VariableUpdate(BaseModel):
    name: str | None = None
    value: str | None = None
    scope: str | None = None
    description: str | None = None


class VariableOut(BaseModel):
    id: int
    project_id: int
    name: str
    value: str | None
    scope: str
    description: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True


# ==================== 数据库连接 ====================
class DBConnCreate(BaseModel):
    project_id: int
    name: str
    dialect: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None
    database: str | None = None


class DBConnUpdate(BaseModel):
    name: str | None = None
    dialect: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    database: str | None = None


class DBConnOut(BaseModel):
    id: int
    project_id: int
    name: str
    dialect: str
    host: str
    port: int
    username: str | None
    database: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True
