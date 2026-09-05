"""键值对文本解析（headers / params 存储形态的唯一解析口）。

前端两种历史形态都要吃下：
- KV 行数组 `[{key,value,comment}]`（§3.9 接口编辑器的表格视图）
- 裸 Record `{"k":"v"}`（环境 headers、旧用例数据）

调试端点（`api/v1/testdesign.debug_api`）与执行引擎（`services/exec_engine`）
共用本函数，避免两处各写一份解析导致「调试能生效、执行不生效」这类偏移。

两个入口一份实现：`parse_kv_map` 收**文本**（库里存的），`as_kv_map` 收**已解析的
对象**（执行计划里传下来的）。后者不是可选的防御——`dict([{"key":"X-From","value":"v"}])`
不报错，它会安静地变成 `{"key": "value"}`（发出去的头名就叫 key），而带了注释的三键行
则直接 ValueError 炸掉整条用例。两种症状都指不回"接口资产的头没解析"这个真因。
"""
from __future__ import annotations

import json
from typing import Any


def as_kv_map(data: Any) -> dict[str, str]:
    """已解析的 KV 行数组（或裸 Record）→ {key: value}，跳过空 key。

    形状不认（None / 标量 / 元素不是 dict）一律跳过，不抛异常：运行期不因一条脏配置
    炸掉整次执行。
    """
    if isinstance(data, list):
        out: dict[str, str] = {}
        for x in data:
            if not isinstance(x, dict):
                continue
            k = str(x.get("key", "")).strip()
            if k:
                out[k] = str(x.get("value", ""))
        return out
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if str(k).strip()}
    return {}


def parse_kv_map(raw: str | None) -> dict[str, str]:
    """把 KV 行数组（或旧 Record）文本解析为 {key: value}，跳过空 key。

    非法 JSON 一律返回空 dict——运行期不因一条脏配置炸掉整次执行。
    """
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    return as_kv_map(data)
