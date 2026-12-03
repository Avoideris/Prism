"""测试设计模型：接口、元素、用例、套件、脚本、录制会话。"""
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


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
    # 曾有一列 response_schema 无人读写，已从模型撤回；老库那列留着不动（SQLite 删列需重建整表）。
    # 接口资产的默认断言；被接口用例步骤引用时自动继承，步骤仍可追加专属断言。
    assertions: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    # 响应提取器（§5.35），JSON 数组，每元素 {name, source, expr, scope}。
    # source ∈ body/raw/regex/header/cookie/status/elapsed，见 runner/api_runner.EXTRACT_SOURCES。
    # 提取只在接口资产上维护（用例侧不存）。代价：同一接口在一条用例里引用两次会互相覆盖变量。
    extractors: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    # 接口级前置（纯脚本 setup）：该接口每次被步骤引用、发起请求前执行一次。
    # 与用例级 pre_（整个用例只跑一次）不同。不设 pre_ref_case_id（会层级倒置且成环）。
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
    # 定位方式: xpath / css / id / name / text / placeholder / role / label / test_id /
    # title / alt / playwright（完整选择器串，可含 " >> " 链式）。
    # 各类型如何转成 Playwright 选择器见 runner/ui_runner.py::_build_locator。
    locator_type: Mapped[str] = mapped_column(String(16), default="xpath")
    locator_value: Mapped[str] = mapped_column(String(1024), default="")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # 元素种类：'element'=普通 UI 元素（locator_*）；'api'=抓取接口（api_match + api_extractors）。
    # 老数据默认 element，接口类型的 locator_value 可留空。
    element_kind: Mapped[str] = mapped_column(String(16), default="element")
    # 接口匹配条件（element_kind='api' 时）：JSON {"url_pattern": "**/api/v1/search*", "method": "POST"|""}
    api_match: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 接口提取规则：JSON [{"name": "firstId", "jsonpath": "$.data.list[0].id"}]，抓到后写进执行变量供 ${name} 用
    api_extractors: Mapped[str | None] = mapped_column(Text, nullable=True)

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
    # 来源：manual = 人写的前置脚本；recording = UI 录制的 codegen 产物存档。
    # 用来把两者在脚本库列表里分开。默认 manual。
    source: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")


class ApiFixture(IDMixin, TimestampMixin, Base):
    """接口夹具（§5.39）：conftest.py 式的共享、autouse、按作用域只跑一次的前后置。

    与三层前后置的分工：TestCase.pre_/post_（每用例一份）、Api.pre_script（接口每次被引用跑）、
    TestScript（引用即拷贝）。夹具补的是 autouse + 按作用域只跑一次并自动收尾（teardown 倒序）。
    独立表而非 Api 加 is_fixture 标记：避免同一接口的资产/夹具两种身份共用一行互相污染。
    setup 体二选一（setup_kind）、teardown 体三选一（teardown_kind），执行见 app/runner/fixtures.py。
    """
    __tablename__ = "api_fixtures"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 作用域：session=整次执行只跑一次；case=每个执行项跑一次（参数化 N 行就是 N 次）。
    # 只有这两档：再分 module/class 是假分层。
    scope: Mapped[str] = mapped_column(String(16), default="session")
    # setup 体：api=跑一个接口资产（当合成单步用例执行，断言/提取/渲染全继承）；script=跑一段脚本
    setup_kind: Mapped[str] = mapped_column(String(16), default="api")
    setup_api_id: Mapped[int | None] = mapped_column(ForeignKey("apis.id"), nullable=True, index=True)
    setup_language: Mapped[str] = mapped_column(String(16), default="python")  # python / javascript
    setup_script: Mapped[str | None] = mapped_column(Text, nullable=True)
    # teardown 体：none / api / script / sql。sql 时 teardown_script 存清理 SQL 文本，
    # 目标库取 teardown_db_conn_id（与 TestCase.post_db_conn_id 同一套语义）。
    teardown_kind: Mapped[str] = mapped_column(String(16), default="none")
    teardown_api_id: Mapped[int | None] = mapped_column(ForeignKey("apis.id"), nullable=True, index=True)
    teardown_language: Mapped[str] = mapped_column(String(16), default="python")
    teardown_script: Mapped[str | None] = mapped_column(Text, nullable=True)
    teardown_db_conn_id: Mapped[int | None] = mapped_column(
        ForeignKey("db_connections.id"), nullable=True, index=True
    )
    # 生效范围：project=该项目任何执行都装载；suite=只在 suite_ids 的套件执行里装载。
    apply_to: Mapped[str] = mapped_column(String(16), default="project")
    suite_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON int 数组
    # setup 按 order_no 正序；teardown 一律倒序（LIFO，conftest 语义）
    order_no: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)


