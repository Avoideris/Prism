"""执行 / 报告的**取值域**（§1.12g）。

这四个集合的唯一职责是**给过滤参数做取值域校验**，与 `core/audit.py` 的
`OUTCOMES` / `ACTOR_TYPES` 同体例。

## 为什么必须有这一步

`?status=don` 这种拼错的值，拼出来的 SQL 是 `WHERE status = 'don'` ——
**静默返回空列表**。用户看到的是"这段时间没有执行记录"，而真相是"你把值拼错了"；
`?report_type=allur` 同理。本仓最忌讳这种静默（§1.12b 在审计页踩过同一个坑：
拼错的 `outcome` 让管理员以为"这段时间没人越权"）。

## 两个不同的 status 取值域（**别混**）

| 表 | 取值 |
| --- | --- |
| `execution_records` | `pending` / `queued` / `running` / `passed` / `failed` / `error` |
| `perf_results` | `running` / `done` / `failed` / `stopped` |

它们是**两套**：`done` 只属压测、`passed` 只属执行记录。混用不会报错，
只会让筛选结果为空 —— 所以本模块只声明执行域那一套；压测那套的读侧在
`api/v1/perf.py`，取值域跟着它自己的模型走。

## 与写入侧的关系（本模块**不是**第二个来源）

写入侧目前是**散落的字面量**（`exec_queue` 落 `queued`、执行引擎落终态……），
本模块是**读侧校验用**的集合，值取自 `models/execution.py` 的列注释
（那里对 `pending` / `queued` / `running` 各有逐值说明）。

**加新状态时要三处一起改**：模型注释、这里、前端 `StatusBadge`。
`tests/test_exec_filters.py` 有一条**跨端守卫**钉住"本集合 == 前端 `StatusBadge`
的 `labels` 键集"，所以漏改前端会红；而漏改这里则会让新状态**筛不出来**
（列表仍能显示，只是筛不到）—— 那正是这条守卫要逼出来的。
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

#: `test_reports.report_type` —— **落库的那一套**（5 个），不是请求参数那一套。
#:
#: 两者刻意不同，别照抄 `GenerateIn.report_type`：
#: 请求里可以传 ``html``（"收编执行期已产出的 HTML"），但**落库前会被翻译**成
#: ``record.report_html_kind or "builtin"``（见 `api/v1/reports.py::generate_report`）——
#: 于是库里出现的是 ``xhtml`` / ``builtin``，**永远不会有** ``html``。
#: 请求侧的取值域是 ``json / allure / html / native_html``（4 个）。
#:
#: 这个差别是实测出来的：`models/execution.py` 那行的注释原先只写了
#: ``json / allure / xhtml / builtin``，**漏了 `native_html`** —— 照它抄取值域，
#: 会把一个真实存在的筛选值判成非法。
REPORT_TYPES = frozenset({"json", "allure", "xhtml", "builtin", "native_html"})
