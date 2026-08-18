"""pytest 驱动层：让 pytest 真正成为用例执行引擎。

需求文档指定技术栈为 pytest，但此前 pytest 只在 requirements 里，执行完全由
自研 runner 直跑。本模块把 pytest 抬回执行主链路：

- 每条平台用例 = 一个 pytest 测试项（parametrize 生成，保持配置顺序）。
- 通过/失败/跳过用 pytest 原生语义表达（assert / pytest.fail / pytest.skip），
  因此装了 allure-pytest 就能直接产出官方 allure 结果，无需另写一套映射。
- 变量在同一 session 内跨用例传递（共享一个 ApiCaseRunner）。
- 套件失败策略 on_failure=stop 由 session 标志实现：前序失败后，剩余用例
  以 skipped 记账并标注中止原因，而不是伪装通过。

pytest 不可用时（极端环境）自动降级为直接调用 runner，结果结构完全一致。

执行侧数据经模块级 session 传入（非环境变量/临时文件）：pytest.main 在本进程
内运行，直接传对象既省序列化又能保留回调。DB 访问一律在进入本层之前完成，
因此本层是纯同步、无 I/O 依赖的，可安全放进线程池。
"""
from __future__ import annotations

import json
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
    # 进度回调：执行侧传入线程安全的发布函数（见 exec_engine）
    progress: Callable[[dict], None] | None = None
    # API 用例可并发执行；跨用例变量传递时应保持 1（默认），并发模式每个 worker 使用变量快照。
    workers: int = 1

    # —— 产出 ——
    results: list[dict] = field(default_factory=list)
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    aborted: bool = False  # on_failure=stop 已触发

    runner: ApiCaseRunner | None = None

    def __post_init__(self) -> None:
        if self.runner is None:
            self.runner = ApiCaseRunner(
                base_url=self.base_url, variables=self.variables, db_urls=self.db_urls,
                apis=self.apis, env_headers=self.env_headers,
            )

    def record(self, res: dict) -> None:
        """登记一条用例结果并推进度。"""
        self.results.append(res)
        status = res.get("status")
        if status == "passed":
            self.passed += 1
        elif status == "skipped":
            # skipped 不计入 failed：未装 Playwright / QuickJS 等诚实降级，
            # 也包含 on_failure=stop 中止的剩余用例。
            self.skipped += 1
        else:
            self.failed += 1
        if self.progress:
            self.progress(
                {
                    "event": "step",
                    "index": len(self.results),
                    "total": len(self.cases),
                    "passed": self.passed,
                    "failed": self.failed,
                    "skipped": self.skipped,
                    "case": res,
                }
            )


def current_session() -> ExecSession | None:
    """供 test_atp_cases.py 在收集期读取当前会话。"""
    return _CURRENT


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
    """执行单个用例本体（按 case_type 分流 api / ui）。"""
    case_id = case_dict.get("id", 0)
    try:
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
    # 后置处理（Teardown）：无论用例通过/失败/出错均触发，核心场景=清理数据库脏数据。
    # 后置异常不改变用例主状态，仅把结果附到 res["teardown"]（teardown_status: ok/warn/error）。
    run_postcondition(session, case_dict, res)
    return res


def _exec_case_inner(session: ExecSession, case_dict: dict) -> dict:
    """按 case_type 分流执行用例本体，返回结果 dict（不含后置处理）。"""
    case_id = case_dict.get("id", 0)
    if (case_dict.get("case_type") or "api") == "ui":
        cr = run_ui_case(case_dict, session.elements, session.base_url)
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
                "error": s.error,
            }
            for s in cr.steps
        ],
    }
    # 前置脚本被跳过（如 JS 未装 quickjs）：透出提示，不改判用例状态
    if case_dict.get("_pre_skipped"):
        res["pre_skipped"] = case_dict["_pre_skipped"]
    return res


