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
    # 曾有一列 `response_schema`（Text/JSON）：全链路只有列、没有写入方也没有读取方
    # ——导入器不填、编辑器没有这一页、执行与断言都不读。2026-08-08 的死代码清单
    # （docs/技术框架图谱.md B-3）把它记成"实现缺口"，但 §3.9 在 2026-08-16 重订职责
    # 之后并没有"响应结构"这个功能点，所以它是**没有需求背书的残留列**而非缺口。
    # 已从模型撤回（不再声明这个能力）；老库里那一列留着不动——nullable，SQLite 想删列
    # 得 batch_alter_table 重建整表，为一列没人读的字段冒改写外键的风险不值得。
    # 真要做"响应结构"（校验响应/生成文档），按新需求走 §3.9 + 新迁移，别复活这一列。
    # 接口资产的默认断言；被接口用例步骤引用时自动继承，步骤仍可追加专属断言。
    assertions: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
    # 响应提取器（§5.35），JSON 数组，每元素 {name, source, expr, scope}。
    # source ∈ body/raw/regex/header/cookie/status/elapsed，见 runner/api_runner.py::EXTRACT_SOURCES。
    # **唯一授权处**：2026-08-21 用户定夺「两个地方都有提取变量，系统很难判断去哪个」，
    # 因此用例侧（步骤级 / 用例级）一律不存提取器，提取只在接口资产上维护。
    # 代价（已知并接受）：同一接口在一条用例里被引用两次，两次提取到同一个变量名，后者覆盖前者；
    # 需要两个不同变量名就复制成两个接口资产。
    extractors: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 数组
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
    # 定位方式: xpath / css / id / name / text / placeholder / role / label / test_id /
    # title / alt / playwright（完整选择器串，可含 " >> " 链式）。
    # 各类型如何转成 Playwright 选择器见 runner/ui_runner.py::_build_locator。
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
    # 来源：manual = 人写的前置脚本；recording = UI 录制落下的 codegen 产物。
    # 两者同居一张表但用途不交：前置条件面板要的是前者，后者只是录制回放的
    # 正文存档。没这一列时脚本库列表把录制产物一并摆出来，真正能引用的
    # 那几条反而被淡化。默认 manual：旧行与新建脚本行为不变。
    source: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")


class ApiFixture(IDMixin, TimestampMixin, Base):
    """接口夹具（§5.39）：pytest `conftest.py` 那种**共享 + 隐式生效 + 按作用域只跑一次**的前后置。

    与既有三层前后置的分工（三者并存，各管一段）：
    - ``TestCase.pre_*`` / ``post_*``：单条用例自己的 setup/teardown，每个用例各写一份。
    - ``Api.pre_script``：接口资产自带 setup，该接口**每次被步骤引用**都跑一次。
    - ``TestScript``：脚本模板库，引用即拷贝，拷完与模板脱钩。
    夹具补的是这三层都没有的那两件事：装载后不用在用例里显式引用（autouse），
    且按作用域只跑一次并自动收尾（teardown 倒序）。

    **为什么是独立表、不是 Api 上加一个 is_fixture 标记**：接口是资产（§3.9），夹具是执行
    编排。同一个接口完全可能既被夹具当 setup 用、又被普通用例当步骤引用；加标记会让这两种
    身份共用一行、互相污染，而"这次到底按哪种身份跑"只存在于代码里、界面上看不见——同
    §5.35 摘掉用例级提取器的那个理由。

    setup 体二选一（``setup_kind``）、teardown 体三选一（``teardown_kind``），
    执行时全部复用现成能力，见 ``app/runner/fixtures.py``。
    """
    __tablename__ = "api_fixtures"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 作用域：session=整次执行只跑一次；case=每个**执行项**跑一次（参数化 N 行就是 N 次）。
    # 刻意只有这两档：一次执行恰好对应一个套件，再分 module/class 是假分层（§5.23 的教训）。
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
    # 生效范围：project=该项目任何一次执行都装载；suite=只在 suite_ids 里那些套件的执行里装载。
    # 这是 Phase 1 唯一的豁免出口（配合 enabled）——不做逐用例 opt-out。
    apply_to: Mapped[str] = mapped_column(String(16), default="project")
    suite_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON int 数组
    # setup 按 order_no 正序；teardown 一律倒序（LIFO，conftest 语义）
    order_no: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[int] = mapped_column(Integer, default=1)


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
    # 提取器**刻意不在这里**：见 Api.extractors 的注记（§5.35 单源）。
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
    """一次浏览器录制会话。**本机录制**（origin="local"）必须落库，服务端录制顺带登记。

    为什么非落库不可：服务端录制的会话状态可以靠 `browser_recorder._recordings`
    这个进程内字典 + `process.poll()` 推断，本机录制根本没有服务端进程可 poll ——
    浏览器在用户自己电脑上，服务端在「签发会话」和「收到脚本」之间完全不知道进展。
    而且本机录制的时间跨度远大于服务端录制（用户慢慢点几分钟到几十分钟），期间
    后端很可能重启一次（dev 的 --reload、生产的滚更），内存态一丢用户白录。

    id 是 uuid hex 字符串而不是自增整数：与 `browser_recorder.Recording.id` 同形，
    前端那三个端点的路径参数（`/recordings/{id}`）两种来源共用一套，不用分流。

    token_hash 只存 sha256：一次性 token 明文只在创建时回一次。它的作用是让客户端
    脚本不用内嵌用户的长期 JWT，**不是**免鉴权——upload 端点仍然要校验登录用户与
    项目权限（脚本回传后会被 `ui_runner` 当 pytest 源码执行，权限口径必须与"用户手写
    前置脚本"一致）。
    """
    __tablename__ = "recording_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(128), default="录制 UI 用例")
    url: Mapped[str] = mapped_column(String(2048), default="")
    # local = 用户本机浏览器录、脚本回传；server = 服务端 codegen 子进程（noVNC 那条路）
    origin: Mapped[str] = mapped_column(String(16), default="local")
    # pending（等回传）→ uploaded（脚本已收到）→ materialized（已生成用例）；过期为 expired
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    script: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 客户端自报的 playwright 版本。录制端与服务端版本不一致时 codegen 可能产出
    # codegen_parser 没覆盖的 API 形态，出问题时这一列是第一手线索。
    client_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 回传时的错误/告警原文（客户端脚本失败也会 POST 上来，便于用户自查）
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
