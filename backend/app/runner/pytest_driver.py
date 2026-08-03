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

import os
import threading
import time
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
    variables: dict[str, Any] = field(default_factory=dict)
    elements: dict[int, dict] = field(default_factory=dict)
    on_failure: str = "continue"
    # db_conn_id -> 解密后的 SQLAlchemy 连接串；db 类型断言据此连被测库跑 SQL
    db_urls: dict[int, str] = field(default_factory=dict)
    # 进度回调：执行侧传入线程安全的发布函数（见 exec_engine）
    progress: Callable[[dict], None] | None = None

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
                base_url=self.base_url, variables=self.variables, db_urls=self.db_urls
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
                        "assertions": [],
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
    except Exception as exc:  # noqa: BLE001
        return {
            "case_id": case_id,
            "name": case_dict.get("name", ""),
            "status": "error",
            "duration_ms": 0,
            "extracted": {},
            "case_type": case_dict.get("case_type", "api"),
            "steps": [],
            "error": str(exc),
        }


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


def elapsed_ms(start: float) -> int:
    return int((time.time() - start) * 1000)
