"""通知发送服务（邮箱 / 钉钉 / 飞书）。

从 notify 路由下沉而来，供「执行/CI 完成后自动通知」与「手动测试发送」复用，
避免发送逻辑散落在多处造成不一致。

**本模块只管"怎么发"**：SMTP、钉钉/飞书加签、线程池包阻塞 IO、按项目逐条扇出。
"发不发"（阈值规则）与"发什么"（完成/失败模板、默认文案、状态/触发方式中文口径）
都在 `app.services.notify_rules` 里——模板要用同一套口径，留在本模块会让它反向 import
发送模块成环。

设计点：
- 同步发送用线程池包裹（SMTP 是阻塞 IO）。
- 按项目拉取 enabled 通知配置并逐条发送，返回每配置发送结果，单条失败不阻断其它。
- 规则判成"不发"的配置以 `skipped=True` + 原因出现在结果里，**不静默消失**。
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

# 文案口径与规则都在 notify_rules；这里再导出一次是为了不破坏既有 import 面
# （`exec_engine` 与测试都从本模块取 `build_exec_message` / `build_exec_inapp`）。
# 新增代码请直接从 `app.services.notify_rules` 取，别把再导出当成第二个家。
from app.services.notify_rules import (  # noqa: F401
    STATUS_LABEL,
    TRIGGER_LABEL,
    build_exec_inapp,
    build_exec_message,
    parse_rules,
    render_template,
    status_label,
    trigger_label,
)

__all__ = [
    "STATUS_LABEL",
    "TRIGGER_LABEL",
    "build_exec_inapp",
    "build_exec_message",
    "notify_for_execution",
    "send_email",
    "send_webhook",
    "status_label",
    "trigger_label",
]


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


# ==================== 按项目批量通知 ====================
async def notify_for_execution(
    configs: list[NotifyConfig], record: ExecutionRecord
) -> list[dict[str, Any]]:
    """对一组通知配置发送「执行完成」通知。

    逐条发送，单条失败不阻断；SMTP 同步 IO 放线程池。

    每条配置的**阈值规则**（`config` 里的 `when` / `min_pass_rate`）与**模板**
    （`template_success` / `template_failure`）在这里生效：

    - 规则判成"不发"→ 不发送，但结果里留 `skipped=True` + 原因。**不能静默跳过**：
      用户在页面上看到"通知没来"时，唯一能自证的就是这条原因。
    - 模板没配 / 认不出状态 → 回落到 :func:`build_exec_message`。

    标题（邮件主题）刻意**不走模板**：收件箱列表里只看得到主题，主题必须是稳定的
    `【ATP】执行<状态> - <名称>`，让用户扫一眼就能筛。正文才是可定制的部分。

    :return: [{notify_id, channel, name, success, skipped, message}]
    """
    from starlette.concurrency import run_in_threadpool

    default_content = build_exec_message(record)
    # 标题走 status_label：邮件主题是最容易漏译的插值点（正文早就译了，主题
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

        rules = parse_rules(cfg)
        send, reason = rules.gate(record)
        if not send:
            results.append(
                {
                    "notify_id": n.id,
                    "channel": n.channel,
                    "name": n.name,
                    # success=False 是诚实的：这条配置这次确实没送出去任何东西。
                    # 区分"被规则挡下"与"发送失败"靠 skipped 这个键，不靠 success。
                    "success": False,
                    "skipped": True,
                    "message": f"按规则跳过：{reason}",
                }
            )
            continue

        template = rules.template_for(record)
        content = render_template(template, record) if template else default_content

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
                "skipped": False,
                "message": msg,
            }
        )
    return results
