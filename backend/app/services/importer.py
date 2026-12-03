"""接口导入解析器：cURL / OpenAPI(Swagger) / Postman / YApi / ApiFox。

将不同来源转换为统一的接口结构，供接口管理模块建模块树。
- cURL、OpenAPI(JSON/YAML) 真解析。
- Postman Collection v2.1 JSON 真解析（递归处理子目录）。
- YApi 导出 JSON 真解析（含 data[] 接口流）。
- ApiFox 私有 JSON（含 apiDetail[]）真解析；ApiFox 导出 OpenAPI 走 openapi 分支。
"""
from __future__ import annotations

import json
import shlex
from typing import Any

_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
_PARSE_ERRORS = (AttributeError, IndexError, TypeError, ValueError, RecursionError)


def _safe_parse(parser, spec: dict) -> list[dict[str, Any]]:
    try:
        return parser(spec)
    except _PARSE_ERRORS:
        return []


def parse_curl(curl_cmd: str) -> dict[str, Any]:
    """解析单条 cURL 命令为接口结构。"""
    tokens = shlex.split(curl_cmd.replace("\\\n", " "))
    method = "GET"
    url = ""
    headers: dict[str, str] = {}
    body: Any = None

    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ("curl",):
            pass
        elif t in ("-X", "--request"):
            i += 1
            method = tokens[i].upper()
        elif t in ("-H", "--header"):
            i += 1
            k, _, v = tokens[i].partition(":")
            headers[k.strip()] = v.strip()
        elif t in ("-d", "--data", "--data-raw", "--data-binary"):
            i += 1
            raw = tokens[i]
            try:
                body = json.loads(raw)
            except Exception:  # noqa: BLE001
                body = raw
            if method == "GET":
                method = "POST"
        elif not t.startswith("-") and (t.startswith("http") or not url):
            url = t
        i += 1

    return {
        "name": url.split("?")[0].rsplit("/", 1)[-1] or "接口",
        "method": method,
        "path": url,
        "headers": headers,
        "body": body,
        "source": "curl",
    }


def parse_openapi(spec: dict) -> list[dict[str, Any]]:
    """解析 OpenAPI/Swagger 文档为接口列表，按 tag 分组模块。"""
    apis: list[dict[str, Any]] = []
    paths = spec.get("paths", {})
    for path, methods in paths.items():
        for method, op in methods.items():
            if method.lower() not in ("get", "post", "put", "delete", "patch"):
                continue
            tags = op.get("tags", ["默认分组"])
            apis.append(
                {
                    "name": op.get("summary") or op.get("operationId") or path,
                    "method": method.upper(),
                    "path": path,
                    "module": tags[0] if tags else "默认分组",
                    "params": op.get("parameters", []),
                    "source": "openapi",
                }
            )
    return apis


# ==================== Postman ====================
def parse_postman(spec: dict) -> list[dict[str, Any]]:
    """解析 Postman Collection（v2.1/v2.0）为接口列表，按文件夹分组模块。

    递归处理嵌套 item（文件夹）。
    """
    apis: list[dict[str, Any]] = []

    def _req_to_api(item: dict, module: str) -> None:
        req = item.get("request")
        if not req:
            return
        # request.url 可能是 str 或 dict（含 raw）
        url_obj = req.get("url")
        if isinstance(url_obj, dict):
            url = url_obj.get("raw", "")
            path = "/" + "/".join(url_obj.get("path", []) or [])
        else:
            url = url_obj or ""
            path = url.split("?")[0] or "/"
        method = (req.get("method") or "GET").upper()
        # body
        body = None
        body_raw = req.get("body", {})
        if isinstance(body_raw, dict):
            raw = body_raw.get("raw")
            if raw:
                mode = body_raw.get("mode")
                if mode == "urlencoded":
                    try:
                        body = dict(p.split("=", 1) for p in raw.split("&") if "=" in p)
                    except Exception:  # noqa: BLE001
                        body = raw
                else:
                    try:
                        body = json.loads(raw)
                    except Exception:  # noqa: BLE001
                        body = raw
        headers = {}
        for h in req.get("header", []) or []:
            if isinstance(h, dict) and h.get("key"):
                headers[h["key"]] = h.get("value", "")
        apis.append(
            {
                "name": item.get("name") or path,
                "method": method,
                "path": path,
                "url": url,
                "module": module or "默认分组",
                "headers": headers,
                "body": body,
                "source": "postman",
            }
        )

    def _walk(items: list, parent_folder: str) -> None:
        for it in items or []:
            # 有 request → 接口；有 item → 子文件夹
            if "request" in it and it.get("request") is not None:
                _req_to_api(it, parent_folder)
            elif "item" in it:
                sub = it.get("name") or parent_folder or "默认分组"
                _walk(it.get("item", []), sub)

    # 顶层有时带 info/item，也兼容裸 item[]
    top_items = spec.get("item", []) if isinstance(spec, dict) else []
    # 集合名作为顶层模块（若有）
    top_folder = ""
    info = spec.get("info") if isinstance(spec, dict) else None
    if isinstance(info, dict) and info.get("name"):
        top_folder = info["name"]
    _walk(top_items, top_folder)
    return apis


