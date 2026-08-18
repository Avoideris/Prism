"""键值对文本解析（headers / params 存储形态的唯一解析口）。

前端两种历史形态都要吃下：
- KV 行数组 `[{key,value,comment}]`（§3.9 接口编辑器的表格视图）
- 裸 Record `{"k":"v"}`（环境 headers、旧用例数据）

调试端点（`api/v1/testdesign.debug_api`）与执行引擎（`services/exec_engine`）
共用本函数，避免两处各写一份解析导致「调试能生效、执行不生效」这类偏移。
"""
from __future__ import annotations

import json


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
