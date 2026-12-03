"""变量引用与内置函数的真机自检：造临时项目 → 建变量 → 调试端点发几次 → 核对回声。

验的是五件事，且都只能在真机上验：
1. `GET /design/builtins` 清单条目数与注册表一致（端点真的接上了）。
2. 调试端点的**请求回声**里，`${uid}` 变成了变量真值、`{{$timestamp}}` 变成了十位数字
   —— 界面上「请求地址 / 请求参数」显示的就是这份数据。
3. 写错的占位符**一律拒发**（§5.33）：`ok=false`、`unresolved` 点名是哪个、状态码为空、
   耗时 0（真的一个字节都没发）。
4. `\\${…}` 转义是唯一出口：不拦、不替换，被测系统收到干净的 `${…}`。
5. **一次发送 = 一个求值作用域**（§5.34）：`${$uuid}` 写在几个字段就是同一个值、
   `#a`/`#b` 是两个实例、`${$md5(${$timestampMs})}` 摘的是送出去那个毫秒、
   两次发送之间不串（这条只有真机能验——同进程内两次 HTTP 请求走的是两条独立的作用域）。

打的是后端自己的 `/health`，不依赖任何外部服务。只碰自己造的项目，跑完即删。
走 urllib + 空 ProxyHandler：本机系统代理会把 127.0.0.1 也代走（回的 502 里写的却是
目标地址），curl 有 --noproxy，Python 得自己关。
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3088/api/v1"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def main() -> int:
    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    checks: list[tuple[str, bool, str]] = []

    # ---- 1. 内置函数清单 ----
    status, cat = call("GET", "/design/builtins", token=tok)
    groups = cat["data"] if status == 200 else []
    items = [i for g in groups for i in g["items"]]
    print(f"清单 {status}: {len(groups)} 组 / {len(items)} 个函数")
    for g in groups:
        print(f"    {g['group']}: " + "、".join(i["usage"] for i in g["items"]))
    checks.append(("清单端点可用且非空", status == 200 and len(items) >= 18, f"{len(items)} 个"))
    checks.append((
        "每条都有写法/说明/示例",
        all(i["usage"] and i["description"] and i["example"] for i in items),
        "",
    ))

    # ---- 2. 临时项目 + 全局变量 ----
    status, proj = call(
        "POST", "/projects", {"name": "【自检】变量与内置函数_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"\n临时项目 id={pid}")
    call("POST", "/config/variables",
         {"project_id": pid, "name": "uid", "value": "42", "scope": "global"}, tok)
    call("POST", "/config/variables",
         {"project_id": pid, "name": "健康路径", "value": "/health", "scope": "global"}, tok)

    # ---- 3. 调试端点：path / params / headers 三处都塞占位符（全部命中，应当真发出去） ----
    status, res = call("POST", "/design/apis/debug", {
        "project_id": pid,
        "method": "GET",
        "path": "http://127.0.0.1:3088${健康路径}",
        "params": json.dumps([
            {"key": "uid", "value": "${uid}"},
            {"key": "ts", "value": "{{$timestamp}}"},
            {"key": "rid", "value": "${$uuidNoDash}"},
            {"key": "mix", "value": "u${uid}-${$randomInt(7,7)}"},
            {"key": "esc", "value": "\\${uid}"},
        ]),
        "headers": json.dumps([{"key": "X-Trace", "value": "${$md5(${uid})}"}]),
    }, tok)
    echo = (res or {}).get("request") or {}
    got = echo.get("params") or {}
    print(f"\n调试 {status}: ok={res.get('ok')} 状态={res.get('status')} 耗时={res.get('elapsed_ms')}ms")
    print(f"    请求地址: {echo.get('url')}")
    for k, v in got.items():
        print(f"    {k} = {v}")
    print(f"    X-Trace = {(echo.get('headers') or {}).get('X-Trace')}")
    print(f"    响应体: {json.dumps(res.get('body'), ensure_ascii=False)[:120]}")

    import hashlib

    checks += [
        ("请求打通（后端自己的 /health）", res.get("ok") is True and res.get("status") == 200, str(res.get("error") or "")),
        ("回声里有请求地址", bool(echo.get("url")), ""),
        ("path 里的 ${健康路径} 替换成了真值", echo.get("url") == "http://127.0.0.1:3088/health", str(echo.get("url"))),
        ("params 的 ${uid} → 42", got.get("uid") == "42", str(got.get("uid"))),
        ("params 的 {{$timestamp}} → 十位数字", bool(re.fullmatch(r"\d{10}", got.get("ts") or "")), str(got.get("ts"))),
        ("params 的 ${$uuidNoDash} → 32 位十六进制", bool(re.fullmatch(r"[0-9a-f]{32}", got.get("rid") or "")), str(got.get("rid"))),
        ("变量与内置函数可混排", got.get("mix") == "u42-7", str(got.get("mix"))),
        # 转义：不替换、不拦，反斜杠不出现在发出去的值里（测模板类接口全靠这条）
        ("转义 \\${uid} 原样发出且没拦", got.get("esc") == "${uid}", repr(got.get("esc"))),
        ("请求头里的嵌套 ${$md5(${uid})} 生效",
         (echo.get("headers") or {}).get("X-Trace") == hashlib.md5(b"42").hexdigest(),
         str((echo.get("headers") or {}).get("X-Trace"))),
    ]

    # ---- 3b. 写错名字 → 拒发（§5.33）。把字面量发出去只会换回一个语义无关的 4xx ----
    status, bad = call("POST", "/design/apis/debug", {
        "project_id": pid,
        "method": "GET",
        "path": "http://127.0.0.1:3088/health",
        "params": json.dumps([
            {"key": "typo", "value": "${没这个变量}"},
            {"key": "fn", "value": "${$randomInteger}"},
            {"key": "ok", "value": "${uid}"},
        ]),
    }, tok)
    unresolved = (bad or {}).get("unresolved") or []
    bad_echo = (bad or {}).get("request") or {}
    print(f"\n拒发 {status}: ok={bad.get('ok')} 状态={bad.get('status')} 耗时={bad.get('elapsed_ms')}ms")
    print(f"    unresolved = {unresolved}")
    print(f"    报文 = {bad.get('error')}")
    checks += [
        ("未命中时 ok=false", bad.get("ok") is False, repr(bad.get("ok"))),
        # 状态码为空 + 耗时 0 是"真的没发"的可观测证据：发过再判错的话这两项不会是这样
        ("未命中时没有状态码、耗时为 0",
         bad.get("status") is None and bad.get("elapsed_ms") == 0,
         f"status={bad.get('status')} elapsed={bad.get('elapsed_ms')}"),
        ("unresolved 点名写错的变量名", "${没这个变量}" in unresolved, str(unresolved)),
        ("unresolved 点名写错的函数名", "${$randomInteger}" in unresolved, str(unresolved)),
        ("写对的那个不进 unresolved（不许连累邻居）",
         not any("uid" in t for t in unresolved), str(unresolved)),
        ("报文里写明了怎么转义", "\\${" in (bad.get("error") or ""), str(bad.get("error"))),
        # 拒发也给回声：界面上「本来要发送的内容」显示它，替换到哪一步断的一目了然
        ("拒发时仍带请求回声", bool(bad_echo.get("url")), str(bad_echo.get("url"))),
    ]

    # ---- 3c. 一次发送 = 一个求值作用域（§5.34）。同值/加后缀/跨次不串 ----
    # 用户的原始形态：captcha 里带 uuid、另一个字段单送 uuid，两处必须同值。
    def send_scope():
        _s, r = call("POST", "/design/apis/debug", {
            "project_id": pid,
            "method": "GET",
            "path": "http://127.0.0.1:3088/health",
            "params": json.dumps([
                {"key": "captcha", "value": "TruckWeight@${$uuid}"},
                {"key": "uuid", "value": "${$uuid}"},
                {"key": "uuid2", "value": "{{$uuid}}"},   # 换个壳仍是同一次调用
                {"key": "a", "value": "${$uuid#a}"},      # 加后缀 = 另一个实例
                {"key": "b", "value": "${$uuid#b}"},
                {"key": "ts", "value": "${$timestampMs}"},
                {"key": "sign", "value": "${$md5(${$timestampMs})}"},
            ]),
            "headers": json.dumps([{"key": "X-Req-Id", "value": "${$uuid}"}]),
        }, tok)
        e = (r or {}).get("request") or {}
        return e.get("params") or {}, (e.get("headers") or {}).get("X-Req-Id")

    scope, hdr_uuid = send_scope()
    scope2, _ = send_scope()
    print("\n求值作用域（§5.34）:")
    for k in ("captcha", "uuid", "uuid2", "a", "b", "ts", "sign"):
        print(f"    {k} = {scope.get(k)}")
    print(f"    X-Req-Id = {hdr_uuid}")
    print(f"    第二次发送的 uuid = {scope2.get('uuid')}")
    one = scope.get("uuid") or ""
    checks += [
        ("同一次发送里 ${$uuid} 两个字段同值",
         bool(one) and scope.get("captcha") == f"TruckWeight@{one}", f"{scope.get('captcha')} vs {one}"),
        ("${} 与 {{}} 两种壳算同一次调用", scope.get("uuid2") == one, f"{scope.get('uuid2')} vs {one}"),
        ("请求头与请求体跨字段共用同一个值", hdr_uuid == one, f"{hdr_uuid} vs {one}"),
        ("#a / #b 是两个不同实例",
         scope.get("a") != scope.get("b") and scope.get("a") != one and scope.get("b") != one,
         f"a={scope.get('a')} b={scope.get('b')}"),
        # 签名类：摘的必须是送出去那个毫秒。反面症状全落在被测系统身上（验签恒失败）
        ("${$md5(${$timestampMs})} 摘的是送出去那个毫秒",
         bool(scope.get("ts")) and scope.get("sign") == hashlib.md5((scope.get("ts") or "").encode()).hexdigest(),
         f"ts={scope.get('ts')} sign={scope.get('sign')}"),
        # 作用域不许泄漏到下一次：参数化跑 N 行会拿到 N 个相同 uuid，撞唯一约束
        ("两次发送拿到不同的 uuid（作用域不跨请求）",
         bool(scope2.get("uuid")) and scope2.get("uuid") != one, f"{scope2.get('uuid')} vs {one}"),
    ]

    # ---- 4. 不给 project_id 时：内置函数照样生效；用户变量则一律拒发 ----
    status, res2 = call("POST", "/design/apis/debug", {
        "method": "GET",
        "path": "http://127.0.0.1:3088/health",
        "params": json.dumps([{"key": "ts", "value": "${$timestamp}"}]),
    }, tok)
    got2 = ((res2 or {}).get("request") or {}).get("params") or {}
    status, res3 = call("POST", "/design/apis/debug", {
        "method": "GET",
        "path": "http://127.0.0.1:3088/health",
        "params": json.dumps([{"key": "uid", "value": "${uid}"}]),
    }, tok)
    print(f"\n不带 project_id: ts={got2.get('ts')!r} / ${{uid}} → ok={res3.get('ok')} {res3.get('unresolved')}")
    checks += [
        ("无项目上下文时内置函数仍生效",
         res2.get("ok") is True and bool(re.fullmatch(r"\d{10}", got2.get("ts") or "")),
         str(got2.get("ts"))),
        ("无项目上下文时用户变量拒发（拿不到变量表就是未命中）",
         res3.get("ok") is False and "${uid}" in ((res3 or {}).get("unresolved") or []),
         str((res3 or {}).get("unresolved"))),
    ]

    # ---- 5. 收尾：删掉临时项目 ----
    status, _ = call("DELETE", f"/projects/{pid}", token=tok)
    checks.append(("临时项目已删除", status == 200, f"HTTP {status}"))

    print()
    passed = True
    for name, ok, detail in checks:
        print(("  [OK] " if ok else "  [!!] ") + name + (f" —— {detail}" if detail and not ok else ""))
        passed = passed and ok
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
