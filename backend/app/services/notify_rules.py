"""通知规则与文案：**什么时候发**（阈值规则）+ **发什么**（完成/失败模板与默认文案）。

拆出来而不是塞在 `notify.py` 里的理由：`notify.py` 管"怎么发"（SMTP / 钉钉飞书加签 /
线程池 / 逐条扇出），本模块管"发不发、发什么"。而**文案口径**（状态中文、触发方式中文、
通过率、状态图标）是默认文案与用户模板**共用**的东西——留在发送模块里，模板就得反向
import 发送模块，成环。

**本模块是这几件事的唯一权威来源**，别在别处再抄一份：

- `STATUS_LABEL` / `TRIGGER_LABEL`：枚举 → 中文。前端 `src/lib/utils.ts` 的
  `TRIGGER_LABEL` 与 `StatusBadge` 的 `labels` 是同一套字面量（跨语言没法共用常量，
  两处必须一起改）。
- `WHEN_VALUES` / `WHEN_LABEL`：阈值规则的「状态门槛」可选值与中文名。
- `PLACEHOLDERS`：模板可用占位符（前端从 `GET /notify/meta` 读它渲染提示）。
- `build_exec_message` / `build_exec_inapp`：没配模板时的默认文案。

规则存在 `NotifyConfig.config`（本来就是自由 JSON）里的四个键，**不需要加列**：

    {"when": "failed", "min_pass_rate": 90,
     "template_success": "全绿 ✅ {name}（{passed}/{total}）",
     "template_failure": "❌ {name} 失败 {failed} 条，通过率 {pass_rate}%"}

缺键 = 老配置 = 全部默认（每次都发、不限通过率、用默认文案），逐字节等价于加规则之前。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.models.execution import ExecutionRecord

# ==================== 文案口径 ====================
#: 触发方式枚举 → 中文。键是 `execution_records.triggered_by` 存的原值
#: （`manual` / `ci` / `schedule`，见 `app/models/execution.py`）。
#:
#: 这几段文案对外是**中文**的（邮件正文、钉钉/飞书机器人、站内铃铛），把枚举原值直接
#: 插进去就成了「触发方式：manual」。前端 `src/lib/utils.ts` 的 `TRIGGER_LABEL` 是同一份
#: 口径——跨语言没法共用一份常量，两处字面量必须一起改。
#:
#: 认不出的值原样透出（而不是「未知」）：新增枚举时露出原值才有人来补一行。
TRIGGER_LABEL = {"manual": "手动", "ci": "CI", "schedule": "定时"}

#: 执行状态枚举 → 中文。键是 `execution_records.status` 存的原值
#: （`pending` / `running` / `passed` / `failed` / `error`，见 `app/models/execution.py`）。
#: 与前端 `StatusBadge` 的 `labels` 同一套字面量（`error` 是"跑挂了"，与断言失败分开）。
STATUS_LABEL = {
    "pending": "待执行",
    "running": "运行中",
    "passed": "通过",
    "failed": "失败",
    "error": "错误",
}

#: 状态 → 图标。三处（站外正文、站内标题、模板 `{emoji}`）共用，别各写一份 dict。
STATUS_EMOJI = {"passed": "✅", "failed": "❌", "error": "⚠️"}


def trigger_label(value: str | None) -> str:
    """展示用：触发方式中文名。文案里一律走这里，别各自写 dict 取值。"""
    if not value:
        return "—"
    return TRIGGER_LABEL.get(value, value)


def status_label(value: str | None) -> str:
    """展示用：执行状态中文名。认不出的值原样透出（同 :func:`trigger_label`）。"""
    if not value:
        return "—"
    return STATUS_LABEL.get(value, value)


def status_emoji(value: str | None) -> str:
    """状态图标。认不出的状态给 `•`（中性），不给 ✅——把未知状态画成"通过"最误导。"""
    return STATUS_EMOJI.get(value or "", "•")


def pass_rate(record: ExecutionRecord) -> float:
    """通过率（百分比，保留一位）。

    `total == 0` 时按 0.0 计——与 `api/v1/reports.py` 的 summary 口径一致。刻意**不**按
    100：一次什么都没跑的执行，在告警规则里不该被当成"全绿"。规则里拿它跟阈值比时，
    这条约定决定了空执行会触发告警（`0 < 阈值`），那正是想要的。
    """
    if not record.total:
        return 0.0
    return round(record.passed / record.total * 100, 1)


# ==================== 默认文案 ====================
def build_exec_message(record: ExecutionRecord) -> str:
    """根据执行记录生成中文通知文案（邮箱正文 / 机器人文本 / 模板的兜底）。"""
    lines = [
        f"【ATP 自动化测试平台】{status_emoji(record.status)} 执行完成",
        f"执行记录：{record.name}",
        f"触发方式：{trigger_label(record.triggered_by)}",
        f"状态：{status_label(record.status)}",
        f"用例总数：{record.total}",
        f"通过：{record.passed}  失败：{record.failed}",
        f"通过率：{pass_rate(record)}%",
        f"耗时：{record.duration_ms} ms",
    ]
    return "\n".join(lines)


def build_exec_inapp(record: ExecutionRecord) -> tuple[str, str]:
    """同一次执行的**站内**文案：(标题, 正文)。

    与 :func:`build_exec_message` 挨着放是刻意的：字段口径（状态图标、通过/失败、
    通过率、耗时）必须与站外邮件/机器人一致，分开写迟早各自漂移。区别只在形态——
    站外是多行正文，站内要塞进铃铛的一行标题 + 两行正文，所以压成单行。
    """
    # 标题里的状态词走 status_label：原先是 `'通过' if passed else '失败'`，
    # 把 error（跑挂了，图标已经是 ⚠️）也说成「失败」，标题和图标自己打架。
    title = f"{status_emoji(record.status)} 执行{status_label(record.status)}：{record.name}"
    body = (
        f"共 {record.total} 例 · 通过 {record.passed} · 失败 {record.failed}"
        f"{f' · 跳过 {record.skipped}' if record.skipped else ''}"
        f" · 通过率 {pass_rate(record)}% · 耗时 {record.duration_ms} ms"
        f" · 触发方式 {trigger_label(record.triggered_by)}"
    )
    return title, body


# ==================== 阈值规则 ====================
#: 「状态门槛」可选值。键是 `NotifyConfig.config.when` 存的原值。
WHEN_VALUES = ("always", "failed", "passed")

WHEN_LABEL = {
    "always": "每次都通知",
    "failed": "仅失败时通知",
    "passed": "仅通过时通知",
}


@dataclass(frozen=True)
class NotifyRules:
    """一条通知配置的发送规则。

    字段全部可选，缺省 = 「每次都发、不限通过率、用默认文案」。冻结是为了让它能被
    安全地在一次扇出里复用（`notify_for_execution` 逐条发送时不会有人改它）。
    """

    when: str = "always"
    min_pass_rate: float | None = None
    template_success: str | None = None
    template_failure: str | None = None

    def gate(self, record: ExecutionRecord) -> tuple[bool, str]:
        """本次该不该发 → ``(发不发, 不发的原因)``。

        原因要**带具体数值**（"本次通过" / "通过率 95.0% 不低于阈值 90.0%"）：它会被写进
        发送结果、露在接口响应里，用户看到"没发"时第一个问题就是"凭什么"。

        两个门槛是 **AND** 关系，各自独立可读：

        - `when` 卡**状态**（失败/通过）；
        - `min_pass_rate` 卡**质量**，只在"通过率低于阈值"时才放行。

        所以「失败就告警」用 `when=failed`；「只有失败得多才打扰我」用
        `when=failed` + `min_pass_rate=90`；「通过率掉了就告警（不管状态）」用
        `when=always` + `min_pass_rate=90`。
        """
        label = status_label(record.status)
        if self.when == "failed" and record.status not in ("failed", "error"):
            return False, f"规则「{WHEN_LABEL['failed']}」，本次{label}"
        if self.when == "passed" and record.status != "passed":
            return False, f"规则「{WHEN_LABEL['passed']}」，本次{label}"
        if self.min_pass_rate is not None:
            rate = pass_rate(record)
            if rate >= self.min_pass_rate:
                return False, f"通过率 {rate}% 不低于阈值 {self.min_pass_rate}%"
        return True, ""

    def template_for(self, record: ExecutionRecord) -> str | None:
        """按本次状态挑模板。

        状态认不出（`pending` / `running`）时给 None → 走默认文案。刻意不挑
        `template_failure` 兜底：把"运行中"套进失败模板是另一种撒谎。
        """
        if record.status == "passed":
            return self.template_success
        if record.status in ("failed", "error"):
            return self.template_failure
        return None


def _clean_when(value: Any) -> str:
    if value in WHEN_VALUES:
        return str(value)
    return "always"


def _clean_rate(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    if not (0 <= float(value) <= 100):
        return None
    return float(value)


def _clean_template(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def parse_rules(config: dict | None) -> NotifyRules:
    """从 `NotifyConfig.config` 里读规则。**读的时候一律容错**。

    写入期由 :func:`validate_rules` 挡住非法值，所以这里的兜底只为两件事：老配置
    （根本没这几个键）、以及绕过 API 直接写库的行。任何认不出的值都退回默认——通知
    宁可多发一条，也不能因为配置里一个错字就把所有告警**静音**（那恰恰是最需要告警的
    时候）。这与「坏契约被静默降级」是反着的：这里静默的是"配置写坏了"，而代价方向是
    多打扰而不是漏报。
    """
    cfg = config or {}
    return NotifyRules(
        when=_clean_when(cfg.get("when")),
        min_pass_rate=_clean_rate(cfg.get("min_pass_rate")),
        template_success=_clean_template(cfg.get("template_success")),
        template_failure=_clean_template(cfg.get("template_failure")),
    )


# ==================== 模板渲染 ====================
#: 模板可用占位符：名字 → 中文说明。
#:
#: 这是**注册表**而不是文档：`GET /notify/meta` 直接把它给前端渲染提示，
#: `validate_rules` 拿它拦错字，`template_values` 的键集合由测试钉着必须与它相等。
#: 三处共用一份，加占位符时只改这里 + `template_values`。
PLACEHOLDERS: dict[str, str] = {
    "name": "执行记录名称",
    "status": "状态中文（通过/失败/错误）",
    "status_raw": "状态原值（passed/failed/error）",
    "emoji": "状态图标（✅ / ❌ / ⚠️）",
    "trigger": "触发方式中文（手动/CI/定时）",
    "total": "用例总数",
    "passed": "通过数",
    "failed": "失败数",
    "skipped": "跳过数",
    "pass_rate": "通过率（百分比数字，如 87.5）",
    "duration_ms": "耗时（毫秒）",
}

#: 只认 `{字母数字下划线}`。刻意不认 `{a.b}` / `{a[0]}`：模板是给运维填的，
#: 允许属性访问等于把执行记录的内部结构变成对外契约。
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def unknown_placeholders(template: str) -> list[str]:
    """模板里认不出的占位符（去重、保序）。"""
    bad: list[str] = []
    for name in _PLACEHOLDER_RE.findall(template):
        if name not in PLACEHOLDERS and name not in bad:
            bad.append(name)
    return bad


def template_values(record: ExecutionRecord) -> dict[str, Any]:
    """占位符 → 值。**键集合必须等于 `PLACEHOLDERS` 的键集合**（有测试钉着）。"""
    return {
        "name": record.name,
        "status": status_label(record.status),
        "status_raw": record.status or "",
        "emoji": status_emoji(record.status),
        "trigger": trigger_label(record.triggered_by),
        "total": record.total,
        "passed": record.passed,
        "failed": record.failed,
        "skipped": record.skipped,
        "pass_rate": pass_rate(record),
        "duration_ms": record.duration_ms,
    }


def render_template(template: str, record: ExecutionRecord) -> str:
    """把模板里的 `{占位符}` 换成值。

    刻意**不用 `str.format`**：它把模板里任何裸 `{` 当语法错误——用户想附一句
    `{"env":"staging"}` 就会让整条通知炸掉，而炸点在发送链里、只表现为"通知没来"。
    这里只认 `{字母数字下划线}`，其余原样保留；认不出的占位符也原样留着——写入口
    :func:`validate_rules` 已经拦过，留到这儿的多半是加规则之前写的老模板，露出
    `{totl}` 比静默吞掉更容易被发现。
    """
    values = template_values(record)
    return _PLACEHOLDER_RE.sub(
        lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0),
        template,
    )


def validate_rules(config: dict | None) -> str | None:
    """写入前校验 → 错误话术；None = 通过。

    为什么必须在写入口挡（而不是只靠 `parse_rules` 容错）：规则是**静默生效**的。
    `when` 写错一个字母，`parse_rules` 容错回 `always`——页面上看起来配好了，实际
    语义从"仅失败通知"变成"每次都通知"；模板占位符写错则永远渲染成 `{totl}` 这种
    字面量，收件人只当是排版问题。两者都不会报错，所以错必须在存进去之前就报。
    """
    cfg = config or {}

    when = cfg.get("when")
    if when not in (None, "") and when not in WHEN_VALUES:
        return f"通知规则 when 只能是 {' / '.join(WHEN_VALUES)}，收到 {when!r}"

    rate = cfg.get("min_pass_rate")
    if rate not in (None, ""):
        if isinstance(rate, bool) or not isinstance(rate, (int, float)):
            return f"通过率阈值必须是 0~100 的数字，收到 {rate!r}"
        if not (0 <= float(rate) <= 100):
            return f"通过率阈值必须在 0~100 之间，收到 {rate!r}"

    for key, label in (("template_success", "成功模板"), ("template_failure", "失败模板")):
        tpl = cfg.get(key)
        if tpl in (None, ""):
            continue
        if not isinstance(tpl, str):
            return f"{label}必须是文本"
        bad = unknown_placeholders(tpl)
        if bad:
            allowed = "、".join("{" + k + "}" for k in PLACEHOLDERS)
            return (
                f"{label}里有未知占位符 {'、'.join('{' + b + '}' for b in bad)}；"
                f"可用占位符：{allowed}"
            )
    return None
