"""测试设计相关 schemas：接口 Api + 用例 TestCase。"""
from datetime import datetime

from pydantic import BaseModel


# ==================== 接口 Api ====================
class ApiCreate(BaseModel):
    project_id: int
    module_id: int | None = None
    name: str
    method: str = "GET"
    path: str
    headers: str | None = None
    params: str | None = None
    body: str | None = None
    assertions: str | None = None
    pre_language: str = "python"
    pre_script: str | None = None
    pre_dependencies: str | None = None


class ApiUpdate(BaseModel):
    module_id: int | None = None
    name: str | None = None
    method: str | None = None
    path: str | None = None
    headers: str | None = None
    params: str | None = None
    body: str | None = None
    assertions: str | None = None
    pre_language: str | None = None
    pre_script: str | None = None
    pre_dependencies: str | None = None


class ApiOut(BaseModel):
    id: int
    project_id: int
    module_id: int | None
    name: str
    method: str
    path: str
    headers: str | None
    params: str | None
    body: str | None
    assertions: str | None
    pre_language: str
    pre_script: str | None
    pre_dependencies: str | None
    created_at: datetime | None = None

    class Config:
        from_attributes = True


# ==================== 用例 TestCase ====================
class CaseCreate(BaseModel):
    project_id: int
    name: str
    case_type: str = "api"
    method: str | None = None
    url: str | None = None
    api_id: int | None = None
    request: str | None = None
    assertions: str | None = None
    extractors: str | None = None
    ui_steps: str | None = None
    script_source: str | None = None
    api_steps: str | None = None
    pre_language: str = "python"
    pre_script: str | None = None
    pre_ref_case_id: int | None = None
    pre_dependencies: str | None = None
    post_language: str = "python"
    post_script: str | None = None
    post_dependencies: str | None = None
    post_db_conn_id: int | None = None
    db_conn_id: int | None = None


class CaseUpdate(BaseModel):
    name: str | None = None
    case_type: str | None = None
    method: str | None = None
    url: str | None = None
    api_id: int | None = None
    request: str | None = None
    assertions: str | None = None
    extractors: str | None = None
    ui_steps: str | None = None
    script_source: str | None = None
    api_steps: str | None = None
    pre_language: str | None = None
    pre_script: str | None = None
    pre_ref_case_id: int | None = None
    pre_dependencies: str | None = None
    post_language: str | None = None
    post_script: str | None = None
    post_dependencies: str | None = None
    post_db_conn_id: int | None = None
    db_conn_id: int | None = None


class CaseOut(BaseModel):
    id: int
    project_id: int
    name: str
    case_type: str
    method: str | None
    url: str | None
    api_id: int | None
    request: str | None
    assertions: str | None
    extractors: str | None
    ui_steps: str | None
    script_source: str | None = None
    api_steps: str | None = None
    pre_language: str
    pre_script: str | None
    pre_ref_case_id: int | None
    pre_dependencies: str | None
    post_language: str = "python"
    post_script: str | None = None
    post_dependencies: str | None = None
    post_db_conn_id: int | None = None
    db_conn_id: int | None = None
    created_at: datetime | None = None

    class Config:
        from_attributes = True
