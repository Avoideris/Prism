"""通知阈值规则与完成/失败模板（`services/notify_rules.py`）。

§1.7 的后端部分。锁住四类容易悄悄退化的事：

1. **口径只有一份**：状态/触发方式的中文、通过率、状态图标，站外正文、站内铃铛、
   用户模板三处共用。分开写迟早出现"铃铛说通过、邮件说 passed"。
2. **规则判"不发"必须留痕**：`notify_for_execution` 对规则挡下的配置要回
   `skipped=True` + 原因，**不能静默跳过**——用户在页面上看到"通知没来"时，
   唯一能自证的就是这条原因。
3. **写入口必须拦错字**：`parse_rules` 读的时候是容错的（错字静默退回 `always`），
   所以"仅失败时通知"写错一个字母会变成"每次都通知"且毫无痕迹。校验只能在写入时做。
4. **模板渲染不能炸**：用户模板里写一句 JSON（`{"env":"staging"}`）不能让整条通知
   炸在发送链里——那里炸只表现为"通知没来"，最难查。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.models.execution import ExecutionRecord, NotifyConfig
from app.services import notify as notify_mod
from app.services.notify_rules import (
    PLACEHOLDERS,
    STATUS_LABEL,
    TRIGGER_LABEL,
    WHEN_LABEL,
    WHEN_VALUES,
    NotifyRules,
    build_exec_inapp,
    build_exec_message,
    parse_rules,
    pass_rate,
    render_template,
    status_emoji,
    status_label,
    template_values,
    trigger_label,
    unknown_placeholders,
    validate_rules,
)

APP = Path(__file__).resolve().parents[1] / "app"


def _rec(**kw) -> ExecutionRecord:
    """不需要库的 ExecutionRecord：规则与文案全是纯函数，造个游离对象就够。"""
    base = dict(
        name="主干冒烟",
        status="failed",
        total=10,
        passed=8,
        failed=2,
        skipped=0,
        duration_ms=1234,
        triggered_by="ci",
    )
    base.update(kw)
    return ExecutionRecord(**base)


def _cfg(config: dict, *, channel: str = "dingtalk", enabled: int = 1, id_: int = 1) -> NotifyConfig:
    n = NotifyConfig(name="钉钉群", channel=channel, config=json.dumps(config), enabled=enabled)
    n.id = id_
    return n


# ==================== 1. 文案口径 ====================
def test_labels_cover_every_enum_the_model_stores():
    """枚举值不许漏译：模型里存的原值必须在词表里有中文。"""
    # execution_records.status 的原值（见 app/models/execution.py 与 exec_engine）
    for value in ("pending", "running", "passed", "failed", "error"):
        assert value in STATUS_LABEL, f"状态 {value} 漏了中文"
        assert status_label(value) != value
    for value in ("manual", "ci", "schedule"):
        assert value in TRIGGER_LABEL, f"触发方式 {value} 漏了中文"
        assert trigger_label(value) != value


def test_unknown_enum_values_pass_through_not_swallowed():
    """认不出的值原样透出：新增枚举时露出原值才有人来补一行。"""
    assert status_label("timeout") == "timeout"
    assert trigger_label("api") == "api"
    assert status_label(None) == "—"
    assert trigger_label("") == "—"


def test_unknown_status_gets_neutral_icon_not_green():
    """未知状态给中性图标。画成 ✅ 是把"不知道"说成"通过"，最误导。"""
    assert status_emoji("passed") == "✅"
    assert status_emoji("failed") == "❌"
    assert status_emoji("error") == "⚠️"
    assert status_emoji("timeout") == "•"
    assert status_emoji(None) == "•"


def test_pass_rate_matches_reports_denominator_convention():
    """通过率口径与 `api/v1/reports.py` 的 summary 一致；total=0 按 0 计。"""
    assert pass_rate(_rec(total=10, passed=8)) == 80.0
    assert pass_rate(_rec(total=3, passed=1)) == 33.3
    assert pass_rate(_rec(total=0, passed=0)) == 0.0


def test_station_outside_and_inapp_share_one_denominator():
    """站外多行正文与站内单行正文的字段口径必须一致（这是两函数挨着放的理由）。"""
    r = _rec(status="failed", total=4, passed=3, failed=1, skipped=2, duration_ms=999)
    out = build_exec_message(r)
    title, body = build_exec_inapp(r)
    assert "通过率：75.0%" in out
    assert "通过率 75.0%" in body
    assert "失败" in title and "75.0" not in title  # 标题只放状态与名字
    assert "共 4 例 · 通过 3 · 失败 1 · 跳过 2" in body


def test_inapp_title_does_not_call_error_a_failure():
    """error（跑挂了）在标题里不许说成「失败」——图标已经是 ⚠️，说了就自相矛盾。"""
    title, _ = build_exec_inapp(_rec(status="error"))
    assert "错误" in title
    assert "失败" not in title


# ==================== 2. parse_rules 容错 ====================
def test_old_config_without_rules_is_exactly_the_old_behaviour():
    """老配置（config 里根本没这几个键）必须逐字节等价于加规则之前。"""
    rules = parse_rules({"webhook": "https://x"})
    assert rules == NotifyRules()
    assert rules.when == "always"
    assert rules.min_pass_rate is None
    assert rules.template_success is None
    # 空的 / 坏掉的 config 也一样
    assert parse_rules(None) == NotifyRules()
    assert parse_rules({}) == NotifyRules()


@pytest.mark.parametrize("bad", ["FAILED", "never", "", "always ", 1, None])
def test_parse_rules_falls_back_to_always_on_garbage(bad):
    """认不出的 when 退回 always（宁多打扰不漏报），不抛异常。"""
    assert parse_rules({"when": bad}).when == "always"


@pytest.mark.parametrize("bad", ["90", True, -1, 101, None, "", {}])
def test_parse_rules_drops_invalid_threshold(bad):
    """阈值非法时当作没配：'通过率门槛'失效只会多打扰，不会静音。"""
    assert parse_rules({"min_pass_rate": bad}).min_pass_rate is None


@pytest.mark.parametrize("good", [0, 90, 100, 87.5])
def test_parse_rules_keeps_valid_threshold(good):
    assert parse_rules({"min_pass_rate": good}).min_pass_rate == float(good)


def test_parse_rules_drops_blank_template():
    """空白模板等于没配（否则会发出一封空邮件）。"""
    assert parse_rules({"template_success": "   "}).template_success is None
    assert parse_rules({"template_failure": 123}).template_failure is None
    assert parse_rules({"template_failure": " 炸了 {name} "}).template_failure == "炸了 {name}"


# ==================== 3. gate 语义 ====================
@pytest.mark.parametrize(
    "status,expected",
    [("passed", True), ("failed", True), ("error", True), ("running", True)],
)
def test_when_always_sends_for_every_status(status, expected):
    send, reason = NotifyRules(when="always").gate(_rec(status=status))
    assert send is expected and reason == ""


@pytest.mark.parametrize("status,send", [("failed", True), ("error", True), ("passed", False), ("running", False)])
def test_when_failed_gates_on_status(status, send):
    """error（跑挂了）也算"失败"——否则平台崩了反而没人收到告警。"""
    ok, reason = NotifyRules(when="failed").gate(_rec(status=status))
    assert ok is send
    if not send:
        assert reason and "仅失败时通知" in reason


@pytest.mark.parametrize("status,send", [("passed", True), ("failed", False), ("error", False)])
def test_when_passed_gates_on_status(status, send):
    ok, reason = NotifyRules(when="passed").gate(_rec(status=status))
    assert ok is send
    if not send:
        assert "仅通过时通知" in reason


def test_threshold_lets_through_only_when_rate_is_below_it():
    """`min_pass_rate` 是"低于才发"的门槛，不是"高于才发"。"""
    r = _rec(total=100, passed=95, failed=5)
    assert NotifyRules(min_pass_rate=90).gate(r)[0] is False  # 95% 不低于 90% → 不打扰
    assert NotifyRules(min_pass_rate=96).gate(r)[0] is True  # 95% < 96% → 发
    assert NotifyRules(min_pass_rate=95).gate(r)[0] is False  # 等于阈值不算"低于"


def test_threshold_reason_carries_the_numbers():
    """跳过原因必须带具体数值，用户看到"没发"第一个问题就是"凭什么"。"""
    ok, reason = NotifyRules(min_pass_rate=90).gate(_rec(total=100, passed=95))
    assert ok is False
    assert "95.0%" in reason and "90" in reason


def test_empty_run_trips_the_threshold():
    """total=0 时通过率按 0 计，所以空执行会触发告警——那是想要的。"""
    assert NotifyRules(min_pass_rate=90).gate(_rec(total=0, passed=0))[0] is True


def test_two_gates_are_anded():
    """状态门槛与质量门槛是 AND：`when=failed` 挡下的，阈值再宽也发不出去。"""
    green_but_failed_flag = _rec(status="passed", total=100, passed=100, failed=0)
    assert NotifyRules(when="failed", min_pass_rate=90).gate(green_but_failed_flag)[0] is False


def test_template_for_picks_by_status_and_returns_none_when_unknown():
    rules = NotifyRules(template_success="绿 {name}", template_failure="红 {name}")
    assert rules.template_for(_rec(status="passed")) == "绿 {name}"
    assert rules.template_for(_rec(status="failed")) == "红 {name}"
    assert rules.template_for(_rec(status="error")) == "红 {name}"
    # pending/running 认不出 → 走默认文案，而不是硬套失败模板（那是另一种撒谎）
    assert rules.template_for(_rec(status="running")) is None


# ==================== 4. 模板渲染 ====================
def test_render_substitutes_every_registered_placeholder():
    """注册表里的每个占位符都必须真能渲染出值——注册了但渲染不出来就是假提示。"""
    r = _rec(status="failed", total=10, passed=8, failed=2, skipped=1, duration_ms=1234)
    values = template_values(r)
    assert set(values) == set(PLACEHOLDERS), "注册表与取值函数的键集合必须相等"
    for name in PLACEHOLDERS:
        rendered = render_template("{" + name + "}", r)
        assert rendered != "{" + name + "}", f"占位符 {name} 渲染后仍是字面量"
        assert rendered == str(values[name])


def test_render_leaves_unknown_placeholder_visible():
    """认不出的占位符原样留着：写入口已拦过，留到这儿的多半是老模板，露出比吞掉好。"""
    out = render_template("总数 {totl} 通过率 {pass_rate}%", _rec(total=4, passed=3))
    assert "{totl}" in out
    assert "75.0%" in out


def test_render_does_not_choke_on_braces_that_are_not_placeholders():
    """裸 `{` 不许炸——用户想附一句 JSON 就会踩到 `str.format` 的这个坑。"""
    out = render_template('{"env":"staging"} 失败 {failed} 条', _rec(failed=2))
    assert '{"env":"staging"}' in out
    assert "失败 2 条" in out


def test_render_does_not_do_attribute_access():
    """`{a.b}` 不是占位符（模板是给运维填的，不该把模型内部结构变成对外契约）。"""
    out = render_template("{record.name}", _rec())
    assert out == "{record.name}"


def test_unknown_placeholders_dedupes_and_keeps_order():
    assert unknown_placeholders("{b} {a} {b} {total}") == ["b", "a"]
    assert unknown_placeholders("没有占位符") == []


# ==================== 5. validate_rules（写入口） ====================
def test_validate_accepts_old_config_and_full_valid_config():
    assert validate_rules({"webhook": "https://x"}) is None
    assert validate_rules(None) is None
    assert validate_rules({}) is None
    assert (
        validate_rules(
            {
                "when": "failed",
                "min_pass_rate": 90,
                "template_success": "全绿 {name}",
                "template_failure": "炸了 {failed} 条（{pass_rate}%）",
            }
        )
        is None
    )


def test_validate_rejects_bad_when_with_a_usable_message():
    err = validate_rules({"when": "FAILED"})
    assert err and "always" in err and "failed" in err and "passed" in err


@pytest.mark.parametrize("bad", ["90", True, -1, 101, "九十"])
def test_validate_rejects_bad_threshold(bad):
    assert validate_rules({"min_pass_rate": bad}) is not None


@pytest.mark.parametrize("key", ["template_success", "template_failure"])
def test_validate_rejects_unknown_placeholder_and_lists_the_valid_ones(key):
    """报错话术必须把可用占位符列全——否则用户只能猜。"""
    err = validate_rules({key: "总数 {totl}"})
    assert err and "{totl}" in err
    for name in PLACEHOLDERS:
        assert "{" + name + "}" in err


def test_validate_and_parse_agree_on_the_whole_when_vocabulary():
    """`WHEN_VALUES` 是唯一词表：校验放行的每一个值，parse 都必须原样留下。"""
    assert set(WHEN_VALUES) == set(WHEN_LABEL), "可选值与中文名必须一一对应"
    for value in WHEN_VALUES:
        assert validate_rules({"when": value}) is None
        assert parse_rules({"when": value}).when == value


def test_every_registered_placeholder_passes_validation():
    """注册表就是校验依据：注册了却校验不过，等于给用户一个用不了的占位符。"""
    for name in PLACEHOLDERS:
        assert validate_rules({"template_success": "{" + name + "}"}) is None


# ==================== 6. notify_for_execution 真的执行规则 ====================
async def _sent(monkeypatch, configs, record):
    """跑一次扇出，返回 (结果, 实际发出的正文列表)。钉钉渠道用桩替换，不走网络。"""
    sent: list[str] = []

    async def fake_webhook(channel, cfg, content):
        sent.append(content)
        return "推送成功"

    monkeypatch.setattr(notify_mod, "send_webhook", fake_webhook)
    results = await notify_mod.notify_for_execution(configs, record)
    return results, sent


@pytest.mark.asyncio
async def test_gate_skips_config_and_records_the_reason(monkeypatch):
    """规则挡下的配置不许静默消失：要有 skipped 标记 + 带数值的原因。"""
    configs = [_cfg({"webhook": "https://hook", "when": "failed"}, id_=7)]
    results, sent = await _sent(monkeypatch, configs, _rec(status="passed"))

    assert sent == []
    assert len(results) == 1
    row = results[0]
    assert row["skipped"] is True and row["success"] is False
    assert row["notify_id"] == 7
    assert "仅失败时通知" in row["message"]


@pytest.mark.asyncio
async def test_gate_lets_the_matching_config_through(monkeypatch):
    configs = [_cfg({"webhook": "https://hook", "when": "failed"}, id_=1)]
    results, sent = await _sent(monkeypatch, configs, _rec(status="failed"))
    assert len(sent) == 1 and results[0]["skipped"] is False and results[0]["success"] is True


@pytest.mark.asyncio
async def test_per_config_rules_are_independent(monkeypatch):
    """同一项目下多条配置各自判规则：一条被挡不该影响另一条。"""
    configs = [
        _cfg({"webhook": "https://a", "when": "failed"}, id_=1),
        _cfg({"webhook": "https://b", "when": "always"}, id_=2),
    ]
    results, sent = await _sent(monkeypatch, configs, _rec(status="passed"))
    assert [r["notify_id"] for r in results] == [1, 2]
    assert [r["skipped"] for r in results] == [True, False]
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_template_is_used_and_default_is_the_fallback(monkeypatch):
    """配了模板走模板，没配走默认文案——两种都在同一次扇出里验证。"""
    configs = [
        _cfg({"webhook": "https://a", "template_failure": "❌ {name} 挂 {failed} 条"}, id_=1),
        _cfg({"webhook": "https://b"}, id_=2),
    ]
    _, sent = await _sent(monkeypatch, configs, _rec(status="failed", failed=3))
    assert sent[0] == "❌ 主干冒烟 挂 3 条"
    assert "【ATP 自动化测试平台】" in sent[1]


@pytest.mark.asyncio
async def test_template_for_the_other_status_is_not_used(monkeypatch):
    """只配了成功模板、这次是失败 → 走默认文案，不许把成功模板套上去。"""
    configs = [_cfg({"webhook": "https://a", "template_success": "全绿 {name}"}, id_=1)]
    _, sent = await _sent(monkeypatch, configs, _rec(status="failed"))
    assert sent[0].startswith("【ATP 自动化测试平台】")


@pytest.mark.asyncio
async def test_disabled_config_is_not_even_evaluated(monkeypatch):
    configs = [_cfg({"webhook": "https://a"}, enabled=0, id_=1)]
    results, sent = await _sent(monkeypatch, configs, _rec())
    assert results == [] and sent == []


@pytest.mark.asyncio
async def test_broken_config_json_does_not_silence_the_notification(monkeypatch):
    """config 是坏 JSON 时按"没配规则"处理 → 照发。绝不能因为解析失败就静音。"""
    n = NotifyConfig(name="坏配置", channel="dingtalk", config="{不是 JSON", enabled=1)
    n.id = 1
    results, sent = await _sent(monkeypatch, [n], _rec(status="passed"))
    assert len(sent) == 1 and results[0]["skipped"] is False


@pytest.mark.asyncio
async def test_email_channel_uses_the_template_too(monkeypatch):
    """模板对邮箱渠道同样生效（走的是线程池那条路，容易漏接线）。"""
    seen: list[tuple[str, str]] = []

    def fake_email(cfg, subject, content):
        seen.append((subject, content))
        return "邮件发送成功"

    monkeypatch.setattr(notify_mod, "send_email", fake_email)
    configs = [_cfg({"host": "h", "template_failure": "挂了 {failed}"}, channel="email", id_=1)]
    results = await notify_mod.notify_for_execution(configs, _rec(status="failed", failed=4))
    assert seen == [("【ATP】执行失败 - 主干冒烟", "挂了 4")]
    assert results[0]["success"] is True


# ==================== 7. 单一来源守卫 ====================
def _py_files():
    return [p for p in APP.rglob("*.py") if "__pycache__" not in p.parts]


def test_no_second_copy_of_the_label_tables():
    """词表只能有一份：别处再定义一个 `STATUS_LABEL =` 就是下一次"只改了一处"的种子。"""
    offenders = []
    for p in _py_files():
        if p.name == "notify_rules.py":
            continue
        text = p.read_text(encoding="utf-8")
        if re.search(r"^\s*(STATUS_LABEL|TRIGGER_LABEL)\s*[:=]", text, re.M):
            offenders.append(str(p.relative_to(APP)))
    assert offenders == [], f"这些文件抄了状态/触发方式词表：{offenders}"


def test_default_message_builders_live_in_exactly_one_module():
    """默认文案也只有一份实现；`notify.py` 只许再导出。"""
    offenders = []
    for p in _py_files():
        if p.name == "notify_rules.py":
            continue
        text = p.read_text(encoding="utf-8")
        if re.search(r"^def (build_exec_message|build_exec_inapp)\b", text, re.M):
            offenders.append(str(p.relative_to(APP)))
    assert offenders == [], f"这些文件自己实现了默认文案：{offenders}"


def test_notify_module_still_reexports_for_existing_callers():
    """再导出是给 `exec_engine` 与既有测试用的兼容面，别顺手删掉。"""
    assert notify_mod.build_exec_message is build_exec_message
    assert notify_mod.build_exec_inapp is build_exec_inapp
    assert notify_mod.status_label is status_label


def test_rules_module_does_not_import_the_sending_module():
    """依赖方向必须是 notify → notify_rules（单向）。反向 import 会成环，
    而成环在这里的表现是"模板取不到状态中文"，只在运行时才炸。"""
    text = (APP / "services" / "notify_rules.py").read_text(encoding="utf-8")
    assert "from app.services.notify import" not in text
    assert "import notify\n" not in text
