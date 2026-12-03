"""CI 状态回调：执行完成后把终态 POST 回触发器配的地址。

`POST /ci/trigger` 是同步的，但流水线里"跑完再告诉我"更好用（挂长连接会撞 Jenkins/GitLab 超时）：
回调让 CI 立刻拿到 202 再等平台回推。

与站外通知（`notify.py`）不同：那是给人看的中文，这是给机器看的 JSON，刻意不复用 `send_webhook`
（它的 body 是钉钉/飞书形状）。失败绝不反噬：回调失败只写成文本结果、绝不抛异常
（否则配错的回调地址会把跑完的执行变成 500）。
"""
from __future__ import annotations

import urllib.parse
from typing import Any

import httpx

from app.models.execution import CiTrigger

#: 只允许这两种协议。刻意**不**做内网地址黑名单：回调地址是管理员在平台上手填的
#: （与站外通知的 webhook 同一信任级），而 CI 服务恰恰常常在同一个内网里——
#: 拦内网等于把这个功能废掉。真正的护栏是"只有能改触发器的人能填"。
CALLBACK_SCHEMES = ("http", "https")


def validate_callback_url(url: str | None) -> str | None:
    """写入前校验 → 错误话术；None = 通过。空值合法（= 不回调）。"""
    if url is None or not str(url).strip():
        return None
    u = str(url).strip()
    parts = urllib.parse.urlsplit(u)
    if parts.scheme.lower() not in CALLBACK_SCHEMES:
        return (
            f"回调地址必须是 {' / '.join(CALLBACK_SCHEMES)} 开头的完整 URL"
            f"（收到 {url!r}；只写 `ci.example.com/hook` 会被当成相对路径）"
        )
    if not parts.netloc:
        return f"回调地址缺少主机名，收到 {url!r}"
    return None


def build_payload(
    trigger: CiTrigger,
    *,
    status: str | None,
    record_id: int | None = None,
    result_id: int | None = None,
    total: int | None = None,
    passed: int | None = None,
    failed: int | None = None,
    skipped: int | None = None,
    duration_ms: int | None = None,
    report_html: str | None = None,
) -> dict[str, Any]:
    """回调体。

    键名与 `POST /ci/trigger` 响应里的 `data` **尽量对齐**：同一个流水线里"同步拿结果"
    与"等回调"两种方式看到的键应该一样，否则脚本得写两套解析。

    用例/套件触发填 `record_id`，压测触发填 `result_id`——两者的 id 空间无关
    （见 `services/report_lifecycle.py` 的同款说明），不混成一个键。
    """
    return {
        "trigger": trigger.name,
        "trigger_id": trigger.id,
        "project_id": trigger.project_id,
        "target_type": trigger.target_type,
        "target_id": trigger.target_id,
        "status": status,
        "record_id": record_id,
        "result_id": result_id,
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "duration_ms": duration_ms,
        "report_html": report_html,
    }


async def send_ci_callback(url: str, payload: dict[str, Any]) -> str:
    """POST 回调，返回一句人话结果（成功/失败都返回，不抛）。"""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            code = resp.status_code
    except Exception as exc:  # noqa: BLE001
        return f"回调失败: {type(exc).__name__}: {exc}"
    return f"回调成功（HTTP {code}）"
