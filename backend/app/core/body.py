"""请求体解析（接口资产 ``apis.body`` 存储形态的唯一解析口）。

接口编辑器的 Body 页签有四种类型，存进库的文本形态各不相同（见
``frontend/src/components/api-editor/model.ts::serializeBody``）：

| 页签 | 库里存的 | 该怎么发 |
| --- | --- | --- |
| 无     | ``null``                                   | 不带体 |
| JSON   | 裸 JSON 文本 ``{"a":1}``                   | ``json=`` |
| 表单   | ``{"_t":"form","form":[{key,value},…]}``   | ``data=``（x-www-form-urlencoded） |
| raw    | ``{"_t":"raw","content":"…"}``             | ``content=``（用户明确要原文） |

只有 JSON 那种存的是"就是要发的东西"，另外两种存的是**带类型标记的包装对象**。
不解析就直接 ``json=`` 发出去的话，被测接口收到的是 ``{"_t":"form","form":[…]}``
这种平台内部结构——它不会报"你没解析"，而是回一个语义无关的 400/422，真因
（选了表单/raw）从此不出现在任何一条报文里。

调试端点（``POST /design/apis/debug``）一直是解析的，执行引擎一直不是，于是
"调试能过"与"执行能过"互相证明不了对方。所以这一份放在 ``app.core``：两边共用，
与 ``app.core.kv`` 立 KV 解析单点是同一个理由。

kind 的取值 ``none / json / data / content`` 是**对外契约**：调试响应里的
``request_echo.body_kind`` 直接用它，前端 ``ApiDebugTab`` 按它显示"表单/JSON/原文"。
改名要同步前端。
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
    """把 body 存储文本解析成 ``(kind, data)``，供 httpx 按 kind 选关键字。

    - ``none``    → data 为 None，不带体
    - ``json``    → data 是已解析的对象（dict/list），走 ``json=``
    - ``data``    → data 是 ``{字段: 值}``，走 ``data=``
    - ``content`` → data 是文本，走 ``content=``

    解析不了的文本按 ``content`` 原样发（XML、纯文本、query string 都属于这类），
    Content-Type 不替用户猜——他在 Headers 里怎么写就怎么发。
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
