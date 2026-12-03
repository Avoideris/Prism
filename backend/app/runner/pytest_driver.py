"""pytest 驱动层：让 pytest 真正成为用例执行引擎。

需求文档指定技术栈为 pytest，但此前 pytest 只在 requirements 里，执行完全由
自研 runner 直跑。本模块把 pytest 抬回执行主链路：

- 每条平台用例 = 一个 pytest 测试项（parametrize 生成，保持配置顺序）。
- 通过/失败/跳过用 pytest 原生语义表达（assert / pytest.fail / pytest.skip），
  因此装了 allure-pytest 就能直接产出官方 allure 结果，无需另写一套映射；
  同理装了 pytest-xhtml 就能在执行期直接落一份 HTML 报告（§3.14）。
- 变量在同一 session 内跨用例传递（共享一个 ApiCaseRunner）。
- 套件失败策略 on_failure=stop 由 session 标志实现：前序失败后，剩余用例
  以 skipped 记账并标注中止原因，而不是伪装通过。

pytest 不可用时（极端环境）自动降级为直接调用 runner，结果结构完全一致。

执行侧数据经模块级 session 传入（非环境变量/临时文件）：pytest.main 在本进程
内运行，直接传对象既省序列化又能保留回调。DB 访问一律在进入本层之前完成，
因此本层是纯同步、无 I/O 依赖的，可安全放进线程池。
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from app.runner.api_runner import ApiCaseRunner
from app.runner.ui_runner import run_ui_case

# 当前执行会话（pytest 收集期由 test_atp_cases.py 读取）
_CURRENT: "ExecSession | None" = None
# pytest.main 是进程级单例（收集期靠 _CURRENT 传参），并发执行必须串行化，
# 否则两次执行会互相读到对方的用例列表。锁只护 pytest 路径；等锁期间不占
# 事件循环（本模块整体在线程池中运行）。
_PYTEST_LOCK = threading.Lock()


# 用例级脚本的执行体白名单**不在这里定义**了：唯一权威来源是
# `app.runner.precondition.PRE_LANGS`（§1.5）。当年这里有一份 `_CASE_PRE_LANGS`
# 副本，接口级与压测两条路各有一份隐含口径，结果 2026-08-26 只修了用例级这条——
# 「未知语言必须留痕」的毛病在三个调用点里只治好了一个。别再往这里加第二份语言表。


def _run_case_precondition(session: "ExecSession", case_dict: dict) -> None:
    """用例级前置脚本执行（API 与 UI 共用，与 :func:`run_postcondition` 对称）。

    修真 2026-08-26：这条原本只挂在 ``ApiCaseRunner.run()`` 内（line 114），
    UI 用例走 ``run_ui_case`` 那条分支压根不进来 —— UI 编辑页写了
    ``set_var('tok', ...)`` 落库后被静默丢弃，UI 步骤里的 ``${tok}`` 永远渲染
    成字面量。现在迁到这里一处覆盖两条路径，与后置共用同一个钩子保持对称。

    失败语义：用例级前置失败 → 整例 error（接口级前置失败只让单步 error，
    走的是 ``ApiCaseRunner._run_api_precondition`` 那条路，与本函数无关）。
    skipped 形态（quickjs 未装 / 未知语言）写入 ``case_dict["_pre_skipped"]``，
    由 ``exec_case`` 末尾统一转写到 ``res["pre_skipped"]``，让报告能看见。

    变量并回 ``session.runner.variables``：APIRunner 与 UI Runner 都从这一份
    取参（见 ``_exec_case_inner`` UI 分支）。session 是 ``ExecSession``，
    ``runner`` 通常存在并指向同一份 dict；拿不到 runner 时退回 ``session.variables``。
    """
    pre = (case_dict.get("pre_script") or "").strip()
    if not pre:
        return
    from app.runner.precondition import is_js, run_pre_js, run_pre_python, unknown_language_note

    lang = (case_dict.get("pre_language") or "python").lower()
    target = session.runner.variables if session.runner else session.variables

    if lang == "python":
        res = run_pre_python(pre, dict(target))
    elif is_js(lang):
        res = run_pre_js(pre, dict(target))
    else:
        # 修真前是 ``return  # 未知语言，跳过``。静默删的话就是"脚本写在那里、用例
        # 通过了、脚本没生效"，本轮修真必须以 skipped 形态说出来让前端能渲染。
        # 前端下拉只暴露 python/javascript，所以这条主要命中"从脚本库粘内容时
        # 把 ts/node 一并粘过来"这个口子。话术来自 precondition.unknown_language_note
        # ——接口级与压测两条路共用同一份，别再在本地拼字符串。
        case_dict["_pre_skipped"] = unknown_language_note(lang)
        return

    if res.get("skipped"):
        # 环境缺件（典型是没装 quickjs）：诚实记 skipped 并继续，不谎报 failed
        case_dict["_pre_skipped"] = res.get("error", "前置脚本被跳过")
        return
    if not res.get("ok"):
        raise RuntimeError(f"前置条件执行失败: {res.get('error')}")
    new_vars = res.get("variables") or {}
    if isinstance(new_vars, dict) and new_vars:
        target.update(new_vars)


@dataclass
class ExecItem:
    """一个**执行项** = pytest 的一个测试项。

    参数化把「一条用例」摊成「N 个执行项」：每项自带已物化的用例 dict
    （含 param_values / param_index / 带行标签的 name），以及要编译成 pytest mark
    的两个理由字段。非参数化用例就是一项，两个理由都为空。

    :param case: 已物化的用例 dict，直接喂给 exec_case_with_refs
    :param pytest_id: pytest 测试项 id（终端与 allure 里看到的那个方括号内容）
    :param skip_reason: 非空 → pytest.mark.skip，该项不执行
    :param xfail_reason: 非空 → pytest.mark.xfail(strict=False)，失败不计失败
    :param dataset: 数据集名（结果展示与排查用）
    :param row_label: 数据行标签
    :param last_result: 本项**最近一次**的执行结果 dict。测试体执行完就地回填，
        供 HTML 报告的明细附件回查（见 `_make_xhtml_extras_plugin`）。挂在这里
        而不是 pytest 的 stash 上：stash 的 key 要有个双方都能 import 的落点，
        而本模块顶层刻意不 import pytest；而 ExecItem 与测试项本来就是 1:1，
        插件侧已有 nodeid → ExecItem 的映射，顺着现成的路走最短。
    """

    case: dict
    pytest_id: str = ""
    skip_reason: str = ""
    xfail_reason: str = ""
    dataset: str = ""
    row_label: str = ""
    last_result: dict | None = None


@dataclass
class ExecSession:
    """一次执行的全部输入与产出，pytest 测试项通过 current_session() 取用。"""

    cases: list[dict]
    case_map: dict[int, dict]
    base_url: str = ""
    # 环境级默认请求头（§3.6）：透传给 runner，作为每个请求的最低优先级头层
    env_headers: dict[str, str] = field(default_factory=dict)
    variables: dict[str, Any] = field(default_factory=dict)
    elements: dict[int, dict] = field(default_factory=dict)
    on_failure: str = "continue"
    # db_conn_id -> 解密后的 SQLAlchemy 连接串；db 类型断言据此连被测库跑 SQL
    db_urls: dict[int, str] = field(default_factory=dict)
    # api_id -> 接口定义模板；api_steps 步骤据此组装请求（method/path/headers/params/body）
    apis: dict[int, dict] = field(default_factory=dict)
    # 接口夹具（§5.39）：conftest 式共享前后置的纯数据，由 exec_engine.load_fixtures 装载。
    # scope=session 的在 run_session 顶部跑（三条引擎路都在它下面），scope=case 的在
    # exec_item 里跑（三条路唯一公共入口）。执行体见 runner/fixtures.py。
    fixtures: list[dict] = field(default_factory=list)
    # 进度回调：执行侧传入线程安全的发布函数（见 exec_engine）
    progress: Callable[[dict], None] | None = None
    # API 用例可并发执行；跨用例变量传递时应保持 1（默认），并发模式每个 worker 使用变量快照。
    workers: int = 1
    # UI 用例的浏览器选型（§定时任务）。默认 headless=True / channel=None 即 Playwright 自带内核，
    # 与本参数存在之前的硬编码行为完全一致——所以只传 cases 的旧调用点一行都不用改。
    headless: bool = True
    browser_channel: str | None = None
    # 真正要跑的执行项（参数化后一行数据一项）。留空则由 cases 一对一派生，
    # 因此「不参数化」的调用方（含既有测试）只传 cases 即可。
    items: list[ExecItem] = field(default_factory=list)

    # —— 产出 ——
    results: list[dict] = field(default_factory=list)
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    aborted: bool = False  # on_failure=stop 已触发
    # 会话档夹具的执行提示（哪个夹具挂了、teardown 出了什么）。会话档 teardown 跑在
    # 所有用例之后，落不进任何一条 res；notes 是它在**执行记录弹窗**上的可见通道，
    # exec_engine.run_plan 跑完并回 plan.notes。
    fixture_notes: list[str] = field(default_factory=list)
    # 会话档夹具的**结构化**执行记录（setup + teardown，`fixtures._rec` 的形态）。
    # 为什么不能只留上面那份 notes：`fixture_notes()` 刻意只报 warn/error/skipped，
    # 全 ok 时一条都不出——于是"夹具跑成功了"这件事在报告里没有任何痕迹（§5.43 报障）。
    # 报告页也拿不到 notes（它只吃 results），所以报告要的是这份原始记录。
    # **只放会话档**：用例档的记录走 `res["fixtures"]`，两处都放就是同一件事两个源（§5.35）。
    session_fixture_records: list[dict] = field(default_factory=list)

    runner: ApiCaseRunner | None = None

    def __post_init__(self) -> None:
        if self.runner is None:
            self.runner = ApiCaseRunner(
                base_url=self.base_url, variables=self.variables, db_urls=self.db_urls,
                apis=self.apis, env_headers=self.env_headers,
            )
        if not self.items:
            self.items = [ExecItem(case=c) for c in self.cases]

    def record(self, res: dict) -> None:
        """登记一条用例结果并推进度。"""
        self.results.append(res)
        status = res.get("status")
        if status == "passed":
            self.passed += 1
        elif status == "skipped":
            # skipped 不计入 failed：未装 Playwright / QuickJS 等诚实降级，
            # 也包含 on_failure=stop 中止的剩余用例、未启用与预期失败的数据行。
            self.skipped += 1
        else:
            self.failed += 1
        if self.progress:
            self.progress(
                {
                    "event": "step",
                    "index": len(self.results),
                    # 总数按执行项算：一条用例参数化成 N 行就是 N 项
                    "total": len(self.items),
                    "passed": self.passed,
                    "failed": self.failed,
                    "skipped": self.skipped,
                    "case": res,
                }
            )


def current_session() -> ExecSession | None:
    """供 test_atp_cases.py 在收集期读取当前会话。"""
    return _CURRENT


def case_label(case: dict) -> str:
    """用例的短标签：``用例名#ID``。

    进 pytest 测试项 id（终端与 allure 里看到的那个方括号内容），因此
    exec_engine 拼 ExecItem.pytest_id 与 test_atp_cases 的兜底 id 必须共用它，
    否则同一次执行里两种 id 形态混着出现。
    """
    name = str(case.get("name") or "未命名").replace("\n", " ")[:60]
    return f"{name}#{case.get('id')}"


# ==================== 单用例执行（pytest 与降级路径共用）====================
def exec_case_with_refs(
    session: ExecSession, case_dict: dict, visited: set[int] | None = None
) -> dict:
    """执行单用例：先递归跑前置引用用例继承其变量，再跑自身。

    visited 在入口无条件登记自身 ID，因此 A→B→A 这类互引不会无限递归
    （旧实现只在进入 ref 分支时登记，互引仍会爆栈）。
    """
    if visited is None:
        visited = set()
    cid = case_dict.get("id")
    if isinstance(cid, int):
        visited.add(cid)

    ref_id = case_dict.get("pre_ref_case_id")
    if ref_id and ref_id not in visited:
        ref_case = session.case_map.get(ref_id)
        if ref_case is not None:
            try:
                exec_case_with_refs(session, ref_case, visited)
            except Exception:  # noqa: BLE001
                # 引用用例失败不阻断主用例，其已提取的变量仍在 runner 内
                pass

    return exec_case(session, case_dict)


def exec_case(session: ExecSession, case_dict: dict) -> dict:
    """执行单个用例本体（按 case_type 分流 api / ui）。

    时序：
    1. **用例级前置**（修真 2026-08-26 之前只对 API 用例生效；修真后 API/UI 共用
       同一钩子）—— 见 :func:`_run_case_precondition`。失败抛 RuntimeError → 整例 error；
       skipped（未装 quickjs / 未知语言）写入 ``case_dict["_pre_skipped"]``。
    2. **用例本体**（api 走 ``session.runner.run``、ui 走 ``run_ui_case``）。
    3. **后置处理**（与前置对称，不改判用例主状态）。
    4. 把 skipped 标记转写到 ``res["pre_skipped"]``，报告层读取。
    """
    case_id = case_dict.get("id", 0)
    try:
        _run_case_precondition(session, case_dict)
        res = _exec_case_inner(session, case_dict)
    except Exception as exc:  # noqa: BLE001
        res = {
            "case_id": case_id,
            "name": case_dict.get("name", ""),
            "status": "error",
            "duration_ms": 0,
            "extracted": {},
            "case_type": case_dict.get("case_type", "api"),
            "steps": [],
            "error": str(exc),
        }
    # 前置脚本被跳过（quickjs 未装 / 未知语言）：透出提示，不改判用例状态
    if case_dict.get("_pre_skipped"):
        res["pre_skipped"] = case_dict["_pre_skipped"]
    # 后置处理（Teardown）：无论用例通过/失败/出错均触发，核心场景=清理数据库脏数据。
    # 后置异常不改变用例主状态，仅把结果附到 res["teardown"]（teardown_status: ok/warn/error）。
    run_postcondition(session, case_dict, res)
    secrets = [str(value) for value in (case_dict.get("_private_variables") or {}).values() if value]
    if not secrets:
        return res

    def redact(value):
        if isinstance(value, str):
            for secret in sorted(secrets, key=len, reverse=True):
                if secret == value or len(secret) >= 3:
                    value = value.replace(secret, "[已隐藏]")
            return value
        if isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    return redact(res)


def _exec_case_inner(session: ExecSession, case_dict: dict) -> dict:
    """按 case_type 分流执行用例本体，返回结果 dict（不含后置处理）。"""
    case_id = case_dict.get("id", 0)
    if (case_dict.get("case_type") or "api") == "ui":
        # UI 用例同样吃参数化数据：会话变量垫底，本行数据覆盖同名键。
        # 不传的话 UI 步骤里的 ${列名} 会被原样当字面量填进输入框。
        variables = dict(session.runner.variables if session.runner else session.variables)
        variables.update(case_dict.get("param_values") or {})
        variables.update(case_dict.get("_private_variables") or {})
        cr = run_ui_case(
            case_dict,
            session.elements,
            session.base_url,
            headless=session.headless,
            variables=variables,
            browser_channel=session.browser_channel,
        )
        return {
            "case_id": case_id,
            "name": cr.name,
            "status": cr.status,
            "duration_ms": cr.duration_ms,
            "extracted": {},
            "case_type": "ui",
            "steps": [
                {
                    "name": s.name,
                    "status": s.status,
                    "duration_ms": s.duration_ms,
                    "action": s.action,
                    "locator": s.locator,
                    "value": s.value,
                    "error": s.error,
                    "request": {},
                    "response": {},
                    "assertions": s.assertions,
                    "artifacts": s.artifacts,
                }
                for s in cr.steps
            ],
        }

    assert session.runner is not None
    cr = session.runner.run(case_dict)
    res = {
        "case_id": case_id,
        "name": cr.name,
        "status": cr.status,
        "duration_ms": cr.duration_ms,
        "extracted": cr.extracted,
        "case_type": "api",
        "steps": [
            {
                "name": s.name,
                "status": s.status,
                "duration_ms": s.duration_ms,
                "request": s.request,
                "response": s.response,
                "assertions": s.assertions,
                # 变量提取的逐条明细（§5.35）：含未命中的那些，报告要按行显示"提取到没有"。
                # 只透 cr.extracted（命中的汇总）的话，配错的表达式在报告里完全看不见。
                "extractions": s.extractions,
                "error": s.error,
            }
            for s in cr.steps
        ],
    }
    return res


def run_postcondition(session: ExecSession, case_dict: dict, res: dict) -> None:
    """后置处理（Teardown）。

    用例执行结束（通过/失败/出错均触发）后运行，核心场景=清理数据库脏数据。
    执行体由 ``post_language`` 决定：
    - ``sql``：``post_script`` 视为清理 SQL，按 ``post_db_conn_id`` 连目标库执行
      （支持多条以分号分隔，逐条执行并 commit；失败回滚该条但不影响其它条）。
      SQL 里的 ``${var}`` 会先被渲染——清理语句的典型写法就是
      ``DELETE FROM orders WHERE id = ${order_id}``。
    - ``python`` / ``js`` / ``javascript``：``post_script`` 视为代码，复用前置脚本沙箱
      （run_pre_python / run_pre_js），传入当前 runner 变量；skipped（如未装 quickjs）
      记 warn，执行失败记 error，均不改用例主状态。
    - 未知语言或空 ``post_script``：跳过，记 skipped。
    后置结果写入 ``res["teardown"]``：{status, durations_ms, message?}，
    状态取 ok / warn / error / skipped，绝不改为用例的 passed/failed。

    接口夹具（§5.39）的清理 SQL 也走这个函数（``runner/fixtures.py::_run_sql_body``），
    所以 SQL 分支的行为对"用例级后置"和"夹具级后置"是同一份，不会分叉。
    """
    script = (case_dict.get("post_script") or "").strip()
    lang = (case_dict.get("post_language") or "python").lower()
    td: dict[str, Any] = {"status": "skipped", "duration_ms": 0}
    if not script:
        res["teardown"] = td
        return
    # 语言表与话术的唯一来源（见 precondition.PRE_LANGS）。放在这里而不是分支内：
    # 未知语言那条分支也要用，而它进不到下面的 python/js 分支里。
    from app.runner.precondition import is_known_lang, unknown_language_note

    start = time.time()
    try:
        if lang == "sql":
            url = session.db_urls.get(case_dict.get("post_db_conn_id"))
            if not url:
                td = {"status": "warn", "duration_ms": 0, "message": "后置清理 SQL 未配置目标库连接"}
            else:
                from sqlalchemy import create_engine, text
                from sqlalchemy.pool import NullPool

                from app.runner.varsub import render_vars, unresolved_error

                # 清理 SQL 里的 ${var} 必须渲染：最典型的清理写法就是
                # `DELETE FROM orders WHERE id = ${order_id}`，不渲染等于把字面量
                # ${order_id} 送进数据库——现场只会看到一句晦涩的驱动语法错。
                # 渲染口径与请求侧共用 varsub 那一份，别在这里另写一遍替换。
                # 变量取 variables + temp_variables（与 runner._render 同口径）：
                # 参数化那一行的列值恰恰是清理时最需要的定位条件。
                variables: dict[str, Any] = {}
                if session.runner is not None:
                    variables = {**session.runner.variables, **session.runner.temp_variables}
                gate = unresolved_error(
                    {"清理 SQL": script}, variables, aborted="未执行清理 SQL"
                )
                if gate:
                    # 占位符没命中就不发：拼出来的语句要么语法错、要么 WHERE 匹配不到任何行，
                    # 两种都表现成"清理没生效"，真因（变量名写错）不在任何一条报文里。
                    # 确实要原样发的写 \${…} 转义（varsub 的唯一出口）。
                    td = {"status": "warn", "duration_ms": elapsed_ms(start), "message": gate}
                else:
                    # 先按分号拆**原文**再逐条渲染，不能反过来：变量值里带分号时
                    # 先渲染会把一条语句劈成两截残句。
                    stmts = [
                        rendered
                        for rendered in (
                            (render_vars(s.strip(), variables) or "").strip()
                            for s in script.split(";")
                        )
                        if rendered
                    ]
                    executed = 0
                    msgs: list[str] = []
                    # 连接超时参数按方言给：sqlite3 / oracledb 不收 connect_timeout，
                    # 硬塞会让 connect 直接 TypeError（症状是"清理从来没生效"）。
                    from app.services.dbconn import sql_connect_args

                    engine = create_engine(
                        url, poolclass=NullPool, connect_args=sql_connect_args(url)
                    )
                    try:
                        with engine.begin() as conn:
                            for stmt in stmts:
                                try:
                                    conn.execute(text(stmt))
                                    executed += 1
                                except Exception as e:  # noqa: BLE001
                                    msgs.append(f"语句失败: {e}")
                    finally:
                        engine.dispose()
                    if msgs:
                        td = {
                            "status": "warn",
                            "duration_ms": elapsed_ms(start),
                            "message": f"执行 {executed}/{len(stmts)} 条；部分失败：{' | '.join(msgs)}",
                        }
                    else:
                        td = {
                            "status": "ok",
                            "duration_ms": elapsed_ms(start),
                            "message": f"已执行 {executed} 条清理 SQL",
                        }
        elif is_known_lang(lang):
            from app.runner.precondition import run_pre_js, run_pre_python

            variables = session.runner.variables if session.runner else {}
            if lang == "python":
                r = run_pre_python(script, variables)
            else:
                r = run_pre_js(script, variables)
            if r.get("skipped"):
                td = {"status": "warn", "duration_ms": elapsed_ms(start), "message": str(r.get("error", "后置脚本被跳过"))}
            elif r.get("ok"):
                td = {"status": "ok", "duration_ms": elapsed_ms(start), "message": "后置脚本执行完成"}
            else:
                td = {"status": "error", "duration_ms": elapsed_ms(start), "message": f"后置脚本执行失败: {r.get('error')}"}
        else:
            # 与前置同口径（`unknown_language_note`）：未知语言是「跳过」而不是
            # 「成功」也不是「失败」，但必须带话术说出来，否则清理没跑这件事
            # 在报告里一片空白。原来这里只写 `未知后置语言: {lang}`，措辞与前置
            # 不一致、也没列支持的语言，改脚本的人拿不到可操作信息。
            td = {
                "status": "skipped",
                "duration_ms": 0,
                "message": unknown_language_note(lang, "后置"),
            }
    except Exception as exc:  # noqa: BLE001  后置任何异常都不应改判用例主状态
        td = {"status": "error", "duration_ms": elapsed_ms(start), "message": f"后置处理异常: {exc}"}
    res["teardown"] = td


def aborted_result(
    case_dict: dict, reason: str | None = None, status: str = "skipped"
) -> dict:
    """没真跑起来的执行项的占位结果。

    默认形态 = on_failure=stop 触发后的剩余用例（skipped）。会话档夹具 setup 失败时
    复用同一个构造器、只换 reason/status（``error``）——另造一种"结果字典"形态的话，
    报告渲染、日志渲染、前端结果弹窗三处都要各自认一遍。
    """
    return {
        "case_id": case_dict.get("id", 0),
        "name": case_dict.get("name", ""),
        "status": status,
        "duration_ms": 0,
        "extracted": {},
        "case_type": case_dict.get("case_type", "api"),
        "steps": [],
        "error": reason or "套件失败策略 on_failure=stop：前序用例失败，已中止执行",
    }


def skipped_item_result(item: ExecItem) -> dict:
    """被 skip mark 挡下的执行项的占位结果（数据行未启用 / 数据集无可用行）。

    mark.skip 的测试项根本不进测试体，session.record() 不会被调用，
    结果条数就会少于 total。因此这条占位结果由 test_atp_cases 的
    pytest_runtest_logreport 钩子补记（降级直跑路径则就地补记）。
    """
    return {
        "case_id": item.case.get("id", 0),
        "name": item.case.get("name", ""),
        "status": "skipped",
        "duration_ms": 0,
        "extracted": {},
        "case_type": item.case.get("case_type", "api"),
        "steps": [],
        "error": item.skip_reason or "该执行项被跳过",
    }


def apply_xfail(item: ExecItem, res: dict) -> dict:
    """按 pytest xfail 语义修正「预期失败」数据行的记账。

    xfail 的行**照常执行**：pytest 侧失败记 xfailed（退出码仍是 0），但平台侧
    record() 会把它 +1 到 failed 让整条执行记录报红——两边账目就打起来了。
    这里统一口径：
    - 实际失败 → 改记 skipped，error 写明是预期失败，且不触发 on_failure=stop。
    - 实际通过 → 保留 passed，另置 param_xpass 提示该行可能已修复（XPASS）。
    """
    if not item.xfail_reason:
        return res
    status = res.get("status")
    if status in ("failed", "error"):
        detail = str(res.get("error") or _first_step_error_text(res) or "").strip()
        res["status"] = "skipped"
        res["param_xfail"] = True
        res["error"] = (
            f"预期失败（xfail）：{item.xfail_reason}；实际失败，按 pytest 语义不计失败"
            + (f"（{detail}）" if detail else "")
        )
    elif status == "passed":
        res["param_xpass"] = True
        res["param_note"] = (
            f"标了「预期失败」却实际通过（XPASS）：{item.xfail_reason}——"
            "如缺陷已修复，请取消该行的预期失败标记"
        )
    return res


def _first_step_error_text(res: dict) -> str:
    for step in res.get("steps") or []:
        if step.get("error"):
            return str(step["error"])
        for assertion in step.get("assertions") or []:
            if assertion.get("status") == "failed":
                return (
                    f"断言失败[{assertion.get('type')}]："
                    f"期望 {assertion.get('expected')!r}，实际 {assertion.get('actual')!r}"
                )
    return ""


def exec_item(session: ExecSession, item: ExecItem) -> dict:
    """执行一个执行项并按 xfail 语义修正记账（不 record，由调用方决定登记时机）。

    这里是三条引擎路（真 pytest / 降级直跑 / 并发线程池）唯一的公共入口，所以
    **用例档接口夹具**（§5.39）挂在这一层：一处覆盖三条路。会话档挂在 run_session。

    用例档 setup 失败只让该项 error，其余执行项照跑——与接口级前置失败只影响那一步
    是同一套语义。teardown 无论如何都跑（LIFO），且绝不改本项状态。
    """
    from app.runner.fixtures import run_fixtures_setup, run_fixtures_teardown

    ok, records, entered = run_fixtures_setup(session, "case", item)
    try:
        if ok:
            res = apply_xfail(item, exec_case_with_refs(session, item.case))
        else:
            failed = [r for r in records if r.get("status") == "error"]
            detail = failed[-1] if failed else {}
            res = aborted_result(
                item.case,
                reason=(
                    f"用例级接口夹具「{detail.get('name')}」前置失败，本用例未执行："
                    f"{detail.get('message') or '无说明'}"
                ),
                status="error",
            )
    finally:
        records.extend(run_fixtures_teardown(session, entered))
    if records:
        res["fixtures"] = records
    return res


# ==================== pytest 入口 ====================
def pytest_available() -> bool:
    try:
        import pytest  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def _allure_pytest_available() -> bool:
    try:
        import allure_pytest  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def _xhtml_available() -> bool:
    """pytest-xhtml 是否可用（§3.14 的 HTML 报告靠它在执行期直接产出）。

    与 `_allure_pytest_available` 同一套探测式规矩：没装就一个参数都不加、
    也不假装有报告——报告链接在页面上不出现，胜过给一个打不开的链接。
    """
    try:
        import pytest_xhtml  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


class _MarkBookkeepingPlugin:
    """给被 skip mark 挡下的测试项补记结果的 pytest 插件。

    为什么必须是插件、不能写在 test_atp_cases.py 里：pytest 只对测试模块里的
    ``pytest_generate_tests`` 做特例调用（call_extra），其余钩子写在测试模块里
    根本不会被触发——那就成了死代码，而进度条会永远差着被 skip 的那几行。
    """

    def __init__(self, session: "ExecSession") -> None:
        self.session = session
        self.items_by_nodeid: dict[str, ExecItem] = {}

    def pytest_collection_modifyitems(self, items) -> None:
        """建 nodeid → ExecItem 映射，供下面的补记钩子回查。"""
        for test in items:
            params = getattr(getattr(test, "callspec", None), "params", None) or {}
            obj = params.get("item")
            if isinstance(obj, ExecItem):
                self.items_by_nodeid[test.nodeid] = obj

    def pytest_runtest_logreport(self, report) -> None:
        """setup 阶段被跳过 = 撞上了 skip mark，测试体一行没跑，就地补记结果。

        只认 setup 阶段：xfail 的行是在 call 阶段以 skipped 形态上报的，
        它已经在测试体里 record 过，这里再记一次就会重复。
        """
        if report.when != "setup" or not report.skipped:
            return
        item = self.items_by_nodeid.get(report.nodeid)
        if item is None or not item.skip_reason:
            return
        self.session.record(skipped_item_result(item))


def _make_xhtml_title_plugin(title: str):
    """造一个只干「把 HTML 报告标题改掉」这一件事的插件。

    为什么是工厂而不是模块级类：`@pytest.hookimpl` 需要 import pytest，而本模块
    刻意不在顶层 import（没装 pytest 时要能降级直跑，见模块头）。这里在已经
    `import pytest` 之后的调用点才建类。

    `optionalhook=True` 是**硬要求**：`pytest_xhtml_report_title` 的 hookspec 由
    pytest-xhtml 的 `pytest_addhooks` 注册，插件没装（或被 `-p no:html` 关掉）时
    这个 hookspec 根本不存在，pluggy 会在 check_pending 阶段直接抛
    `PluginValidationError: unknown hook`——那会让整次执行起不来。
    """
    import pytest

    class _XhtmlTitlePlugin:
        @pytest.hookimpl(optionalhook=True)
        def pytest_xhtml_report_title(self, report) -> None:
            report.title = title

    return _XhtmlTitlePlugin()


def _make_xhtml_extras_plugin():
    """造一个只干「把用例明细挂成 HTML 报告附件」这一件事的插件。

    报告里之前只有「这条过了没过」，因为平台与 pytest 之间只传三句话
    （return / skip(reason) / fail(一行原因)）——步骤、URL、请求头、响应、断言、
    提取变量、截图全在平台自己的 results 里，一个字都没递过去。这个插件就是那座桥：
    从 ExecItem.last_result 取回结果，渲染成附件挂到 report.extras 上，
    并把同一份数据的纯文本版挂到 report.sections 上（报告里那块 log 面板）。

    为什么是工厂而不是模块级类：同 `_make_xhtml_title_plugin`——`@pytest.hookimpl`
    需要 import pytest，而本模块顶层刻意不 import（没装 pytest 时要能降级直跑）。

    为什么必须是 hookwrapper 而不是 `pytest_runtest_logreport`：report 对象是
    `pytest_runtest_makereport` 的**返回值**，非 wrapper 的实现根本拿不到它；改在
    logreport 阶段挂 extras 则要赌自己的钩子排在 pytest-xhtml 前面（pluggy 是
    LIFO 注册序），赌输了报告里一个附件都没有——这种赌注不下。
    """
    import pytest

    from app.services.report_detail import build_pytest_extras, render_case_log

    class _XhtmlExtrasPlugin:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            outcome = yield
            if call.when != "call":
                return
            params = getattr(getattr(item, "callspec", None), "params", None) or {}
            res = getattr(params.get("item"), "last_result", None)
            if not isinstance(res, dict):
                return
            report = outcome.get_result()
            try:
                extras = list(getattr(report, "extras", None) or [])
                report.extras = extras + build_pytest_extras(res)
                # 报告里那块 log 面板此前永远是 "No log output captured."：平台的执行
                # 不经 print/logging（步骤都在自研 runner 里跑），pytest 一个字都没捕到；
                # 而且驱动刻意用 --capture=sys + log_level=WARNING 把后端服务自己的
                # SQL 噪音挡在报告外（见 run_session 里那段），就更没东西掉进面板。
                # 所以日志由平台自己递：pytest-xhtml 的 _process_logs 会把
                # report.sections 逐条拼成那块面板，这是它支持的正门。
                report.sections.append(("执行日志", render_case_log(res)))
            except Exception:  # noqa: BLE001
                # 明细渲染/截图读盘出岔子绝不能连带把这条用例的报告条目弄没：
                # 报告是执行的附属产物，宁可少一块明细，不可少一条执行结果。
                pass

    return _XhtmlExtrasPlugin()


def run_session(
    session: ExecSession,
    allure_dir: str | None = None,
    html_report: str | None = None,
    report_title: str | None = None,
) -> dict:
    """执行一个会话：先跑会话档接口夹具，再把用例交给引擎，最后倒序收尾夹具。

    :param allure_dir: allure-pytest 原生结果目录（装了 allure-pytest 才用）
    :param html_report: pytest-xhtml 的 HTML 报告落地路径，**必须是绝对路径**
        （插件内部是 `Path.cwd() / path`，相对路径会跟着进程 CWD 漂）
    :param report_title: HTML 报告标题；不给则是文件名（pytest-xhtml 的默认值）
    :return: {"engine": "pytest"|"direct"|..., "exit_code": int|None,
              "allure_dir": str|None, "html_report": str|None}

    会话档夹具（§5.39）挂在这一层而不是引擎里面：真 pytest / 降级直跑 / 并发线程池
    三条路全都在 `_run_engine` 下面，挂这里一处覆盖三条。setup 失败时**一个用例请求
    都不发**——夹具准备的正是用例的前提（登录态、基础数据），硬跑只会产生一批
    误导性的断言失败，把真因埋在 N 条"401 Unauthorized"下面。
    """
    from app.runner.fixtures import fixture_notes, run_fixtures_setup, run_fixtures_teardown

    if not session.items:
        return {"engine": "none", "exit_code": 0, "allure_dir": None, "html_report": None}

    ok, records, entered = run_fixtures_setup(session, "session")
    session.fixture_notes.extend(fixture_notes(records, prefix="会话级"))
    # 原始记录另存一份给报告用（notes 是压成字符串的、且全 ok 时为空）。三条引擎路
    # 与 abort 路都会经过这里，所以报告拿到的是同一份，不会按路径漂。
    session.session_fixture_records.extend(records)

    def _teardown() -> None:
        td = run_fixtures_teardown(session, entered)
        session.fixture_notes.extend(fixture_notes(td, prefix="会话级"))
        session.session_fixture_records.extend(td)

    if not ok:
        failed = [r for r in records if r.get("status") == "error"]
        detail = failed[-1] if failed else {}
        reason = (
            f"会话级接口夹具「{detail.get('name')}」前置失败，本次执行未发出任何用例请求："
            f"{detail.get('message') or '无说明'}"
        )
        for item in session.items:
            session.record(aborted_result(item.case, reason=reason, status="error"))
        _teardown()
        # engine 如实报"卡在夹具上"，别报 pytest——这次压根没进引擎。
        # html_report 为 None，exec_engine 那边会改画平台自绘的兜底页。
        return {
            "engine": "fixture-aborted",
            "exit_code": None,
            "allure_dir": None,
            "html_report": None,
        }

    try:
        return _run_engine(session, allure_dir, html_report, report_title)
    finally:
        # 用例挂了、引擎自己炸了、on_failure=stop 中止——收尾一律要跑，
        # 否则夹具建的数据会留在被测库里，下一次执行撞上唯一键才发现。
        _teardown()


def _run_engine(
    session: ExecSession,
    allure_dir: str | None = None,
    html_report: str | None = None,
    report_title: str | None = None,
) -> dict:
    """按可用性把执行项交给三条引擎路之一。返回值形态见 :func:`run_session`。

    ``html_report`` 只在真走 pytest 且装了 pytest-xhtml 时才有值。它是**执行期**
    插件——报告只能在 pytest 跑的时候产出，事后拿 results 补不出来，所以并发/
    降级路径一律回 None，由 exec_engine 那边改用平台自绘的兜底页，不在这里假装。
    """
    global _CURRENT

    if session.workers > 1:
        _run_parallel(session)
        return {
            "engine": "pytest-compatible-threaded",
            "exit_code": 0,
            "allure_dir": None,
            "html_report": None,
        }

    if not pytest_available():
        _run_direct(session)
        return {"engine": "direct", "exit_code": None, "allure_dir": None, "html_report": None}

    import pytest

    test_file = os.path.join(os.path.dirname(__file__), "test_atp_cases.py")
    args = [
        test_file,
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        # 平台自身的 pytest 配置/插件不应影响用例执行
        "-p",
        "no:randomly",
        "--rootdir",
        os.path.dirname(__file__),
        # 别让 pytest 把测试项 id 里的中文转义成 \uXXXX 码点序列。平台的用例名基本
        # 都是中文，默认转义下「登录冒烟#1」在报告里就是四个 \u 转义拼起来的天书——
        # HTML 报告最核心的用途（一眼看出哪条用例挂了）当场作废，allure 与终端同理。
        # ini 名里那句 forfeit_all_rights 指的是转义本来在防的编码事故：往
        # 非 UTF-8 终端打中文会 UnicodeEncodeError。pytest 自己的 TerminalWriter
        # 有兜底（`_io/terminalwriter.py::write_raw` 捕获后退回 ASCII 转义），
        # 本机 PYTHONIOENCODING=gbk 实测不崩，所以这里放心关掉。
        "-o",
        "disable_test_id_escaping_and_forfeit_all_rights_to_community_support=True",
        # 下面两条是同一件事的两半：别让**后端服务自己的输出**灌进用例的报告。
        # pytest 是在 API 服务进程内跑的（in-process 驱动），默认的 fd 级捕获会把整个
        # 进程的 stdout 都收走——dev 下 DEBUG=true → SQLAlchemy echo=True，实测一条用例
        # 的 log 面板里躺着 38,849 个字符的 SQL（188 处 sqlalchemy.engine），报告最核心的
        # 用途（一眼看出哪步挂了）被埋掉。实测两个通道各走各的，所以两条都要：
        #   --capture=sys      SQLAlchemy 的 StreamHandler 在建 engine 时就抓住了当时的
        #                      sys.stdout（模块导入期，远早于本次执行），sys 级捕获只换
        #                      sys.stdout 这个名字、不动 fd，那个旧引用于是写去真正的
        #                      控制台而不是报告；用例自己的 print() 仍照常进报告。
        "--capture=sys",
        #   -o log_level=WARNING  同一批 SQL 还会作为 INFO 日志 propagate 到 root，
        #                      被 pytest 的日志捕获收进「Captured log」段。抬到 WARNING
        #                      就滤掉了，真正的告警/错误照留。pytest 只会把 root 级别往
        #                      更啰嗦的方向调（min(orig, level)），不会反过来压住服务自己的日志。
        "-o",
        "log_level=WARNING",
    ]
    used_allure = None
    if allure_dir and _allure_pytest_available():
        args += ["--alluredir", allure_dir]
        used_allure = allure_dir

    plugins: list[Any] = [_MarkBookkeepingPlugin(session)]
    used_html = None
    if html_report and _xhtml_available():
        # --self-contained-html：CSS/JS 全内联成一个文件。非自包含模式会在旁边写
        # 一个 assets/ 目录，多一层目录既不好挂静态也不好整条删。
        args += ["--html", html_report, "--self-contained-html"]
        used_html = html_report
        # 用例明细（步骤/请求/响应/断言/提取变量/截图）作为附件挂进报告。
        # 只在真要出 HTML 报告时才注册：没有报告就没有消费者，白渲染一堆 HTML。
        plugins.append(_make_xhtml_extras_plugin())
        if report_title:
            plugins.append(_make_xhtml_title_plugin(report_title))

    with _PYTEST_LOCK:
        _CURRENT = session
        try:
            exit_code = pytest.main(args, plugins=plugins)
        except Exception:  # noqa: BLE001
            # 已有结果时不能整批重跑，也不能让未执行项从总数里消失。
            if not session.results:
                _run_direct(session)
                return {
                    "engine": "direct",
                    "exit_code": None,
                    "allure_dir": None,
                    "html_report": None,
                }

            remaining = {}
            for result in session.results:
                key = (result.get("case_id"), result.get("name"))
                remaining[key] = remaining.get(key, 0) + 1
            missing = False
            for item in session.items:
                case = item.case
                key = (case.get("id", 0), case.get("name", ""))
                if remaining.get(key, 0):
                    remaining[key] -= 1
                else:
                    missing = True
                    session.record(
                        aborted_result(
                            case,
                            reason="pytest 执行器异常中断，未执行项状态不确定",
                            status="error",
                        )
                    )
            if not missing:
                last = session.results[-1]
                previous = last.get("status")
                if previous == "passed":
                    session.passed -= 1
                elif previous == "skipped":
                    session.skipped -= 1
                else:
                    session.failed -= 1
                last["status"] = "error"
                last["error"] = "pytest 执行器在用例结束后异常中断"
                session.failed += 1
            return {
                "engine": "pytest-interrupted",
                "exit_code": 1,
                "allure_dir": None,
                "html_report": None,
            }
        finally:
            _CURRENT = None

    # pytest 收集失败（exit_code 2/3/4/5）且无任何结果 → 降级直跑
    if not session.results:
        _run_direct(session)
        return {
            "engine": "direct",
            "exit_code": int(exit_code),
            "allure_dir": None,
            "html_report": None,
        }

    # 报告文件没落地就别报路径：--html 给了也可能因插件内部异常写不出来，
    # 前端拿到一个 404 链接比拿到「没有报告」更难查。
    if used_html and not os.path.exists(used_html):
        used_html = None

    return {
        "engine": "pytest",
        "exit_code": int(exit_code),
        "allure_dir": used_allure,
        "html_report": used_html,
    }


def _run_direct(session: ExecSession) -> None:
    """降级路径：不经 pytest 直接顺序执行，语义与 pytest 路径保持一致。

    skip / xfail 两个 mark 在这里由手写分支等价实现——没装 pytest 时数据行的
    「不启用」「预期失败」不能悄悄失效。
    """
    for item in session.items:
        if session.aborted:
            session.record(aborted_result(item.case))
            continue
        if item.skip_reason:
            session.record(skipped_item_result(item))
            continue
        res = exec_item(session, item)
        session.record(res)
        if res.get("status") not in ("passed", "skipped") and session.on_failure == "stop":
            session.aborted = True


def _run_parallel(session: ExecSession) -> None:
    """并发执行相互独立的执行项。单个用例内部步骤仍严格按顺序运行。

    每个 worker 持有独立 ApiCaseRunner/变量快照，避免并发写全局变量产生竞态；
    因而需要"上个用例提取变量给下个用例"的编排时应使用 workers=1。

    会话档夹具已在 `run_session` 里跑完（在本函数之上），它写进 `session.variables`
    的东西这里靠 `dict(session.variables)` 快照带下去——`ApiCaseRunner.__init__`
    **不拷贝** variables（`runner.variables is session.variables`），所以会话档 setup
    写的变量确实落在 `session.variables` 上、快照拿得到。**别在那儿"顺手加个 copy"**，
    加了并发路径就拿不到 ${token} 了。
    """
    def run_one(item: ExecItem) -> dict:
        if item.skip_reason:
            return skipped_item_result(item)
        local = ExecSession(
            cases=[item.case],
            case_map=session.case_map,
            base_url=session.base_url,
            env_headers=session.env_headers,
            variables=dict(session.variables),
            elements=session.elements,
            on_failure="continue",
            db_urls=session.db_urls,
            apis=session.apis,
            # 用例档夹具在 exec_item 里跑，而这里 exec_item 拿到的是 local——
            # 不显式传下去的话并发路径上用例档夹具会静默不跑（顺序路径却是好的，
            # 于是"只有 workers>1 才丢夹具"这种最难查的形态）。
            fixtures=session.fixtures,
            workers=1,
            # 同 fixtures 那条：不显式传下去，workers>1 时浏览器选型会静默退回自带内核。
            headless=session.headless,
            browser_channel=session.browser_channel,
        )
        return exec_item(local, item)

    with ThreadPoolExecutor(max_workers=session.workers, thread_name_prefix="prism-pytest") as pool:
        futures = [pool.submit(run_one, item) for item in session.items]
        for item, future in zip(session.items, futures):
            try:
                result = future.result()
            except Exception:  # noqa: BLE001
                result = aborted_result(
                    item.case,
                    reason="并发执行器异常，当前用例未能完成",
                    status="error",
                )
            session.record(result)


def elapsed_ms(start: float) -> int:
    return int((time.time() - start) * 1000)
