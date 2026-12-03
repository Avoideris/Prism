"""项目配置相关 schemas。"""
import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator


# 基线 §3.6：环境级 headers 为 JSON 字符串。校验合法性，避免运行期消费时报错难定位。
def _validate_headers(v: str | None) -> str | None:
    if not v or not v.strip():
        return None
    try:
        parsed = json.loads(v)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"headers 不是合法 JSON：{exc}") from exc
    # 规范化为紧凑 JSON，统一存储形态（dict 才是有意义的环境头）
    if not isinstance(parsed, dict):
        raise ValueError("headers 必须是 JSON 对象（键值对），如 {\"Content-Type\":\"application/json\"}")
    return json.dumps(parsed, ensure_ascii=False)


# ---------- 项目 ----------
class ProjectCreate(BaseModel):
    name: str
    description: str | None = None
    department_id: int | None = None


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    department_id: int | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    description: str | None
    owner_id: int | None
    # 部门归属（0043）。null = 未分配（公共可见）。前端据此显示/编辑归属。
    department_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # 统计字段（列表时聚合注入）
    env_count: int = 0
    case_count: int = 0

    model_config = ConfigDict(from_attributes=True)


# ---------- 环境 ----------
class EnvCreate(BaseModel):
    name: str
    base_url: str
    headers: str | None = None

    _validate_headers = field_validator("headers")(_validate_headers)


class EnvUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    headers: str | None = None

    _validate_headers = field_validator("headers")(_validate_headers)


class EnvOut(BaseModel):
    id: int
    project_id: int
    name: str
    base_url: str
    headers: str | None
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
