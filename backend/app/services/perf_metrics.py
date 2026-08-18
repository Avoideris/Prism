"""性能测试被测端指标采集。

基线 §3.15 要求查看「服务器 CPU」等指标。服务器 CPU 需在被测端采集
（如 node_exporter），平台自身无法测，历史实现恒返回 None 属「占位而非真数据」。

此处提供「可配置采集端点」的真实采集：PerfPlan.metrics_url 指向一个返回
JSON 形如 `{"cpu": <0~100>, ...}` 的接口（可由 node_exporter + 简易网关提供），
本模块在压测结束后拉取一次，解析成功则填入 `cpu_used`，否则保持 None 并如实标注。
"""
from __future__ import annotations

from typing import Any

import httpx


def collect_cpu(metrics_url: str | None, *, timeout: float = 3.0) -> float | None:
    """从被测端指标接口拉取 CPU 使用率。

    :return: 0~100 的 CPU 使用率；接口未配置 / 不可达 / 字段缺失时返回 None。
    """
    if not metrics_url:
        return None
    try:
        resp = httpx.get(metrics_url, timeout=timeout)
        resp.raise_for_status()
        data: Any = resp.json()
    except Exception:  # noqa: BLE001
        return None
    if isinstance(data, dict):
        cpu = data.get("cpu")
        if isinstance(cpu, (int, float)):
            return round(float(cpu), 2)
    return None
