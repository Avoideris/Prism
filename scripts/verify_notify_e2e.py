"""站内通知（右上角铃铛收件箱）端到端取证。

证四件事，每件都读**真库**而不是读返回值：
  1. 执行通过 → 铃铛出一条 success；
  2. 执行失败 → 铃铛出一条 failure（图标/颜色分明靠 level 字段）；
  3. 标已读端点真把 read_at 写上、未读数递减，且重复标幂等；
  4. 不存在/别人的条目标不动（返 404）。

刻意走 HTTP 而不是直接调 service：要证的正是"跑完一次真实执行，铃铛里有没有"。
本轮的真 Bug 是 `finalize` 只 flush 不 commit，写锁把 `push_notification` 那条
INSERT 挡到 busy_timeout 后静默失败——直接调 service 时根本不会复现。

顺带也是浏览器门禁 `frontend/scripts/ui-verify/_verify_notify_bell.mjs` 的**造数脚本**：
那支要求库里至少有一条未读执行通知，跑一遍本脚本正好留下一条。

前置：后端 3088 在跑。用法：F:/Prism/venv/Scripts/python.exe scripts/verify_notify_e2e.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:3088/api/v1"
# 按脚本位置定位，别按 cwd：本文件在 scripts/，库在 backend/
DB = str(Path(__file__).resolve().parent.parent / "backend" / "atp_dev.db")
TOKEN: str | None = None
fails: list[str] = []


def call(method: str, path: str, body=None, expect=200):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    data = json.dumps(body).encode() if body is not None else None
    # 本机直连，绕开系统代理（httpx-ignores-os-proxy-bypass 那条坑的同类）
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, data, timeout=180) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def check(label: str, ok: bool, detail: str = ""):
    print(("  [OK]   " if ok else "  [FAIL] ") + label + (f"  -> {detail}" if detail else ""))
    if not ok:
        fails.append(label)


def rows():
    c = sqlite3.connect(DB)
    try:
        return c.execute(
            "SELECT id,user_id,category,level,title,source_id,read_at FROM notifications ORDER BY id"
        ).fetchall()
    finally:
        c.close()


# ---------- 0. 登录 ----------
print("\n== 0. 登录 ==")
st, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
# /auth/login 不套 {code,data} 信封，直接给 access_token
TOKEN = body.get("access_token")
check("登录拿到 token", st == 200 and bool(TOKEN), f"HTTP {st}")
if not TOKEN:
    sys.exit(1)

before = rows()
print(f"  基线：库里已有 {len(before)} 条通知")

# ---------- 1. 跑一个通过用例 ----------
print("\n== 1. 执行通过 → 应出一条 success ==")
st, body = call("POST", "/execution/run", {"case_ids": [5], "name": "E2E-通知-应通过"})
d = body.get("data") or {}
check("执行返回 200", st == 200, f"HTTP {st} {body.get('message')}")
print(f"  记录 #{d.get('record_id')} status={d.get('status')} passed={d.get('passed')} failed={d.get('failed')}")
pass_record, pass_status = d.get("record_id"), d.get("status")

# ---------- 2. 造一个必失败用例并跑 ----------
print("\n== 2. 执行失败 → 应出一条 failure ==")
st, body = call(
    "POST",
    "/design/cases",
    {
        "project_id": 1,
        "name": "E2E-通知-必失败（跑完即删）",
        "case_type": "api",
        "method": "GET",
        "url": "http://127.0.0.1:3088/docs",
        # /docs 明摆着回 200，断言 404 就必失败——比造网络错误稳，不掺连接超时的干扰。
        # assertions 是 JSON **字符串**列（见 CaseCreate schema），不是 list
        "assertions": json.dumps([{"type": "status_code", "expected": 404}]),
    },
)
bad_case = body.get("id") or (body.get("data") or {}).get("id")
# 注意：/design/cases 直接回裸模型，**不套** {code,message,data} 信封（与 /auth/login 同类）。
# 按信封去取 id 会拿到 None，然后整段失败诊断都会偏到"没建成"上去。
check("临时失败用例已建", st in (200, 201) and bool(bad_case), f"HTTP {st} {str(body)[:120]}")

fail_record = fail_status = None
if bad_case:
    st, body = call("POST", "/execution/run", {"case_ids": [bad_case], "name": "E2E-通知-应失败"})
    d = body.get("data") or {}
    check("执行返回 200", st == 200, f"HTTP {st}")
    print(f"  记录 #{d.get('record_id')} status={d.get('status')} passed={d.get('passed')} failed={d.get('failed')}")
    fail_record, fail_status = d.get("record_id"), d.get("status")

# ---------- 3. 读库看通知 ----------
print("\n== 3. 铃铛里到底有没有 ==")
time.sleep(0.5)  # push 是同请求内同步做的，这点余量只为文件系统落盘
after = rows()
new = [r for r in after if r not in before]
print(f"  新增 {len(new)} 条：")
for r in new:
    print(f"    id={r[0]} user={r[1]} {r[2]}/{r[3]} src={r[5]} read={r[6]} | {r[4]}")

check("两次执行各留下一条通知", len(new) == 2, f"实得 {len(new)} 条")
by_src = {r[5]: r for r in new}
if pass_record in by_src:
    check(
        f"通过的那次(#{pass_record})是 success",
        by_src[pass_record][3] == "success" and pass_status == "passed",
        f"level={by_src[pass_record][3]} status={pass_status}",
    )
else:
    check(f"通过的那次(#{pass_record})有通知", False, f"source_id 里没有它：{list(by_src)}")
if fail_record in by_src:
    check(
        f"失败的那次(#{fail_record})是 failure",
        by_src[fail_record][3] == "failure" and fail_status == "failed",
        f"level={by_src[fail_record][3]} status={fail_status}",
    )
else:
    check(f"失败的那次(#{fail_record})有通知", False, f"source_id 里没有它：{list(by_src)}")
check("新通知都是未读", all(r[6] is None for r in new), str([r[6] for r in new]))

# ---------- 4. 读接口 ----------
print("\n== 4. GET /notifications ==")
st, body = call("GET", "/notifications?limit=30")
feed = body.get("data") or {}
items = feed.get("items") or []
unread0 = feed.get("unread")
check("列表返 200 且带 unread", st == 200 and isinstance(unread0, int), f"HTTP {st}")
print(f"  unread={unread0}，items={len(items)} 条，最新一条：{items[0]['title'] if items else '—'}")
check("列表按时间倒序（最新在前）", len(items) < 2 or items[0]["id"] > items[-1]["id"],
      f"首尾 id {items[0]['id'] if items else '-'} / {items[-1]['id'] if items else '-'}")

# ---------- 5. 标已读 ----------
print("\n== 5. POST /notifications/{id}/read ==")
if new:
    target = new[0][0]
    st, body = call("POST", f"/notifications/{target}/read")
    check(f"标 #{target} 已读返 200", st == 200, f"HTTP {st} {body.get('message')}")
    row = [r for r in rows() if r[0] == target][0]
    check("read_at 真写上了", row[6] is not None, str(row[6]))

    st, body = call("GET", "/notifications?limit=30")
    unread1 = (body.get("data") or {}).get("unread")
    check("未读数递减 1", unread1 == unread0 - 1, f"{unread0} -> {unread1}")

    # 幂等：再标一次不该变 read_at，也不该报错
    was = row[6]
    st, _ = call("POST", f"/notifications/{target}/read")
    again = [r for r in rows() if r[0] == target][0][6]
    check("重复标已读幂等", st == 200 and again == was, f"HTTP {st} {was} -> {again}")

# ---------- 6. 越权 ----------
print("\n== 6. 别人的条目标不动 ==")
st, body = call("POST", "/notifications/999999/read")
check("不存在的 id 返 404", st == 404, f"HTTP {st}")

# ---------- 7. 清理 ----------
print("\n== 7. 清理临时数据 ==")
if bad_case:
    st, _ = call("DELETE", f"/design/cases/{bad_case}")
    check(f"临时用例 #{bad_case} 已删", st == 200, f"HTTP {st}")
# 前几轮脚本因为读错 id 位置，建了用例却没删掉，一并扫走
st, body = call("GET", "/design/cases?project_id=1&page_size=200")
# 列表端点回的是**裸数组**，不是 {items:[...]}，也不套信封——三种形状都兜一下
if isinstance(body, list):
    listing = body
else:
    listing = body.get("items") or (body.get("data") or {}).get("items") or []
strays = [c["id"] for c in listing if "E2E-" in (c.get("name") or "") and c["id"] != bad_case]
for cid in strays:
    call("DELETE", f"/design/cases/{cid}")
if strays:
    print(f"  另清掉遗留的 E2E 临时用例：{strays}")

print("\n" + "=" * 60)
print(f"结果：{'全部通过' if not fails else f'{len(fails)} 项失败 -> ' + '; '.join(fails)}")
sys.exit(1 if fails else 0)
