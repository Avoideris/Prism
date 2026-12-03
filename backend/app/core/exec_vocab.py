"""执行 / 报告的取值域（§1.12g）。

这四个集合的唯一职责是给过滤参数做取值域校验，与 core/audit.py 的 OUTCOMES/ACTOR_TYPES 同体例。
必须校验：?status=don 拼出 WHERE status='don' 会静默返回空列表（用户以为"没记录"，实为拼错）。

两个 status 取值域别混：execution_records（pending/queued/running/passed/failed/error）与
perf_results（running/done/failed/stopped）是两套。本模块只声明执行域，压测那套读侧在 api/v1/perf.py。

值取自 models/execution.py 的列注释（读侧校验用，非第二来源）。加新状态要三处一起改：
模型注释、这里、前端 StatusBadge，tests/test_exec_filters.py 有跨端守卫钉住。
"""
from __future__ import annotations

__all__ = [
    "EXEC_STATUSES",
    "EXEC_TARGET_TYPES",
    "EXEC_TRIGGERED_BY",
    "REPORT_TYPES",
]

#: `execution_records.status`：前三个是过程态（`pending` 建了行但没入队），后三个是终态。
EXEC_STATUSES = frozenset({"pending", "queued", "running", "passed", "failed", "error"})

#: `execution_records.target_type`。
EXEC_TARGET_TYPES = frozenset({"case", "suite"})

#: `execution_records.triggered_by`。
EXEC_TRIGGERED_BY = frozenset({"manual", "ci", "schedule"})

#: test_reports.report_type —— 落库的那套（5 个），不是请求参数那套（json/allure/html/native_html）。
#: 请求里的 html 落库前翻译成 report_html_kind or "builtin"，库里永不出现 html。
REPORT_TYPES = frozenset({"json", "allure", "xhtml", "builtin", "native_html"})
