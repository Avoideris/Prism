"""测试执行的响应模型（§1.12d 统一列表分页时补）。

这两个模型的出现是因为列表端点接了 `PageOut[...]`：`PageOut` 是泛型信封，
`items` 里装什么必须是一个**声明式的**模型，不能是端点里现拼的 dict ——
`response_model` 一旦声明，字段名与类型就有了唯一来源，前端也就不必再靠
"看后端代码猜这次返回了哪几个字段"。

`created_at` 一律用 `str | None`（端点里 `isoformat()` 之后才塞进来）而不是
`datetime`：换模型不该顺带改时间串的格式，`+00:00` 与 `Z` 这两种写法
前端 `new Date()` 都能解，但"改分页"和"改时间格式"是两件事，
混在一轮里会让将来排查对不上号。
"""
from pydantic import BaseModel

__all__ = ["ExecRecordOut", "ReportOut"]


class ExecRecordOut(BaseModel):
    """执行记录列表的一行。

    `attempts`：已尝试次数（§1.3）。>1 说明这条被基础设施失败重试过，
    页面据此提示"重试中"，而不是把一条排队中的记录显示成凭空卡住。

    `report_html` / `report_html_kind`：HTML 报告（§3.14）的 URL 与来源
    （xhtml = 真 pytest-xhtml / builtin = 平台自绘）。**来源必须单独给**：
    两者观感相近，不标注用户会把自绘页当 pytest 的产物读。
    """

    id: int
    name: str | None = None
    target_type: str | None = None
    status: str | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    triggered_by: str | None = None
    attempts: int = 0
    report_html: str | None = None
    report_html_kind: str | None = None
    created_at: str | None = None


class ReportOut(BaseModel):
    """报告列表的一行。

    `record_exists` 不是"报告存不存在"，而是"它对应的执行记录还在不在"：
    删记录时会连带清掉报告行与磁盘产物（`execution.delete_record`），
    但历史上删记录**没有**清报告行（SQLite 外键约束是关的，`ondelete=CASCADE`
    从未触发），库里因此存着孤儿报告 —— 点开必然 404。如实告诉前端，
    比让前端自己拿执行记录列表比对可靠。

    `name` / `status` / `total` / `passed` / `failed` / `pass_rate` / `duration_ms`
    全部来自 `summary` 这个 JSON 列，**可能缺键**，所以都有默认值：
    生成报告的那一刻记录是什么样，报告就永久是什么样（是快照，不是引用）。
    """

    id: int
    record_id: int
    record_exists: bool = False
    report_type: str | None = None
    report_path: str | None = None
    name: str | None = None
    status: str | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    pass_rate: float = 0
    duration_ms: int = 0
    created_at: str | None = None
