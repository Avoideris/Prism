"""请求体解析（接口资产 apis.body 存储形态的唯一解析口）。

接口编辑器 Body 页签四种类型，库里存储形态各异（见 frontend serializeBody）：
  无 → null（不带体）；JSON → 裸 JSON 文本（json=）；
  表单 → {"_t":"form","form":[...]}（data=）；raw → {"_t":"raw","content":"…"}（content=）。
只有 JSON 存的是"要发的东西"，另两种是带类型标记的包装对象。不解析直接 json= 发出去，
被测接口收到平台内部结构、回一个语义无关的 400/422，真因不出现在任何报文里。
调试端点一直解析、执行引擎一直不解析，故放 app.core 两边共用。
kind 取值 none/json/data/content 是对外契约（调试响应 request_echo.body_kind、前端 ApiDebugTab 用它），改名要同步前端。
"""
from __future__ import annotations

import json
from typing import Any

# httpx 的关键字名，同时也是前端 BODY_KIND_LABEL 的键
KIND_NONE = "none"
KIND_JSON = "json"
KIND_DATA = "data"
KIND_CONTENT = "content"


def parse_body_payload(raw: str | None) -> tuple[str, Any]:
    """把 body 存储文本解析成 (kind, data)，供 httpx 按 kind 选关键字。

    - none → data None，不带体；json → 已解析对象，走 json=；
    - data → {字段: 值}，走 data=；content → 文本，走 content=。
    解析不了的文本按 content 原样发（XML、纯文本、query string），Content-Type 不替用户猜。
    """
    if not raw or not raw.strip():
        return (KIND_NONE, None)
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return (KIND_CONTENT, raw)  # 非 JSON → raw 文本
    if isinstance(data, dict) and "_t" in data:
        t = data.get("_t")
        if t == "json":
            try:
                return (KIND_JSON, json.loads(data.get("content", "") or "{}"))
            except Exception:  # noqa: BLE001
                # JSON 页签里手写的东西不合法：原样发出去，让被测系统的报错指向真正的内容
                return (KIND_CONTENT, data.get("content", ""))
        if t == "form":
            rows = data.get("form", []) or []
            d = {
                str(r.get("key", "")).strip(): str(r.get("value", ""))
                for r in rows
                if isinstance(r, dict) and str(r.get("key", "")).strip()
            }
            return (KIND_DATA, d)
        if t == "raw":
            return (KIND_CONTENT, data.get("content", ""))
        # 未知 _t：别当 JSON 体把平台内部结构发出去
        return (KIND_CONTENT, json.dumps(data, ensure_ascii=False))
    if isinstance(data, (dict, list)):
        return (KIND_JSON, data)
    return (KIND_CONTENT, raw)