class CaseFolder(IDMixin, TimestampMixin, Base):
    """项目内可嵌套的用例目录；关键词用于新用例自动归类。"""
    __tablename__ = "case_folders"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("case_folders.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    keywords: Mapped[str] = mapped_column(Text, default="[]")


class TestCase(IDMixin, TimestampMixin, Base):
    """测试用例（参考 ApiFox）。"""
    __tablename__ = "test_cases"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("case_folders.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    case_type: Mapped[str] = mapped_column(String(16), default="api")  # api / ui
    method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    api_id: Mapped[int | None] = mapped_column(ForeignKey("apis.id"), nullable=True)

    request: Mapped[str | None] = mapped_column(Text, nullable=True)      # JSON: headers/params/body
    assertions: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON 数组
    # 提取器**刻意不在这里**：见 Api.extractors 的注记（§5.35 单源）。
    ui_steps: Mapped[str | None] = mapped_column(Text, nullable=True)     # JSON 数组（引用 element_id）
    # Playwright codegen 录制生成的 pytest 脚本。存在时 UI runner 交给 pytest-playwright 执行。
    script_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 接口步骤（多选）：JSON 数组，每元素 {api_ids:[int], title?:str}。
    # 一个用例由有序步骤序列组成，单步可批量引用多条「接口管理」接口。
    api_steps: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 用例来源。manual=人工创建，ai=AI 测试工坊发布；source_ref 用于追溯草稿。
    source: Mapped[str] = mapped_column(
        String(16), default="manual", server_default="manual", index=True
    )
    source_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)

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

    # 参数化数据（§3.7）：显式绑定一个数据集，数据集的每一行展开成一个 pytest 测试项。
    # 不绑定时仍走 exec_engine.expand_param_cases 的隐式兜底（扫用例文本里的 ${键}）。
    param_dataset_id: Mapped[int | None] = mapped_column(
        ForeignKey("param_datasets.id"), nullable=True, index=True
    )
    # JSON int 数组，指向 ParamDataset.rows 里的行 id；null/空数组 = 该数据集全部行。
    # 存 id 而非下标：中间插一行不会让所有勾选错位。
    param_row_ids: Mapped[str | None] = mapped_column(Text, nullable=True)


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


class RecordingSession(TimestampMixin, Base):
    """一次服务端录制会话的留档。

    实时状态在 browser_recorder._sessions；落库是为在录制期间进程重启后，接口仍能说清
    「这场录制丢了，请重开」而非「会话不存在」。origin 恒为 "server"（"local" 是历史值）。
    id 用 uuid hex 而非自增整数，与 browser_recorder.Session.id 同形，路径参数两边共用。
    """
    __tablename__ = "recording_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(128), default="录制 UI 用例")
    url: Mapped[str] = mapped_column(String(2048), default="")
    # server = bridge 子进程（唯一在用）；local = 历史值。默认值仍是 local，新行一律显式写 server。
    origin: Mapped[str] = mapped_column(String(16), default="local")
    # pending（已起录制）→ materialized（已生成用例）；uploaded / expired 是历史状态。
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 一次性回传 token 的 sha256（历史列，不再写入）
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    script: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 客户端自报的 playwright 版本（历史列，不再写入）。
    client_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 回传时的错误/告警原文（客户端脚本失败也会 POST 上来，便于用户自查）
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
