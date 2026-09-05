"""Allure 真·官方生成的 E2E 取证（§3.14 · B2）。

单测（tests/test_allure_report.py）为了机器无关，把 CLI 探测打成 None、只验降级路径的逻辑；
真正「装了 JRE 就能出官方 Allure」这条，光靠单测证明不了——必须真 fork 一个 JVM、真跑
`allure generate`，再验产出的是**官方 Allure SPA** 而不是我们自己的降级预览页。这条脚本干这个。

验四件事：
  1. 本机确实找得到 allure CLI + JRE（找不到就大声跳过，不红——这条专验真 JVM 路径）；
  2. `generate_html_report` 对一份手搓的 allure-results 真跑出 index.html，且 official=True；
  3. 产出目录带官方 Allure 的骨架（app.js + data/ 之类），index.html **不含**「非官方」字样；
  4. `build_allure_report` 端到端（本轮纠偏的核心）：喂一份带真步骤的 `record.logs`，同时在磁盘
     上预置一份"无语义机械转储"式的 pytest-results；断言选源=reconstructed-from-logs，且真 JVM
     产出的**官方报告里出现 logs 的真用例名/步骤名/请求报文**、**不含**那份机械转储的标记——
     即「以 record.logs 为规范源、报告与测试内容一致」这条主链通。再验 logs 缺失时回落兜底。

不依赖后端 3088：直接调服务层 + 真 JVM，自成一体。
用法（backend 目录下）：F:/Prism/venv/Scripts/python.exe scripts/e2e_allure_generate.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid

# 让脚本能 import app.*：把 backend 根目录（scripts 的上一级）塞进 sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import allure
from app.services.allure import (
    _find_allure_cli,
    _find_java_home,
    build_allure_report,
    generate_html_report,
    pytest_results_dir,
    write_allure_results,
)

failures: list[str] = []


def ok(msg: str) -> None:
    print("  OK  ", msg)


def bad(msg: str) -> None:
    print("  FAIL", msg)
    failures.append(msg)


def _write_result(d: str, name: str, status: str) -> None:
    os.makedirs(d, exist_ok=True)
    u = uuid.uuid4().hex
    obj = {
        "uuid": u,
        "historyId": u,
        "name": name,
        "fullName": f"e2e.{name}",
        "status": status,
        "stage": "finished",
        "start": 1_700_000_000_000,
        "stop": 1_700_000_000_500,
        "labels": [{"name": "suite", "value": "E2E"}],
        "steps": [{"name": "step", "status": status, "stage": "finished",
                   "start": 1_700_000_000_000, "stop": 1_700_000_000_200}],
    }
    with open(os.path.join(d, f"{u}-result.json"), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def _looks_official(report_dir: str) -> bool:
    """官方 Allure 产出的骨架：app.js + data/ 目录（降级页只有一个 index.html）。"""
    has_appjs = os.path.exists(os.path.join(report_dir, "app.js"))
    has_data = os.path.isdir(os.path.join(report_dir, "data"))
    return has_appjs or has_data


def _report_contains(report_dir: str, needle: str) -> bool:
    """整份报告产出目录里（递归、含 data/ 下的用例 JSON 与拷进来的附件）有没有某个串。

    官方 Allure 把用例名/步骤名写进 data/test-cases/*.json、把附件内容拷到 data/attachments/*，
    所以真用例名与请求报文都能在产出树里搜到。用 ASCII 标记搜，避开 JSON 里非 ASCII 是否被
    \\u 转义的不确定性。
    """
    for root, _, files in os.walk(report_dir):
        for fn in files:
            try:
                with open(os.path.join(root, fn), encoding="utf-8", errors="ignore") as f:
                    if needle in f.read():
                        return True
            except OSError:
                continue
    return False


def main() -> int:
    cli = _find_allure_cli()
    jh = _find_java_home()
    print(f"allure CLI: {cli or '(未找到)'}")
    print(f"JAVA_HOME : {jh or '(未找到)'}")
    if not cli or not jh:
        print("\n本机没有 allure CLI 或 JRE —— 这条 E2E 专验真 JVM 生成，跳过（不判红）。")
        print("要跑它：装好 Temurin JRE（或设 JAVA_HOME）+ allure CLI 后重试。")
        return 0

    workdir = tempfile.mkdtemp(prefix="allure-e2e-")
    try:
        # ---- 1+2+3. 手搓 allure-results → 真跑 allure generate → 验官方产出 ----
        res_dir = os.path.join(workdir, "results")
        _write_result(res_dir, "登录成功", "passed")
        _write_result(res_dir, "越权被拒", "passed")
        _write_result(res_dir, "超时用例", "broken")
        rep_dir = os.path.join(workdir, "html")

        out = generate_html_report(res_dir, rep_dir)
        print(f"generate_html_report → {out}")
        if not out.get("generated"):
            bad("allure generate 没产出 index.html")
        elif not out.get("official"):
            bad(f"真 JVM 在场却没出官方报告（退成了降级页）：{out.get('reason')}")
        else:
            ok("真 JVM + allure generate 产出了官方报告")

        index = os.path.join(rep_dir, "index.html")
        if not os.path.exists(index):
            bad("产出目录里没有 index.html")
        else:
            html = open(index, encoding="utf-8").read()
            if "非官方" in html or "不是官方 Allure" in html:
                bad("产出的是我们的降级预览页，不是官方 Allure（index.html 含「非官方」字样）")
            else:
                ok("index.html 不含「非官方」字样（不是降级页）")
            if _looks_official(rep_dir):
                ok("产出目录带官方 Allure 骨架（app.js / data/）")
            else:
                bad(f"产出目录没有官方 Allure 骨架：{sorted(os.listdir(rep_dir))[:8]}")

        # ---- 4. build_allure_report 端到端：以 record.logs 为规范源，报告与测试内容一致 ----
        # 把 ALLURE_ROOT 临时指到工作目录，别污染真的 reports_output
        real_root = allure.ALLURE_ROOT
        allure.ALLURE_ROOT = os.path.join(workdir, "allure-root")
        try:
            rec_id = 987654
            # 磁盘上预置一份"无语义机械转储"式的 pytest-results（用例名是 test_atp_case[...] 那种）。
            # 带独特 ASCII 标记，用来证明它**没有**被选作报告源。
            _write_result(pytest_results_dir(rec_id), "PRISM-MECH-DUMP test_atp_case[x#0]", "passed")
            # 规范源：record.logs——真用例名 + 真步骤 + 真请求/响应/提取（都埋 ASCII 标记便于搜）
            logs = [{
                "case_id": 1, "name": "PRISM-E2E-CASE 端到端登录", "status": "passed",
                "duration_ms": 1204,
                "steps": [{
                    "name": "PRISM-E2E-STEP 调登录接口", "status": "passed", "duration_ms": 1204,
                    "request": {"method": "POST", "url": "http://echo.local/login",
                                "body": {"u": "admin"}},
                    "response": {"status_code": 200, "body": {"ok": True}},
                    "assertions": [], "extractions": [{"name": "access_token", "value": "tok"}],
                    "error": None,
                }],
            }]
            info = build_allure_report(
                record_id=rec_id, name="端到端", results=logs, started_ms=1_700_000_000_000,
            )
            print(f"build_allure_report → {info}")
            if info.get("source") != "reconstructed-from-logs":
                bad(f"应以 record.logs 为规范源，实际 source={info.get('source')}")
            else:
                ok("build_allure_report 选源=reconstructed-from-logs（以平台执行记录为规范源）")
            if not info.get("html_official"):
                bad(f"端到端主链没出官方报告：{info.get('html_reason')}")
            else:
                ok("端到端：logs 重建 + 真 JVM → 官方 Allure（html_official=True）")

            # 官方报告里必须出现 logs 的真用例名/步骤名/请求报文，且**不含**那份机械转储的标记
            rep4 = os.path.join(allure.ALLURE_ROOT, f"record-{rec_id}", "html")
            if _report_contains(rep4, "PRISM-E2E-CASE"):
                ok("官方报告含 logs 的真用例名（PRISM-E2E-CASE）")
            else:
                bad("官方报告里找不到 logs 的真用例名——报告没反映测试内容")
            if _report_contains(rep4, "PRISM-E2E-STEP"):
                ok("官方报告含 logs 的真步骤名（PRISM-E2E-STEP）")
            else:
                bad("官方报告里找不到真步骤名——步骤没进报告")
            if _report_contains(rep4, "echo.local"):
                ok("官方报告含请求报文（附件 echo.local/login 被拷进报告）")
            else:
                bad("官方报告里找不到请求报文——每步的请求/响应附件没生效")
            if _report_contains(rep4, "PRISM-MECH-DUMP"):
                bad("官方报告里出现了机械转储的标记——pytest-results 被误当成了源")
            else:
                ok("官方报告不含机械转储标记（pytest-results 没被误用，正是纠偏点）")
            if not info.get("java"):
                bad("java 标志应为 True（本机有 JRE）")

            # ---- 兜底：logs 缺失（results=[]）且磁盘有转储时，回落 pytest-results ----
            rec_id2 = 987655
            _write_result(pytest_results_dir(rec_id2), "PRISM-FALLBACK", "passed")
            info2 = build_allure_report(
                record_id=rec_id2, name="兜底", results=[], started_ms=1_700_000_000_000,
            )
            if info2.get("source") == "pytest-results":
                ok("logs 缺失时回落 pytest-results 兜底（source=pytest-results）")
            else:
                bad(f"logs 缺失时应回落兜底，实际 source={info2.get('source')}")
        finally:
            allure.ALLURE_ROOT = real_root
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print()
    if failures:
        print(f"未通过（{len(failures)}）：")
        for f in failures:
            print("  - " + f)
        return 1
    print("通过：本机 JRE + allure CLI 在场时，真 JVM 生成的是官方 Allure；")
    print("      build_allure_report 以 record.logs 为规范源，官方报告与测试内容一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
