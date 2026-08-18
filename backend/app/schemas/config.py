"""配置相关 schema（变量、数据库连接）。"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, model_validator

# 基线 §3.7：变量与参数化两类。统一词汇表为 global(全局变量) / param(参数化数据集)。
VariableScope = Literal["global", "param"]


# ==================== 变量 ====================
class VariableCreate(BaseModel):
    project_id: int
    name: str
    value: str | None = None
    scope: VariableScope = "global"
    description: str | None = None


class VariableUpdate(BaseModel):
    name: str | None = None
    value: str | None = None
    scope: VariableScope | None = None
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
    # 不回显明文密码，只回显是否已设置（区分密码为空 vs 已加密存）
    has_password: bool = False
    database: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True

    @model_validator(mode="before")
    @classmethod
    def _derive_has_password(cls, data):
        """填充 has_password：从 ORM 对象的 password 列派生，不暴露明文。

        response_model 直接 return ORM 实例时，from_attributes 会把 ORM 列名映射到字段，
        但 has_password 不是列；这里在 before 阶段从原 password 派生，并抹掉明文。
        """
        # ORM 实例（有 password 属性）
        pwd = None
        if hasattr(data, "password"):
            pwd = getattr(data, "password", None)
        elif isinstance(data, dict):
            pwd = data.get("password")
        has = bool(pwd)
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "password"}
            data["has_password"] = has
            return data
        # ORM 对象：直接返回，has_password 由下方 from_attributes 取不到时回退默认；
        # 改用拷贝成 dict 注入更稳。
        return {
            "id": data.id,
            "project_id": data.project_id,
            "name": data.name,
            "dialect": data.dialect,
            "host": data.host,
            "port": data.port,
            "username": data.username,
            "has_password": has,
            "database": data.database,
            "created_at": data.created_at,
        }
