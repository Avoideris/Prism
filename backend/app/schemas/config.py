"""配置相关 schema（变量、参数化数据集、数据库连接）。"""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

# 基线 §3.7：变量与参数化两类。统一词汇表为 global(全局变量) / param(参数化数据集)。
VariableScope = Literal["global", "param"]

# 参数化数据集来源：manual(手工表格/CSV·JSON 导入) / sql(执行时现连被测库取数)
ParamSource = Literal["manual", "sql"]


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

    model_config = ConfigDict(from_attributes=True)


# ==================== 参数化数据集 ====================
class ParamColumn(BaseModel):
    """一列 = pytest parametrize 的一个 argname，用例里以 ${name} 引用。"""
    name: str
    description: str = ""


class ParamRow(BaseModel):
    """一行 = 一个 pytest 测试项。

    id 由后端归一化补齐（用例侧靠它勾选行）；enabled/expect_fail 会编译成 pytest mark。
    """
    id: int | None = None
    values: dict[str, Any] = {}
    enabled: bool = True      # False → pytest.mark.skip
    expect_fail: bool = False  # True  → pytest.mark.xfail(strict=False)
    note: str = ""


class ParamDatasetCreate(BaseModel):
    project_id: int
    name: str
    description: str | None = None
    source: ParamSource = "manual"
    columns: list[ParamColumn] = []
    rows: list[ParamRow] = []
    db_conn_id: int | None = None
    sql: str | None = None
    max_rows: int | None = None


class ParamDatasetUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    source: ParamSource | None = None
    columns: list[ParamColumn] | None = None
    rows: list[ParamRow] | None = None
    db_conn_id: int | None = None
    sql: str | None = None
    max_rows: int | None = None


class ParamDatasetOut(BaseModel):
    """详情：columns / rows 以**对象**回（不是 JSON 字符串），前端直接渲染表格。"""
    id: int
    project_id: int
    name: str
    description: str | None = None
    source: str
    columns: list[ParamColumn] = []
    rows: list[ParamRow] = []
    db_conn_id: int | None = None
    sql: str | None = None
    max_rows: int | None = None
    created_at: datetime | None = None


class ParamDatasetListItem(BaseModel):
    """列表项：不回 rows 全量（几百行 × N 集会把列表接口撑爆），只回列名与行数。"""
    id: int
    project_id: int
    name: str
    description: str | None = None
    source: str
    column_names: list[str] = []
    row_count: int = 0
    enabled_row_count: int = 0
    db_conn_id: int | None = None
    max_rows: int | None = None
    created_at: datetime | None = None


class ParamParseIn(BaseModel):
    """CSV / JSON 文本解析成列+行（只预览，不落库）。"""
    format: Literal["csv", "json"] = "csv"
    text: str = ""


class ParamPreviewSqlIn(BaseModel):
    """SQL 取数预览。只允许 SELECT / WITH，守卫在 services.param_data 里。"""
    db_conn_id: int
    sql: str
    limit: int | None = None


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

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def _derive_has_password(cls, data):
        """填充 has_password：从 ORM 的 password 列派生（has_password 不是列），并抹掉明文。"""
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
        # ORM 对象：拷成 dict 注入更稳（避免 from_attributes 取不到 has_password 回退默认）。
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