def run_postcondition(session: ExecSession, case_dict: dict, res: dict) -> None:
    """后置处理（Teardown）。

    用例执行结束（通过/失败/出错均触发）后运行，核心场景=清理数据库脏数据。
    执行体由 ``post_language`` 决定：
    - ``sql``：``post_script`` 视为清理 SQL，按 ``post_db_conn_id`` 连目标库执行
      （支持多条以分号分隔，逐条执行并 commit；失败回滚该条但不影响其它条）。
    - ``python`` / ``js`` / ``javascript``：``post_script`` 视为代码，复用前置脚本沙箱
      （run_pre_python / run_pre_js），传入当前 runner 变量；skipped（如未装 quickjs）
      记 warn，执行失败记 error，均不改用例主状态。
    - 未知语言或空 ``post_script``：跳过，记 skipped。
    后置结果写入 ``res["teardown"]``：{status, durations_ms, message?}，
    状态取 ok / warn / error / skipped，绝不改为用例的 passed/failed。
    """
    script = (case_dict.get("post_script") or "").strip()
    lang = (case_dict.get("post_language") or "python").lower()
    td: dict[str, Any] = {"status": "skipped", "duration_ms": 0}
    if not script:
        res["teardown"] = td
        return

    start = time.time()
    try:
        if lang == "sql":
            url = session.db_urls.get(case_dict.get("post_db_conn_id"))
            if not url:
                td = {"status": "warn", "duration_ms": 0, "message": "后置清理 SQL 未配置目标库连接"}
            else:
                from sqlalchemy import create_engine, text
                from sqlalchemy.pool import NullPool

                # 按分号拆分多条清理语句，逐条执行；任一条失败回滚该条并记 warn 继续下一条。
                stmts = [s.strip() for s in script.split(";") if s.strip()]
                executed = 0
                msgs: list[str] = []
                engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 10})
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
        elif lang in ("python", "js", "javascript"):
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
            td = {"status": "skipped", "duration_ms": 0, "message": f"未知后置语言: {lang}"}
    except Exception as exc:  # noqa: BLE001  后置任何异常都不应改判用例主状态
        td = {"status": "error", "duration_ms": elapsed_ms(start), "message": f"后置处理异常: {exc}"}
    res["teardown"] = td


def aborted_result(case_dict: dict) -> dict:
    """on_failure=stop 触发后，剩余用例的占位结果（记为 skipped）。"""
    return {
        "case_id": case_dict.get("id", 0),
        "name": case_dict.get("name", ""),
        "status": "skipped",
        "duration_ms": 0,
        "extracted": {},
        "case_type": case_dict.get("case_type", "api"),
        "steps": [],
        "error": "套件失败策略 on_failure=stop：前序用例失败，已中止执行",
    }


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


def run_session(session: ExecSession, allure_dir: str | None = None) -> dict:
    """执行一个会话。装了 pytest 就交给 pytest 驱动，否则降级直跑。

    :return: {"engine": "pytest"|"direct", "exit_code": int|None, "allure_dir": str|None}
    """
    global _CURRENT

    if not session.cases:
        return {"engine": "none", "exit_code": 0, "allure_dir": None}

    if session.workers > 1:
        _run_parallel(session)
        return {"engine": "pytest-compatible-threaded", "exit_code": 0, "allure_dir": None}

    if not pytest_available():
        _run_direct(session)
        return {"engine": "direct", "exit_code": None, "allure_dir": None}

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
    ]
    used_allure = None
    if allure_dir and _allure_pytest_available():
        args += ["--alluredir", allure_dir]
        used_allure = allure_dir

    with _PYTEST_LOCK:
        _CURRENT = session
        try:
            exit_code = pytest.main(args)
        except Exception:  # noqa: BLE001
            # pytest 自身异常（配置冲突等）：降级直跑，保证执行不中断
            if not session.results:
                _run_direct(session)
            return {"engine": "direct", "exit_code": None, "allure_dir": None}
        finally:
            _CURRENT = None

    # pytest 收集失败（exit_code 2/3/4/5）且无任何结果 → 降级直跑
    if not session.results:
        _run_direct(session)
        return {"engine": "direct", "exit_code": int(exit_code), "allure_dir": None}

    return {
        "engine": "pytest",
        "exit_code": int(exit_code),
        "allure_dir": used_allure,
    }


def _run_direct(session: ExecSession) -> None:
    """降级路径：不经 pytest 直接顺序执行，语义与 pytest 路径保持一致。"""
    for case_dict in session.cases:
        if session.aborted:
            session.record(aborted_result(case_dict))
            continue
        res = exec_case_with_refs(session, case_dict)
        session.record(res)
        if res.get("status") not in ("passed", "skipped") and session.on_failure == "stop":
            session.aborted = True


def _run_parallel(session: ExecSession) -> None:
    """并发执行相互独立的用例。单个用例内部步骤仍严格按顺序运行。

    每个 worker 持有独立 ApiCaseRunner/变量快照，避免并发写全局变量产生竞态；
    因而需要“上个用例提取变量给下个用例”的编排时应使用 workers=1。
    """
    def run_one(case_dict: dict) -> dict:
        local = ExecSession(
            cases=[case_dict],
            case_map=session.case_map,
            base_url=session.base_url,
            env_headers=session.env_headers,
            variables=dict(session.variables),
            elements=session.elements,
            on_failure="continue",
            db_urls=session.db_urls,
            apis=session.apis,
            workers=1,
        )
        return exec_case_with_refs(local, case_dict)

    with ThreadPoolExecutor(max_workers=session.workers, thread_name_prefix="prism-pytest") as pool:
        futures = [pool.submit(run_one, case_dict) for case_dict in session.cases]
        for future in futures:
            session.record(future.result())


def elapsed_ms(start: float) -> int:
    return int((time.time() - start) * 1000)
