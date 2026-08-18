"""Allure 报告生成服务。

策略（渐进增强，保证任何环境都可用）：
1. 纯 Python 将执行结果写为标准 allure-results JSON（无第三方依赖）。
2. 若检测到 allure CLI + Java 可用，调用 `allure generate` 产出静态 HTML 报告。
3. CLI 不可用时优雅降级：仅保留 allure-results + JSON 摘要，前端仍可展示。

allure-results 格式参考：每个测试用例一个 `<uuid>-result.json`。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from html import escape
from typing import Any


def _find_allure_cli() -> str | None:
    """查找 allure 可执行文件。"""
    found = shutil.which("allure")
    if found:
        return found
    # 常见安装路径回退
    candidates = [
        r"D:\public_pytest\allure-2.42.0\bin\allure",
        r"D:\public_pytest\allure-2.42.0\bin\allure.bat",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def _java_available() -> bool:
    """检测 Java 是否可用（allure CLI 依赖 JRE）。"""
    java_home = os.environ.get("JAVA_HOME")
    if java_home and os.path.exists(os.path.join(java_home, "bin", "java.exe")):
        return True
    return shutil.which("java") is not None


def _status_to_allure(status: str) -> str:
    """映射内部状态到 allure 状态。"""
    mapping = {
        "passed": "passed",
        "failed": "failed",
        "error": "broken",
        "skipped": "skipped",
    }
    return mapping.get(status, "unknown")


def write_allure_results(results: list[dict[str, Any]], results_dir: str, meta: dict | None = None) -> int:
    """把执行结果写为 allure-results JSON 文件。

    :param results: 每条用例的结果 [{case_id,name,status,duration_ms,steps,error,...}]
    :param results_dir: 输出目录（会被清空重建）
    :param meta: 附加信息（环境、执行人等），写入 environment.properties
    :return: 写入的用例数
    """
    if os.path.exists(results_dir):
        shutil.rmtree(results_dir, ignore_errors=True)
    os.makedirs(results_dir, exist_ok=True)

    now_ms = int(time.time() * 1000)
    count = 0
    for r in results:
        if not isinstance(r, dict):
            continue
        duration = int(r.get("duration_ms", 0))
        start = now_ms
        stop = now_ms + duration

        # 步骤映射
        steps = []
        for s in r.get("steps", []) or []:
            if not isinstance(s, dict):
                continue
            steps.append(
                {
                    "name": s.get("name", "step"),
                    "status": _status_to_allure(s.get("status", "unknown")),
                    "stage": "finished",
                    "start": start,
                    "stop": start + int(s.get("duration_ms", 0)),
                }
            )

        status = _status_to_allure(r.get("status", "unknown"))
        result_obj = {
            "uuid": str(uuid.uuid4()),
            "historyId": str(r.get("case_id", uuid.uuid4())),
            "name": r.get("name", "未命名用例"),
            "fullName": f"case_{r.get('case_id', '')}.{r.get('name', '')}",
            "status": status,
            "stage": "finished",
            "start": start,
            "stop": stop,
            "labels": [
                {"name": "suite", "value": (meta or {}).get("suite", "自动化测试")},
                {"name": "framework", "value": "pytest"},
                {"name": "language", "value": "python"},
            ],
            "steps": steps,
        }
        if status in ("failed", "broken") and r.get("error"):
            result_obj["statusDetails"] = {"message": str(r.get("error")), "trace": str(r.get("error"))}

        with open(os.path.join(results_dir, f"{result_obj['uuid']}-result.json"), "w", encoding="utf-8") as f:
            json.dump(result_obj, f, ensure_ascii=False)
        count += 1

    # environment.properties
    if meta:
        with open(os.path.join(results_dir, "environment.properties"), "w", encoding="utf-8") as f:
            for k, v in meta.items():
                f.write(f"{k}={v}\n")

    return count


def generate_html_report(results_dir: str, report_dir: str) -> dict[str, Any]:
    """调用 allure CLI 生成 HTML 报告。

    :return: {generated: bool, reason: str, report_dir: str}
    """
    cli = _find_allure_cli()
    if not cli:
        return _generate_builtin_report(results_dir, report_dir, "未找到 allure CLI，已使用内置 Allure 结果查看器")
    if not _java_available():
        return _generate_builtin_report(
            results_dir,
            report_dir,
            "未检测到 Java 运行环境，已使用内置 Allure 结果查看器",
        )

    if os.path.exists(report_dir):
        shutil.rmtree(report_dir, ignore_errors=True)

    try:
        proc = subprocess.run(
            [cli, "generate", results_dir, "-o", report_dir, "--clean"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode == 0 and os.path.exists(os.path.join(report_dir, "index.html")):
            return {"generated": True, "reason": "成功", "report_dir": report_dir}
        return _generate_builtin_report(
            results_dir,
            report_dir,
            f"allure generate 失败，已使用内置查看器: {proc.stderr[:200] or proc.stdout[:200]}",
        )
    except subprocess.TimeoutExpired:
        return _generate_builtin_report(results_dir, report_dir, "allure generate 超时，已使用内置查看器")
    except Exception as e:  # noqa: BLE001
        return _generate_builtin_report(results_dir, report_dir, f"Allure CLI 异常，已使用内置查看器: {type(e).__name__}: {e}")


def _generate_builtin_report(results_dir: str, report_dir: str, reason: str) -> dict[str, Any]:
    """无 Java/CLI 时生成可直接打开的静态报告，避免只能看到 results 路径。"""
    if os.path.exists(report_dir):
        shutil.rmtree(report_dir, ignore_errors=True)
    os.makedirs(report_dir, exist_ok=True)
    rows: list[str] = []
    for filename in sorted(os.listdir(results_dir)):
        if not filename.endswith("-result.json"):
            continue
        try:
            with open(os.path.join(results_dir, filename), encoding="utf-8") as f:
                item = json.load(f)
        except (OSError, ValueError):
            continue
        status = str(item.get("status", "unknown"))
        badge = {"passed": "通过", "failed": "失败", "broken": "错误", "skipped": "跳过"}.get(status, status)
        steps = "".join(
            f"<li>{escape(str(step.get('name', '步骤')))} · {escape(str(step.get('status', 'unknown')))}</li>"
            for step in item.get("steps", []) or []
        )
        rows.append(
            f"<article class='case {escape(status)}'><h2>{escape(str(item.get('name', '未命名用例')))}</h2>"
            f"<span class='badge'>{escape(badge)}</span><ul>{steps}</ul></article>"
        )
    html = """<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>Allure 报告</title>
