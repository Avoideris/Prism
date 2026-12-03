"""测试设计相关 schemas：接口 Api + 接口夹具 ApiFixture + 用例 TestCase。"""
import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator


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
    extractors: str | None = None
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
    extractors: str | None = None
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
    extractors: str | None
    pre_language: str
    pre_script: str | None
    pre_dependencies: str | None
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


# ==================== 接口夹具 ApiFixture ====================
# 与本文件其它 schema 的差异：suite_ids 用 list[int] 而非 JSON 字符串。
# headers/body 那些是用户任意 JSON 才存原文；suite_ids 是纯 int 数组，能在边界校验就别留到计划期炸。
class ApiFixtureCreate(BaseModel):
    project_id: int
    name: str
    description: str | None = None
    scope: str = "session"
    setup_kind: str = "api"
    setup_api_id: int | None = None
    setup_language: str = "python"
    setup_script: str | None = None
    teardown_kind: str = "none"
    teardown_api_id: int | None = None
    teardown_language: str = "python"
    teardown_script: str | None = None
    teardown_db_conn_id: int | None = None
    apply_to: str = "project"
    suite_ids: list[int] | None = None
    order_no: int = 0
    enabled: int = 1


class ApiFixtureUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    scope: str | None = None
    setup_kind: str | None = None
    setup_api_id: int | None = None
    setup_language: str | None = None
    setup_script: str | None = None
    teardown_kind: str | None = None
    teardown_api_id: int | None = None
    teardown_language: str | None = None
    teardown_script: str | None = None
    teardown_db_conn_id: int | None = None
    apply_to: str | None = None
    suite_ids: list[int] | None = None
    order_no: int | None = None
    enabled: int | None = None


class ApiFixtureOut(BaseModel):
    id: int
    project_id: int
    name: str
    description: str | None
    scope: str
    setup_kind: str
    setup_api_id: int | None
    setup_language: str
    setup_script: str | None
    teardown_kind: str
    teardown_api_id: int | None
    teardown_language: str
    teardown_script: str | None
    teardown_db_conn_id: int | None
    apply_to: str
    suite_ids: list[int] | None = None
    order_no: int
    enabled: int
    created_at: datetime | None = None

    # 库里存 JSON 文本，出参给 int 数组。脏值降级成 None 而非抛 500（读列表不该因一行坏数据整页打不开）。
    @field_validator("suite_ids", mode="before")
    @classmethod
    def _parse_suite_ids(cls, v):
        if v is None or isinstance(v, list):
            return v
        if isinstance(v, str):
            if not v.strip():
                return None
            try:
                parsed = json.loads(v)
            except (ValueError, TypeError):
                return None
            if isinstance(parsed, list):
                return [int(x) for x in parsed if isinstance(x, (int, str)) and str(x).lstrip("-").isdigit()]
        return None

    model_config = ConfigDict(from_attributes=True)


# ==================== 用例 TestCase ====================
# 提取器（extractors）**不在用例 schema 里**：只在接口资产上维护（§5.35 单源）。
class CaseCreate(BaseModel):
    project_id: int
    folder_id: int | None = None
    name: str
    case_type: str = "api"
    method: str | None = None
    url: str | None = None
    api_id: int | None = None
    request: str | None = None
    assertions: str | None = None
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
    # 参数化数据（§3.7）：绑定的数据集 + 勾选的行 id（JSON int 数组，空=全部行）
    param_dataset_id: int | None = None
    param_row_ids: str | None = None


class CaseUpdate(BaseModel):
    folder_id: int | None = None
    name: str | None = None
    case_type: str | None = None
    method: str | None = None
    url: str | None = None
    api_id: int | None = None
    request: str | None = None
    assertions: str | None = None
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
    param_dataset_id: int | None = None
    param_row_ids: str | None = None


class CaseOut(BaseModel):
    id: int
    project_id: int
    folder_id: int | None = None
    name: str
    case_type: str
    method: str | None
    url: str | None
    api_id: int | None
    request: str | None
    assertions: str | None
    ui_steps: str | None
    script_source: str | None = None
    api_steps: str | None = None
    source: str = "manual"
    source_ref: str | None = None
    pre_language: str
    pre_script: str | None
    pre_ref_case_id: int | None
    pre_dependencies: str | None
    post_language: str = "python"
    post_script: str | None = None
    post_dependencies: str | None = None
    post_db_conn_id: int | None = None
    db_conn_id: int | None = None
    param_dataset_id: int | None = None
    param_row_ids: str | None = None
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
