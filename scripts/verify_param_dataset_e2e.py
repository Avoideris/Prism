"""参数化数据（§3.7）端到端取证：真起的 3088 后端 + 真 pytest 执行。

覆盖计划 §六.4 的断言点：数据集 CRUD、CSV 导入预览、SQL 守卫、用例绑定、
执行后总数=行数、行未启用→skipped、预期失败→不计 failed、被绑定时删除报 409。

跑法：cd backend && python ../scripts/verify_param_dataset_e2e.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:3088/api/v1"
DATASET_NAME = "参数化演示_登录"
CASE_NAME = "参数化演示_登录用例"

_failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(("  [OK]   " if ok else "  [FAIL] ") + label + (f"  <- {detail}" if detail and not ok else ""))
    if not ok:
        _failures.append(label + (f" ({detail})" if detail else ""))


def call(method: str, path: str, body=None, token: str | None = None):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:  # 4xx/5xx 也要能断言
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, raw


def unwrap(payload):
    """后端多数接口回 {code,message,data} 信封，少数直回模型。"""
    if isinstance(payload, dict) and "data" in payload and "code" in payload:
        return payload["data"]
    return payload


def main() -> int:
    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    token = (body or {}).get("access_token") if isinstance(body, dict) else None
    if not token:
        print(f"登录失败（{status}）：{body}")
        return 2
    print("登录成功\n")

    _, projects = call("GET", "/projects", token=token)
    items = unwrap(projects)
    if isinstance(items, dict):
        items = items.get("items") or items.get("list") or []
    if not items:
        print("没有项目，无法验证")
        return 2
    pid = items[0]["id"]
    print(f"项目：{items[0]['name']} (id={pid})\n")

    # ---- 清理上一轮遗留（先删用例：数据集被绑定时删除会被 409 拦住）----------
    _, old_cases = call("GET", f"/design/cases?project_id={pid}", token=token)
    old_items = unwrap(old_cases)
    if isinstance(old_items, dict):
        old_items = old_items.get("items") or []
    for c in old_items or []:
        if c["name"] == CASE_NAME:
            call("DELETE", f"/design/cases/{c['id']}", token=token)
    _, existing = call("GET", f"/config/param-datasets?project_id={pid}", token=token)
    for ds in unwrap(existing) or []:
        if ds["name"].startswith(DATASET_NAME):
            call("DELETE", f"/config/param-datasets/{ds['id']}", token=token)

    # ---- 1. 建数据集：3 行，第 2 行不启用，第 3 行预期失败 ------------------
    print("1) 数据集 CRUD")
    status, body = call(
        "POST",
        "/config/param-datasets",
        {
            "project_id": pid,
            "name": DATASET_NAME,
            "description": "端到端取证用：admin 正确/停用/错密码三行",
            "source": "manual",
            "columns": [
                {"name": "username", "description": "账号"},
                {"name": "pwd", "description": "密码"},
            ],
            "rows": [
                {"values": {"username": "admin", "pwd": "admin123"}, "enabled": True, "note": "正常登录"},
                {"values": {"username": "ghost", "pwd": "x"}, "enabled": False, "note": "本轮不跑"},
                {
                    "values": {"username": "admin", "pwd": "wrong-password"},
                    "enabled": True,
                    "expect_fail": True,
                    "note": "已知会 401",
                },
            ],
        },
        token=token,
    )
    ds = unwrap(body)
    check("创建数据集", status == 200 and isinstance(ds, dict) and "id" in ds, f"{status} {body}")
    if not isinstance(ds, dict) or "id" not in ds:
        return 1
    ds_id = ds["id"]
    check("后端补齐行 id", [r["id"] for r in ds["rows"]] == [1, 2, 3], str([r.get("id") for r in ds["rows"]]))

    _, listing = call("GET", f"/config/param-datasets?project_id={pid}", token=token)
    row = next((d for d in unwrap(listing) or [] if d["id"] == ds_id), None)
    check("列表回列名与行数", bool(row) and row["column_names"] == ["username", "pwd"] and row["row_count"] == 3, str(row))
    check("列表回启用行数", bool(row) and row["enabled_row_count"] == 2, str(row and row.get("enabled_row_count")))

    status, body = call(
        "POST",
        "/config/param-datasets",
        {"project_id": pid, "name": DATASET_NAME, "columns": [{"name": "a"}], "rows": []},
        token=token,
    )
    check("同项目重名被拒", status >= 400, str(status))

    status, body = call(
        "POST",
        "/config/param-datasets",
        {"project_id": pid, "name": "非法列名测试", "columns": [{"name": "${bad}"}], "rows": []},
        token=token,
    )
    check("非法列名被拒", status >= 400, str(status))

    # ---- 2. CSV / JSON 导入预览 -------------------------------------------
    print("\n2) 导入预览")
    status, body = call(
        "POST",
        "/config/param-datasets/parse",
        {"format": "csv", "text": "username,pwd\nu1,p1\nu2,p2\n"},
        token=token,
    )
    parsed = unwrap(body)
    check(
        "CSV 解析出 2 列 2 行",
        status == 200
        and [c["name"] for c in parsed["columns"]] == ["username", "pwd"]
        and [r["values"]["username"] for r in parsed["rows"]] == ["u1", "u2"],
        f"{status} {parsed}",
    )
    status, body = call(
        "POST",
        "/config/param-datasets/parse",
        {"format": "json", "text": '[{"username":"j1","pwd":1},{"username":"j2"}]'},
        token=token,
    )
    parsed = unwrap(body)
    check(
        "JSON 解析并补齐缺列/转文本",
        status == 200
        and parsed["rows"][0]["values"]["pwd"] == "1"
        and parsed["rows"][1]["values"].get("pwd") == "",
        f"{status} {parsed}",
    )

    # ---- 3. SQL 守卫 -------------------------------------------------------
    print("\n3) SQL 取数守卫")
    # 守卫必须在**连库之前**就拒掉，所以连接指向的库通不通都无所谓；
    # 本项目没有连接就借别的项目的（preview-sql 只按 db_conn_id 取连接串）。
    conn_list = []
    for scan_pid in [pid] + [p["id"] for p in items if p["id"] != pid]:
        _, conns = call("GET", f"/config/db-connections?project_id={scan_pid}", token=token)
        conn_list = unwrap(conns) or []
        if conn_list:
            break
    if conn_list:
        cid = conn_list[0]["id"]
        status, body = call(
            "POST",
            "/config/param-datasets/preview-sql",
            {"db_conn_id": cid, "sql": "DELETE FROM users", "limit": 5},
            token=token,
        )
        got = unwrap(body) or {}
        err = got.get("error") or ""
        check("DELETE 被守卫拒掉（且未连库）", "DELETE" in err and not got.get("rows"), f"{status} {got}")
        status, body = call(
            "POST",
            "/config/param-datasets/preview-sql",
            {"db_conn_id": cid, "sql": "SELECT 1 AS n; DROP TABLE users", "limit": 5},
            token=token,
        )
        got = unwrap(body) or {}
        err = got.get("error") or ""
        check("多语句被守卫拒掉", "多语句" in err, f"{status} {got}")
        status, body = call(
            "POST",
            "/config/param-datasets/preview-sql",
            {"db_conn_id": cid, "sql": "  -- 注释里写 delete\n  SELECT 1 AS n", "limit": 5},
            token=token,
        )
        got = unwrap(body) or {}
        # 库通不通不确定，这里只断言「守卫放行了」——错误若有也不该是守卫的话术
        check("注释后的 SELECT 被放行", "已被拒绝" not in (got.get("error") or ""), f"{status} {got}")
    else:
        print("  [skip] 全库没有数据库连接，SQL 守卫改由 backend/tests 覆盖")

    # ---- 4. 建用例并绑定 ---------------------------------------------------
    print("\n4) 用例绑定")
    status, body = call(
        "POST",
        "/design/cases",
        {
            "project_id": pid,
            "name": CASE_NAME,
            "case_type": "api",
            "method": "POST",
            "url": "http://127.0.0.1:3088/api/v1/auth/login",
            "request": json.dumps({"body": '{"username":"${username}","password":"${pwd}"}'}),
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
        },
        token=token,
    )
    case = unwrap(body)
    check("创建用例", status == 200 and isinstance(case, dict) and "id" in case, f"{status} {body}")
    if not isinstance(case, dict) or "id" not in case:
        return 1
    case_id = case["id"]

    status, body = call(
        "PUT",
        f"/design/cases/{case_id}",
        {"param_dataset_id": ds_id, "param_row_ids": None},
        token=token,
    )
    saved = unwrap(body)
    check("绑定写库并回读", status == 200 and saved.get("param_dataset_id") == ds_id, f"{status} {saved}")

    status, body = call("DELETE", f"/config/param-datasets/{ds_id}", token=token)
    msg = json.dumps(body, ensure_ascii=False)
    check("被绑定时删除报 409 并点名用例", status == 409 and CASE_NAME in msg, f"{status} {msg}")

    # ---- 5. 真执行 --------------------------------------------------------
    print("\n5) 执行（真 pytest）")
    status, body = call(
        "POST",
        "/execution/run",
        {"name": "参数化端到端取证", "case_ids": [case_id], "workers": 1},
        token=token,
    )
    run = unwrap(body) or {}
    results = run.get("results") or []
    check("总数 = 数据行数 3", run.get("total") == 3, f"total={run.get('total')} {run.get('results') and len(results)}")
    names = [r.get("name", "") for r in results]
    check("结果名带 [数据集:行标签]", all(f"[{DATASET_NAME}:" in n for n in names), str(names))
    by_row = {r.get("name", ""): r for r in results}

    disabled = [r for n, r in by_row.items() if "本轮不跑" in n or "行2" in n]
    check(
        "第 2 行（未启用）记 skipped",
        len(disabled) == 1 and disabled[0]["status"] == "skipped",
        str([(n, r["status"]) for n, r in by_row.items()]),
    )
    xfail = [r for r in results if r.get("param_xfail")]
    check(
        "第 3 行（预期失败）实际失败但不计 failed",
        len(xfail) == 1 and xfail[0]["status"] == "skipped" and run.get("failed") == 0,
        f"xfail={[(r['status'], r.get('error')) for r in xfail]} failed={run.get('failed')}",
    )
    check("第 1 行通过", run.get("passed") == 1, f"passed={run.get('passed')}")
    check("跳过计数 = 2", run.get("skipped") == 2, f"skipped={run.get('skipped')}")
    notes = run.get("notes") or []
    check("计划期提示非空（说明按数据集展开）", bool(notes), str(notes))
    print("\n  --- 执行明细 ---")
    for r in results:
        print(f"  {r.get('status'):8} {r.get('name')}")
        if r.get("error"):
            print(f"           {r['error'][:160]}")
        if r.get("param_note"):
            print(f"           NOTE {r['param_note'][:160]}")
    for n in notes:
        print(f"  note: {n}")

    # ---- 6. 行勾选生效 ----------------------------------------------------
    print("\n6) 行勾选")
    call("PUT", f"/design/cases/{case_id}", {"param_dataset_id": ds_id, "param_row_ids": "[1]"}, token=token)
    _, body = call(
        "POST", "/execution/run", {"name": "参数化端到端取证-只跑第1行", "case_ids": [case_id], "workers": 1}, token=token
    )
    run2 = unwrap(body) or {}
    check("只勾第 1 行 → 只跑 1 项且通过", run2.get("total") == 1 and run2.get("passed") == 1, str(run2.get("total")))

    # ---- 7. 空数据集不静默跑一次 -----------------------------------------
    print("\n7) 空数据集")
    _, body = call(
        "POST",
        "/config/param-datasets",
        {"project_id": pid, "name": DATASET_NAME + "_空", "source": "manual", "columns": [{"name": "x"}], "rows": []},
        token=token,
    )
    empty = unwrap(body)
    call("PUT", f"/design/cases/{case_id}", {"param_dataset_id": empty["id"], "param_row_ids": None}, token=token)
    _, body = call(
        "POST", "/execution/run", {"name": "参数化端到端取证-空数据集", "case_ids": [case_id], "workers": 1}, token=token
    )
    run3 = unwrap(body) or {}
    res3 = (run3.get("results") or [{}])[0]
    check(
        "绑空数据集 → 1 条 skipped 且理由写明",
        run3.get("total") == 1 and res3.get("status") == "skipped" and bool(res3.get("error")),
        f"{run3.get('total')} {res3.get('status')} {res3.get('error')}",
    )
    print(f"  理由：{res3.get('error')}")

    # 复原绑定，方便浏览器里直接看
    call("PUT", f"/design/cases/{case_id}", {"param_dataset_id": ds_id, "param_row_ids": None}, token=token)
    call("DELETE", f"/config/param-datasets/{empty['id']}", token=token)

    print(f"\n浏览器验收入口：数据管理 → 参数化数据 → {DATASET_NAME}；用例「{CASE_NAME}」→ 参数化数据页签")
    print()
    if _failures:
        print(f"❌ {len(_failures)} 项不通过：")
        for f in _failures:
            print("  - " + f)
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