# ==================== YApi ====================
def parse_yapi(spec: dict) -> list[dict[str, Any]]:
    """解析 YApi 导出 JSON 为接口列表。

    YApi 接口导出常见两种结构：
    - 单接口：{path, method, title, req_headers, req_query, req_body_type, res_body, catid, ...}
    - 列表导出：{name, data: [ {接口...}, ... ]}
    兼容均按 catid/分类名分组模块。
    """
    apis: list[dict[str, Any]] = []
    records = spec.get("data") if isinstance(spec.get("data"), list) else None
    if records is None:
        # 裸单接口或裸列表？若含 path+method 视为单接口
        if isinstance(spec, dict) and "path" in spec and "method" in spec:
            records = [spec]
        elif isinstance(spec.get("list"), list):
            records = spec["list"]
        else:
            records = []
    for r in records or []:
        method = str(r.get("method") or "get").upper()
        path = r.get("path") or "/"
        catname = r.get("catname") or r.get("catid") or "默认分组"
        headers = {h.get("name"): h.get("value", "") for h in (r.get("req_headers") or []) if isinstance(h, dict)}
        # body：YApi 的 req_body_other 是 JSON Schema 字符串
        body = None
        raw_body = r.get("req_body_other")
        if raw_body:
            try:
                body = json.loads(raw_body) if isinstance(raw_body, str) else raw_body
            except Exception:  # noqa: BLE001
                body = raw_body
        # query 参数
        params = [
            {"name": q.get("name"), "value": q.get("example", "")}
            for q in (r.get("req_query") or [])
            if isinstance(q, dict)
        ]
        apis.append(
            {
                "name": r.get("title") or path,
                "method": method,
                "path": path,
                "url": path,
                "module": str(catname),
                "headers": headers,
                "body": body,
                "params": params,
                "source": "yapi",
            }
        )
    return apis


# ==================== ApiFox ====================
def parse_apifox(spec: dict) -> list[dict[str, Any]]:
    """解析 ApiFox 导出为接口列表。

    ApiFox 私有导出 JSON 形如 {apiDetail:[{api:{method,path,name,...},folder,...}]}
    含父子分组：apiDetail[].api.path / method / name；分组由 folder 或 categoryId。
    若含 paths（ApiFox 导出 OpenAPI），请走 openapi 分支。
    """
    apis: list[dict[str, Any]] = []
    items = spec.get("apiDetail") or []
    if not isinstance(items, list):
        return []
    for it in items:
        api = it.get("api") or it
        method = str(api.get("method") or api.get("requestMethod") or "get").upper()
        path = api.get("path") or api.get("url") or "/"
        if isinstance(path, list):
            path = "/" + "/".join(str(p) for p in path)
        name = api.get("name") or api.get("summary") or path
        folder = it.get("folder") or it.get("categoryId") or it.get("parentFolderName")
        apis.append(
            {
                "name": name,
                "method": method,
                "path": path,
                "url": path,
                "module": str(folder) if folder else "默认分组",
                "headers": {},
                "body": None,
                "source": "apifox",
            }
        )
    return apis


def detect_and_parse(content: str, content_type: str = "auto") -> list[dict[str, Any]]:
    """自动识别来源并解析。

    :param content: 文本内容（cURL 命令 / JSON / YAML）
    :param content_type: auto / curl / openapi / postman / yapi / apifox
    """
    text = content.strip()
    if content_type == "curl" or (content_type == "auto" and text.startswith("curl ")):
        try:
            return [parse_curl(text)]
        except _PARSE_ERRORS:
            return []

    def _try_json_or_yaml(text: str):
        # JSON 优先
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            pass
        try:
            import yaml  # type: ignore

            obj = yaml.safe_load(text)
            return obj
        except Exception:  # noqa: BLE001
            return None

    def _to_dict(spec):
        return spec if isinstance(spec, dict) else None

    # 显式指定来源
    if content_type in {"openapi", "postman", "yapi", "apifox"}:
        spec = _to_dict(_try_json_or_yaml(text) or {})
        if spec is None:
            return []
        if content_type == "openapi" and "paths" in spec:
            return _safe_parse(parse_openapi, spec)
        if content_type == "postman":
            return _safe_parse(parse_postman, spec)
        if content_type == "yapi":
            return _safe_parse(parse_yapi, spec)
        if content_type == "apifox":
            # ApiFox 导出 OpenAPI 时走 openapi；含 apiDetail 走私有解析
            if "apiDetail" in spec:
                return _safe_parse(parse_apifox, spec)
            if "paths" in spec:
                return _safe_parse(parse_openapi, spec)
            return _safe_parse(parse_apifox, spec)

    # auto：按 JSON/YAML 内容嗅探
    spec = _to_dict(_try_json_or_yaml(text))
    if isinstance(spec, dict):
        if "paths" in spec:  # OpenAPI（含 ApiFox 导出的 OpenAPI）
            return _safe_parse(parse_openapi, spec)
        if "apiDetail" in spec:  # ApiFox 私有
            return _safe_parse(parse_apifox, spec)
        if "item" in spec or (isinstance(spec.get("info"), dict) and "item" in spec):
            return _safe_parse(parse_postman, spec)
        if "data" in spec or "path" in spec or "list" in spec:
            return _safe_parse(parse_yapi, spec)

    return []

