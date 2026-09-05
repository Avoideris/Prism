"""通知发送服务（邮箱 / 钉钉 / 飞书）。

从 notify 路由下沉而来，供「执行/CI 完成后自动通知」与「手动测试发送」复用，
避免发送逻辑散落在多处造成不一致。

设计点：
- 同步发送用线程池包裹（SMTP 是阻塞 IO）。
- 对单个执行记录构造一份「执行摘要」文案。
- 按项目拉取 enabled 通知配置并逐条发送，返回每配置发送结果，单条失败不阻断其它。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import time
import urllib.parse
from email.mime.text import MIMEText
from typing import Any

import httpx

from app.models.execution import ExecutionRecord, NotifyConfig


# ==================== 单渠道发送 ====================
def send_email(cfg: dict, subject: str, content: str) -> str:
    """SMTP 发送邮件（同步阻塞 IO，调用方应放线程池）。"""
    host = cfg.get("host")
    port = int(cfg.get("port") or 465)
    username = cfg.get("username")
    password = cfg.get("password")
    to = cfg.get("to") or username
    if not (host and username and password and to):
        return "邮箱配置不完整（需 host/username/password/to）"

    msg = MIMEText(content, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = username
    msg["To"] = to

    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            server.starttls()
        server.login(username, password)
        server.sendmail(username, to.split(","), msg.as_string())
        server.quit()
        return "邮件发送成功"
    except Exception as exc:  # noqa: BLE001
        return f"邮件发送失败: {type(exc).__name__}: {exc}"


async def send_webhook(channel: str, cfg: dict, content: str) -> str:
    """钉钉 / 飞书 机器人 Webhook 推送。

    若配置了加签密钥（cfg.secret），按各厂商算法对请求加签——机器人开启
    「加签」安全校验后，未加签请求会被拒绝。此前 secret 只存不签导致必发失败。
    """
    webhook = cfg.get("webhook")
    if not webhook:
        return "未配置 webhook 地址"
    secret = (cfg.get("secret") or "").strip()

    if channel == "dingtalk":
        body = {"msgtype": "text", "text": {"content": content}}
        if secret:
            # 钉钉加签：timestamp + "\n" + secret 经 HmacSHA256 后 base64+urlencode
            timestamp = str(round(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{secret}"
            sign = urllib.parse.quote_plus(
                base64.b64encode(
                    hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
                )
            )
            sep = "&" if "?" in webhook else "?"
            webhook = f"{webhook}{sep}timestamp={timestamp}&sign={sign}"
    else:  # feishu
        body = {"msg_type": "text", "content": {"text": content}}
        if secret:
            # 飞书加签：timestamp + "\n" + secret 作 key 对空串 HmacSHA256 后 base64
            timestamp = str(int(time.time()))
            string_to_sign = f"{timestamp}\n{secret}"
            sign = base64.b64encode(
                hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
            ).decode("utf-8")
            body["timestamp"] = timestamp
            body["sign"] = sign

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(webhook, json=body)
            resp.raise_for_status()
            data = resp.json()
        # 钉钉 errcode=0 / 飞书 code=0 表示成功
        ok = data.get("errcode") in (0, None) and data.get("code") in (0, None)
        return "推送成功" if ok else f"推送返回异常: {data}"
    except Exception as exc:  # noqa: BLE001
        return f"推送失败: {type(exc).__name__}: {exc}"


# ==================== 执行摘要文案 ====================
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


def build_exec_message(record: ExecutionRecord) -> str:
    """根据执行记录生成中文通知文案（邮箱正文 / 机器人文本）。"""
    status_emoji = {"passed": "✅", "failed": "❌", "error": "⚠️"}.get(record.status, "•")
    pass_rate = (
        round(record.passed / record.total * 100, 1) if record.total else 0.0
    )
    lines = [
        f"【ATP 自动化测试平台】{status_emoji} 执行完成",
        f"执行记录：{record.name}",
        f"触发方式：{trigger_label(record.triggered_by)}",
        f"状态：{status_label(record.status)}",
        f"用例总数：{record.total}",
        f"通过：{record.passed}  失败：{record.failed}",
        f"通过率：{pass_rate}%",
        f"耗时：{record.duration_ms} ms",
    ]
    return "\n".join(lines)


def build_exec_inapp(record: ExecutionRecord) -> tuple[str, str]:
    """同一次执行的**站内**文案：(标题, 正文)。

    与 :func:`build_exec_message` 挨着放是刻意的：字段口径（状态图标、通过/失败、
    通过率、耗时）必须与站外邮件/机器人一致，分开写迟早各自漂移。区别只在形态——
    站外是多行正文，站内要塞进铃铛的一行标题 + 两行正文，所以压成单行。
    """
    status_emoji = {"passed": "✅", "failed": "❌", "error": "⚠️"}.get(record.status, "•")
    pass_rate = round(record.passed / record.total * 100, 1) if record.total else 0.0
    # 标题里的状态词走 status_label：原先是 `'通过' if passed else '失败'`，
    # 把 error（跑挂了，图标已经是 ⚠️）也说成「失败」，标题和图标自己打架。
    title = f"{status_emoji} 执行{status_label(record.status)}：{record.name}"
    body = (
        f"共 {record.total} 例 · 通过 {record.passed} · 失败 {record.failed}"
        f"{f' · 跳过 {record.skipped}' if record.skipped else ''}"
        f" · 通过率 {pass_rate}% · 耗时 {record.duration_ms} ms"
        f" · 触发方式 {trigger_label(record.triggered_by)}"
    )
    return title, body


# ==================== 按项目批量通知 ====================
async def notify_for_execution(
    configs: list[NotifyConfig], record: ExecutionRecord
) -> list[dict[str, Any]]:
    """对一组通知配置发送「执行完成」通知。

    逐条发送，单条失败不阻断；SMTP 同步 IO 放线程池。
    :return: [{notify_id, channel, name, success, message}]
    """
    from starlette.concurrency import run_in_threadpool

    content = build_exec_message(record)
    # 标题同样走 status_label：邮件主题是最容易漏译的插值点（正文早就译了，主题
    # 还在发「执行passed」）。收件箱列表里只看得到主题，漏在这儿等于全漏。
    subject = f"【ATP】执行{status_label(record.status)} - {record.name}"

    results: list[dict[str, Any]] = []
    for n in configs:
        if not n.enabled:
            continue
        try:
            cfg = json.loads(n.config) if n.config else {}
        except Exception:  # noqa: BLE001
            cfg = {}

        msg = ""
        if n.channel == "email":
            msg = await run_in_threadpool(send_email, cfg, subject, content)
        elif n.channel in ("dingtalk", "feishu"):
            msg = await send_webhook(n.channel, cfg, content)
        else:
            msg = f"不支持的渠道: {n.channel}"

        results.append(
            {
                "notify_id": n.id,
                "channel": n.channel,
                "name": n.name,
                "success": "成功" in msg,
                "message": msg,
            }
        )
    return results
