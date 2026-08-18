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
def build_exec_message(record: ExecutionRecord) -> str:
    """根据执行记录生成中文通知文案（邮箱正文 / 机器人文本）。"""
    status_emoji = {"passed": "✅", "failed": "❌", "error": "⚠️"}.get(record.status, "•")
    pass_rate = (
        round(record.passed / record.total * 100, 1) if record.total else 0.0
    )
    lines = [
        f"【ATP 自动化测试平台】{status_emoji} 执行完成",
        f"执行记录：{record.name}",
        f"触发方式：{record.triggered_by}",
        f"状态：{record.status}",
        f"用例总数：{record.total}",
        f"通过：{record.passed}  失败：{record.failed}",
        f"通过率：{pass_rate}%",
        f"耗时：{record.duration_ms} ms",
    ]
    return "\n".join(lines)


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
    subject = f"【ATP】执行{record.status} - {record.name}"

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
