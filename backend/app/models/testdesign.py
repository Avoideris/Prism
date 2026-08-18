"""测试设计模型：接口、元素、用例、套件、脚本。"""
from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class ApiModule(IDMixin, TimestampMixin, Base):
    """接口模块（树节点）。parent_id 为空表示挂在项目根下。"""
    __tablename__ = "api_modules"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("api_modules.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    # 来源: manual / curl / openapi / postman / yapi / apifox
    source: Mapped[str] = mapped_column(String(32), default="manual")


class Api(IDMixin, TimestampMixin, Base):
    """接口定义。"""
    __tablename__ = "apis"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    module_id: Mapped[int | None] = mapped_column(ForeignKey("api_modules.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    method: Mapped[str] = mapped_column(String(16), default="GET")
    path: Mapped[str] = mapped_column(String(1024))
    headers: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON
    params: Mapped[str | None] = mapped_column(Text, nullable=True)    # JSON
    body: Mapped[str | None] = mapped_column(Text, nullable=True)      # JSON
    response_schema: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    # 接口资产的默认断言；被接口用例步骤引用时自动继承，步骤仍可追加专属断言。
    assertions: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    # 接口级前置条件（纯脚本 setup）：该接口被用例步骤引用时，在发起本步请求前执行。
    # 与用例 TestCase.pre_* 的区别：用例级前置整个用例只跑一次（编排层 setup），
    # 接口级前置每次该接口被步骤引用时都跑一次（资产自带 setup）。
    # 不设 pre_ref_case_id——让接口资产反向依赖用例属层级倒置且会成环，
    # 「先跑另一个用例」由用例级 pre_ref_case_id 承担。
    pre_language: Mapped[str] = mapped_column(String(16), default="python")
    pre_script: Mapped[str | None] = mapped_column(Text, nullable=True)
    pre_dependencies: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON，仅记录不自动安装


class ElementPage(IDMixin, TimestampMixin, Base):
    """元素页面（树节点：页面 → 元素）。"""
    __tablename__ = "element_pages"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))

    elements: Mapped[list["Element"]] = relationship(
        back_populates="page", cascade="all, delete-orphan", lazy="selectin"
    )


class Element(IDMixin, TimestampMixin, Base):
    """UI 元素定位器。用例引用后，改定位器下次执行自动生效。"""
    __tablename__ = "elements"

    page_id: Mapped[int] = mapped_column(ForeignKey("element_pages.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    # 定位方式: xpath / css / id / text / name
    locator_type: Mapped[str] = mapped_column(String(16), default="xpath")
    locator_value: Mapped[str] = mapped_column(String(1024))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    page: Mapped["ElementPage"] = relationship(back_populates="elements")


class TestScript(IDMixin, TimestampMixin, Base):
    """前置脚本模板库。用例引用时生成独立副本，编辑副本不影响模板。"""
    __tablename__ = "test_scripts"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    language: Mapped[str] = mapped_column(String(16), default="python")  # python / js
    content: Mapped[str] = mapped_column(Text, default="")
    # 依赖，JSON 数组字符串，如 [{"name":"requests","version":"2.31"}]
    dependencies: Mapped[str | None] = mapped_column(Text, nullable=True)


class TestCase(IDMixin, TimestampMixin, Base):
    """测试用例（参考 ApiFox）。"""
    __tablename__ = "test_cases"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    case_type: Mapped[str] = mapped_column(String(16), default="api")  # api / ui
    method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    api_id: Mapped[int | None] = mapped_column(ForeignKey("apis.id"), nullable=True)

    request: Mapped[str | None] = mapped_column(Text, nullable=True)      # JSON: headers/params/body
    assertions: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON 数组
    extractors: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON 数组
    ui_steps: Mapped[str | None] = mapped_column(Text, nullable=True)     # JSON 数组（引用 element_id）
    # Playwright codegen 录制生成的 pytest 脚本。存在时 UI runner 交给 pytest-playwright 执行。
    script_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 接口步骤（多选）：JSON 数组，每元素 {api_ids:[int], title?:str}。
    # 一个用例由有序步骤序列组成，单步可批量引用多条「接口管理」接口。
    api_steps: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 前置条件
    pre_language: Mapped[str] = mapped_column(String(16), default="python")
    pre_script: Mapped[str | None] = mapped_column(Text, nullable=True)   # 前置代码（可为脚本副本）
    pre_ref_case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id"), nullable=True)
    pre_dependencies: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON

    # 后置处理（Teardown）：用例执行结束（通过/失败均触发）后运行，核心场景=清理数据库脏数据。
    post_language: Mapped[str] = mapped_column(String(16), default="python")
    post_script: Mapped[str | None] = mapped_column(Text, nullable=True)  # 后置代码（可为脚本副本）
    post_dependencies: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    # 后置清理目标库：用于执行清理 SQL（DELETE/UPDATE 等）。与 db_conn_id（断言读）区分。
    post_db_conn_id: Mapped[int | None] = mapped_column(
        ForeignKey("db_connections.id"), nullable=True, index=True
    )

    # 数据库断言目标库：用例级别绑定一个被测库连接，供 db 类型断言跑 SQL 比对用
    db_conn_id: Mapped[int | None] = mapped_column(
        ForeignKey("db_connections.id"), nullable=True, index=True
    )


class Suite(IDMixin, TimestampMixin, Base):
    """用例套件。"""
    __tablename__ = "suites"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 失败策略: continue / stop
    on_failure: Mapped[str] = mapped_column(String(16), default="continue")

    items: Mapped[list["SuiteItem"]] = relationship(
        back_populates="suite", cascade="all, delete-orphan", lazy="selectin"
    )


class SuiteItem(IDMixin, Base):
    """套件-用例关联（含顺序）。"""
    __tablename__ = "suite_items"

    suite_id: Mapped[int] = mapped_column(ForeignKey("suites.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"))
    order_no: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)

    suite: Mapped["Suite"] = relationship(back_populates="items")
