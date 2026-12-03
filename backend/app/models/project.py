"""项目配置模型：项目、环境、变量、参数化数据集、数据库连接。"""
from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class Project(IDMixin, TimestampMixin, Base):
    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String(128), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # 部门归属：项目属于哪个部门。普通用户可见"自己创建的 + 本部门的"（0043）。
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    environments: Mapped[list["Environment"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", lazy="selectin"
    )


class Environment(IDMixin, TimestampMixin, Base):
    __tablename__ = "environments"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(512))
    # 环境级请求头/变量，JSON 字符串
    headers: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped["Project"] = relationship(back_populates="environments")


class Variable(IDMixin, TimestampMixin, Base):
    """项目变量 / 参数化数据。

    scope=param 是早期参数化形态：value 存整段 JSON，靠用例里 ${键} 隐式命中。
    结构化参数化已迁到 ParamDataset，这里保留仅为兼容隐式兜底路径。
    """
    __tablename__ = "variables"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    scope: Mapped[str] = mapped_column(String(32), default="global")  # global(全局变量) / param(参数化数据集)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)


class ParamDataset(IDMixin, TimestampMixin, Base):
    """参数化数据集（§3.7）：列 = pytest parametrize 的 argnames，行 = argvalues。

    用例通过 TestCase.param_dataset_id 显式绑定本集，一行数据 = 一个 pytest 测试项。
    行级开关会编译成 pytest mark（enabled→skip、expect_fail→xfail），
    解析与取数的唯一实现在 app/services/param_data.py。
    """
    __tablename__ = "param_datasets"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128), index=True)  # 项目内唯一（API 层校验）
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 数据来源: manual(手工表格/导入，数据落在 rows) / sql(每次执行现连被测库取数)
    source: Mapped[str] = mapped_column(String(16), default="manual")
    # JSON: [{"name":"username","description":"账号"}]
    columns: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON: [{"id":1,"values":{...},"enabled":true,"expect_fail":false,"note":""}]
    rows: Mapped[str | None] = mapped_column(Text, nullable=True)
    # source=sql 的取数库与 SELECT 语句（只允许查询，守卫见 param_data.guard_select_only）
    db_conn_id: Mapped[int | None] = mapped_column(
        ForeignKey("db_connections.id"), nullable=True, index=True
    )
    sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 本集行数上限；空则取全局硬上限 param_data.PARAM_MAX_ROWS，且只能调小不能突破
    max_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DBConnection(IDMixin, TimestampMixin, Base):
    """目标数据库连接配置（支持多方言）。"""
    __tablename__ = "db_connections"

    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    # 方言: mysql / kingbase(人大金仓) / dm(达梦) / postgres / sqlite / oracle / mssql / 其它
    dialect: Mapped[str] = mapped_column(String(32))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column()
    username: Mapped[str] = mapped_column(String(128))
    # 生产应加密存储
    password: Mapped[str] = mapped_column(String(512))
    database: Mapped[str] = mapped_column(String(128))