<style>body{font:14px system-ui;background:#f5f7fb;color:#20242b;margin:0;padding:28px}main{max-width:1080px;margin:auto}h1{margin:0 0 8px}.hint{color:#697386;margin-bottom:24px}.case{background:white;border:1px solid #e3e7ef;border-left:5px solid #8a95a8;border-radius:10px;padding:14px 18px;margin:12px 0;box-shadow:0 2px 8px #17203312}.case.passed{border-left-color:#18a66a}.case.failed,.case.broken{border-left-color:#d84a4a}.badge{display:inline-block;border-radius:999px;background:#eef1f6;padding:3px 10px;color:#4d586b}.case.passed .badge{background:#e4f7ed;color:#087443}.case.failed .badge,.case.broken .badge{background:#fdeaea;color:#a32222}ul{margin:10px 0 0;padding-left:20px;color:#687386}</style>
<main><h1>Allure 报告</h1><div class='hint'>Prism 内置查看器：标准 allure-results 已生成。安装 Java + Allure CLI 后可切换为官方报告。</div>""" + "".join(rows) + "</main></html>"
    with open(os.path.join(report_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    return {"generated": True, "reason": reason, "report_dir": report_dir}


# 报告根目录（相对后端工作目录）。main.py 会把此目录挂载到 /allure-reports，
# 因此 html_url 必须以 /allure-reports/ 前缀，否则前端打开会 404。
ALLURE_ROOT = os.path.join("reports_output", "allure")
# 静态挂载点（与 main.py 中的 app.mount 名称保持一致）
ALLURE_MOUNT = "/allure-reports"


def build_allure_report(record_id: int, name: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """一站式：写 allure-results，并尝试生成 HTML 报告。

    :return: {
        results_dir, result_count,
        html_generated: bool, html_reason: str,
        html_url: str | None   # 可经 /reports-static 访问的相对 URL
    }
    """
    base = os.path.join(ALLURE_ROOT, f"record-{record_id}")
    results_dir = os.path.join(base, "results")
    report_dir = os.path.join(base, "html")

    # 1) 写标准 allure-results
    count = write_allure_results(
        results,
        results_dir,
        meta={"record_id": record_id, "name": name},
    )

    # 2) 尝试生成 HTML
    html = generate_html_report(results_dir, report_dir)

    html_url = None
    if html.get("generated"):
        # report_dir 形如 reports_output/allure/record-1/html
        rel = os.path.relpath(report_dir, ALLURE_ROOT).replace(os.sep, "/")
        html_url = f"{ALLURE_MOUNT}/{rel}/index.html"

    return {
        "results_dir": results_dir.replace(os.sep, "/"),
        "result_count": count,
        "html_generated": bool(html.get("generated")),
        "html_reason": html.get("reason", ""),
        "html_url": html_url,
    }
