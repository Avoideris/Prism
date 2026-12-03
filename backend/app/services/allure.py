"""Allure 报告生成服务。

策略（以平台执行记录为规范源 + 渐进增强）：
1. **以 `record.logs` 为规范源重建**：`record.logs` 是平台自己的执行记录（真用例名、真步骤、
   真请求/响应/断言/提取），对所有引擎（pytest / 线程 / direct）都在、都一致。把它顺序铺成
   allure-results——用例与步骤按累计耗时**顺序排布**（不让所有用例都盖在报告生成的同一刻，
   那样 Allure 时间轴/趋势全是假的），每步再把请求/响应/断言/提取作为附件带上。
2. **执行期 pytest-results 只作 logs 缺失时的兜底**：装了 allure-pytest 且走 pytest 引擎
   （workers=1）时，pytest 执行当时也会往 `record-{id}/pytest-results/` 写一份 allure-results。
   但本平台的执行夹具（runner/test_atp_cases.py）**没调任何 allure-pytest API**，那份结果因此
   **无语义**——用例名是 `test_atp_case[...]` 这类 pytest 节点 id、无步骤、还把整坨 ExecItem
   repr 抖成参数。拿它当源，报告就与测试内容对不上。故仅在 `record.logs` 缺失（崩在落库前等
   罕见情形）时才退回它，聊胜于无。
3. **有 JRE 就出官方 HTML**：allure CLI 是 Java 应用，找到 JRE（JAVA_HOME / PATH / 随测试
   工具装的便携 JRE）就 `allure generate` 出官方报告；找不到（或 generate 失败）则降级页
   **自报家门**——明写"这不是官方 Allure、为什么、怎么补"，绝不冒充。

allure-results 格式参考：每个测试用例一个 `<uuid>-result.json`，附件为同目录 `<uuid>-attachment.<ext>`。
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import time
import uuid
from html import escape
from typing import Any

from app.core.child_env import build_child_env

# 报告根目录（相对后端工作目录）。main.py 会把此目录挂载到 /allure-reports，
# 因此 html_url 必须以 /allure-reports/ 前缀，否则前端打开会 404。
ALLURE_ROOT = os.path.join("reports_output", "allure")
# 静态挂载点（与 main.py 中的 app.mount 名称保持一致）
ALLURE_MOUNT = "/allure-reports"


def pytest_results_dir(record_id: int) -> str:
    """allure-pytest 执行期原生结果目录（仅 pytest 引擎 workers=1 时有）。

    注意：本平台执行夹具没调 allure-pytest API，这里的结果**无语义**（用例名是
    `test_atp_case[...]` 节点 id、无步骤、ExecItem repr 当参数），只在 `record.logs`
    缺失时作兜底源，别把它当"真结果"优先——规范源是 `record.logs`（见模块 docstring）。

    **单一来源**：exec_engine 执行时把 `--alluredir` 指到这里，事后取兜底也从这里读。
    两处若各写各的路径，兜底会扑空。
    """
    return os.path.join(ALLURE_ROOT, f"record-{record_id}", "pytest-results")


def purge_report(record_id: int) -> None:
    """删执行记录时清掉该 record 的**整个** allure 目录（含执行期 pytest-results）。

    与 `html_report.purge_report` 对称，供 `execution.delete_record` 调用：父级（执行记录）
    都没了，整棵 `record-{id}` 树都该走，pytest-results 也不例外。DB 行已删，故 rmtree
    `ignore_errors=True` 不抬异常（锁定文件也不能让删记录失败）。
    """
    shutil.rmtree(os.path.join(ALLURE_ROOT, f"record-{record_id}"), ignore_errors=True)


def purge_generated_report(record_id: int) -> None:
    """删**单条 allure 报告行**时，只清为它生成的产物：results/（重建源）+ html/（报告）。

    **保留** pytest-results/——那是执行期 `--alluredir` 写的、归执行记录，不随报告行走
    （执行记录还在，误删了它就再也重建不出兜底源）。子目录名与 `build_allure_report` 里的
    `recon_dir`（results）/ `report_dir`（html）一致。不删空的父目录：pytest-results 在时
    删父会失败，空目录本身无害——保持辅助简单、可预测。
    """
    base = os.path.join(ALLURE_ROOT, f"record-{record_id}")
    for sub in ("results", "html"):
        shutil.rmtree(os.path.join(base, sub), ignore_errors=True)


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


def _find_java_home() -> str | None:
    """找一个可用的 JRE 目录（返回 JAVA_HOME）。allure CLI 是 Java 应用，没 JRE 跑不了。

    顺序：显式 JAVA_HOME → PATH 上的 java → 随测试工具装的便携 JRE（与 allure CLI 同处）。
    """
    # 1) 显式 JAVA_HOME
    jh = os.environ.get("JAVA_HOME")
    if jh and _looks_like_java_home(jh):
        return jh
    # 2) PATH 上的 java：<home>/bin/java(.exe) → 上两级即 JAVA_HOME
    found = shutil.which("java")
    if found:
        home = os.path.dirname(os.path.dirname(found))
        if _looks_like_java_home(home):
            return home
    # 3) 随测试工具装的便携 JRE（与 allure CLI 同处一地，便于整包搬运）
    for pat in (
        r"D:\public_pytest\jdk*",
        r"D:\public_pytest\jre*",
        r"D:\public_pytest\*jre*",
    ):
        for cand in sorted(glob.glob(pat), reverse=True):
            if _looks_like_java_home(cand):
                return cand
    return None


def _looks_like_java_home(path: str) -> bool:
    """一个目录像不像 JAVA_HOME：bin 下有 java(.exe)。"""
    if not path:
        return False
    bindir = os.path.join(path, "bin")
    return os.path.exists(os.path.join(bindir, "java.exe")) or os.path.exists(
        os.path.join(bindir, "java")
    )


def _java_available() -> bool:
    """检测 Java 是否可用（allure CLI 依赖 JRE）。"""
    return _find_java_home() is not None


def _allure_env() -> dict | None:
    """给 allure 子进程的环境：把找到的 JRE 设进 JAVA_HOME 并塞到 PATH 最前面。

    allure.bat 是靠 JAVA_HOME/PATH 去找 java 的——仅本 Python 进程 os.environ 里有没有
    不算数，必须显式传给子进程。没找到 JRE 返回 None（调用方据此走降级页）。
    """
    jh = _find_java_home()
    if not jh:
        return None
    # inherit_system=True：这里跑的是 allure CLI 这个可信二进制，不是用户代码。
    # 它靠 JAVA_HOME/PATH 找 java，对环境的要求杂，逐项甄别的收益小于弄坏它的风险。
    env = build_child_env(inherit_system=True)
    env["JAVA_HOME"] = jh
    env["PATH"] = os.path.join(jh, "bin") + os.pathsep + env.get("PATH", "")
    return env


def _status_to_allure(status: str) -> str:
    """映射内部状态到 allure 状态。"""
    mapping = {
        "passed": "passed",
        "failed": "failed",
        "error": "broken",
        "skipped": "skipped",
    }
    return mapping.get(status, "unknown")


def _attach(results_dir: str, name: str, content: Any) -> dict[str, str]:
    """把一段内容写成 allure 附件文件（落到 results_dir），返回附件描述。

    allure CLI 按附件描述里的 `source`（basename）从 results_dir 把文件拷进报告的数据目录，
    因此附件文件必须与 `-result.json` 同处一地。dict/list 序列化为 JSON（application/json），
    其余按纯文本（text/plain）。文件名用 `-attachment` 后缀，不与 `-result.json` 撞
    （`_has_allure_results` / `_count_results` 只认 `-result.json`）。
    """
    if isinstance(content, (dict, list)):
        body = json.dumps(content, ensure_ascii=False, indent=2)
        ext, mime = "json", "application/json"
    else:
        body = str(content)
        ext, mime = "txt", "text/plain"
    filename = f"{uuid.uuid4()}-attachment.{ext}"
    with open(os.path.join(results_dir, filename), "w", encoding="utf-8") as f:
        f.write(body)
    return {"name": name, "source": filename, "type": mime}


def write_allure_results(
    results: list[dict[str, Any]],
    results_dir: str,
    meta: dict | None = None,
    started_ms: int | None = None,
) -> int:
    """把执行结果（`record.logs`）写为 allure-results JSON 文件（**规范源、默认路径**）。

    每步把请求/响应/断言/提取作为附件带上、失败补 statusDetails，让报告与实际测试内容一致。
    :param results: 每条用例的结果 [{case_id,name,status,duration_ms,steps,error,...}]
    :param results_dir: 输出目录（会被清空重建）
    :param meta: 附加信息（环境、执行人等），写入 environment.properties
    :param started_ms: 执行开始的 epoch 毫秒；用例/步骤据此**顺序排布**。不给则用当前时刻——
        但那只影响绝对起点，相对时间轴仍是真的（各用例首尾相接、步骤在用例内顺序展开）。
    :return: 写入的用例数
    """
    if os.path.exists(results_dir):
        shutil.rmtree(results_dir, ignore_errors=True)
    os.makedirs(results_dir, exist_ok=True)

    base = int(started_ms) if started_ms else int(time.time() * 1000)
    cursor = base  # 用例首尾相接的游标：别让所有用例都盖在同一刻（那样时间轴是假的）
    count = 0
    for r in results:
        if not isinstance(r, dict):
            continue
        duration = int(r.get("duration_ms", 0) or 0)
        start = cursor
        stop = start + duration
        cursor = stop  # 下一条用例从这条结束处接着排

        # 步骤在用例内部也顺序排（各步首尾相接），而不是全压在用例 start 那一刻
        steps = []
        step_cursor = start
        for s in r.get("steps", []) or []:
            if not isinstance(s, dict):
                continue
            sdur = int(s.get("duration_ms", 0) or 0)
            step_obj = {
                "name": s.get("name", "step"),
                "status": _status_to_allure(s.get("status", "unknown")),
                "stage": "finished",
                "start": step_cursor,
                "stop": step_cursor + sdur,
            }
            # 把这一步真正发生了什么带进报告：请求/响应/断言/提取作为 allure 附件，失败再补
            # statusDetails。**仅在字段非空时才加键**——不带 request/response 的步骤（老记录、
            # 时序单测里的纯 name/status 步）产出结构不变，时间轴门禁继续绿。
            atts: list[dict[str, str]] = []
            req = s.get("request")
            if isinstance(req, (dict, list)) and req:
                atts.append(_attach(results_dir, "请求", req))
            resp = s.get("response")
            if isinstance(resp, (dict, list)) and resp:
                atts.append(_attach(results_dir, "响应", resp))
            asserts = s.get("assertions")
            if isinstance(asserts, list) and asserts:
                atts.append(_attach(results_dir, "断言", asserts))
            extractions = s.get("extractions")
            if isinstance(extractions, list) and extractions:
                atts.append(_attach(results_dir, "提取变量", extractions))
            serr = s.get("error")
            if serr:
                atts.append(_attach(results_dir, "错误", str(serr)))
                step_obj["statusDetails"] = {"message": str(serr), "trace": str(serr)}
            if atts:
                step_obj["attachments"] = atts
            steps.append(step_obj)
            step_cursor += sdur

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


def _has_allure_results(d: str) -> bool:
    """目录里有没有真的 allure 结果（至少一个 -result.json）。"""
    if not os.path.isdir(d):
        return False
    try:
        return any(n.endswith("-result.json") for n in os.listdir(d))
    except OSError:
        return False


def _count_results(d: str) -> int:
    try:
        return sum(1 for n in os.listdir(d) if n.endswith("-result.json"))
    except OSError:
        return 0


def generate_html_report(results_dir: str, report_dir: str) -> dict[str, Any]:
    """调用 allure CLI 生成官方 HTML 报告；缺 CLI/JRE 或失败则降级为自报家门的预览页。

    :return: {generated: bool, official: bool, reason: str, report_dir: str}
        official 仅当**真·官方 Allure** 成功产出时为 True。
    """
    cli = _find_allure_cli()
    if not cli:
        return _generate_builtin_report(results_dir, report_dir, "本机未找到 allure CLI")
    env = _allure_env()
    if env is None:
        return _generate_builtin_report(results_dir, report_dir, "本机未检测到 Java 运行环境（JRE）")

    if os.path.exists(report_dir):
        shutil.rmtree(report_dir, ignore_errors=True)

    try:
        proc = subprocess.run(
            [cli, "generate", results_dir, "-o", report_dir, "--clean"],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,  # 关键：把 JAVA_HOME/PATH 传给 allure.bat，否则它自己找不到 java
        )
        if proc.returncode == 0 and os.path.exists(os.path.join(report_dir, "index.html")):
            return {"generated": True, "official": True, "reason": "成功", "report_dir": report_dir}
        return _generate_builtin_report(
            results_dir,
            report_dir,
            f"allure generate 失败：{(proc.stderr or proc.stdout or '')[:200]}",
        )
    except subprocess.TimeoutExpired:
        return _generate_builtin_report(results_dir, report_dir, "allure generate 超时（>120s）")
    except Exception as e:  # noqa: BLE001
        return _generate_builtin_report(results_dir, report_dir, f"Allure CLI 异常：{type(e).__name__}: {e}")


def _generate_builtin_report(results_dir: str, report_dir: str, reason: str) -> dict[str, Any]:
    """没有官方 Allure 时的降级页：**自报家门**，明说这不是官方报告、为什么、怎么补。

    绝不冒充 Allure：标题直书"非官方"，页首一条醒目横幅写清原因与升级办法。冒充的代价是
    用户拿它当官方报告转发/存档，日后发现字段/时间轴对不上——那才是真正的"报告是错误的"。
    """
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
    banner = (
        "<div class='rpt-banner'>⚠ 这<b>不是官方 Allure HTML 报告</b>。"
        f"原因：{escape(reason)}。以下为 Prism 按 allure-results 直接渲染的<b>结果预览</b>——"
        "字段与交互都不等同官方 Allure。装好 Java 运行环境（JRE）后重新生成，即为官方报告。</div>"
    )
    html = """<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>Allure 结果预览（非官方报告）</title>
<style>body{font:14px system-ui;background:#f5f7fb;color:#20242b;margin:0;padding:28px}main{max-width:1080px;margin:auto}h1{margin:0 0 8px}.rpt-banner{background:#fff6e5;border:1px solid #f0c674;border-left:5px solid #e0952a;color:#7a531a;border-radius:10px;padding:12px 16px;margin:0 0 20px;line-height:1.6}.case{background:white;border:1px solid #e3e7ef;border-left:5px solid #8a95a8;border-radius:10px;padding:14px 18px;margin:12px 0;box-shadow:0 2px 8px #17203312}.case.passed{border-left-color:#18a66a}.case.failed,.case.broken{border-left-color:#d84a4a}.badge{display:inline-block;border-radius:999px;background:#eef1f6;padding:3px 10px;color:#4d586b}.case.passed .badge{background:#e4f7ed;color:#087443}.case.failed .badge,.case.broken .badge{background:#fdeaea;color:#a32222}ul{margin:10px 0 0;padding-left:20px;color:#687386}</style>
<main><h1>Allure 结果预览（非官方报告）</h1>""" + banner + "".join(rows) + "</main></html>"
    with open(os.path.join(report_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    return {"generated": True, "official": False, "reason": reason, "report_dir": report_dir}


def build_allure_report(
    record_id: int,
    name: str,
    results: list[dict[str, Any]],
    started_ms: int | None = None,
) -> dict[str, Any]:
    """一站式：选源（优先执行期真结果）→ 生成 HTML（有 JRE 出官方，否则自报家门降级）。

    :return: {
        results_dir,                  # 实际喂给 allure 的源目录
        source: "pytest-results" | "reconstructed-from-logs",
        result_count,
        java: bool,                   # 本机是否有可用 JRE
        html_generated: bool,         # 是否产出了可打开的 index.html（含降级页）
        html_official: bool,          # 是否为真·官方 Allure（False=降级预览页）
        html_reason: str,
        html_url: str | None          # 可经 /allure-reports 访问的相对 URL
    }
    """
    base = os.path.join(ALLURE_ROOT, f"record-{record_id}")
    real_dir = pytest_results_dir(record_id)
    recon_dir = os.path.join(base, "results")
    report_dir = os.path.join(base, "html")

    # 1) 选源：以平台自己的执行记录（record.logs）为**规范源**重建——真用例名 / 真步骤 /
    #    真请求响应 / 断言 / 提取变量，且对所有引擎（pytest / 线程 / direct）一致。
    #    执行期 pytest-results 是本夹具的**无语义机械转储**（用例名是 `test_atp_case[...]`
    #    这种 pytest 节点 id、无步骤、还把整坨 ExecItem repr 抖成参数——test_atp_cases.py
    #    一个 allure-pytest API 都没调），拿它当源报告就与测试内容对不上。因此只在 logs
    #    缺失（崩在落库前等罕见情形）且磁盘上恰有执行期转储时，才退回它兜底、聊胜于无。
    if not results and _has_allure_results(real_dir):
        source_dir = real_dir
        source = "pytest-results"
        count = _count_results(real_dir)
    else:
        count = write_allure_results(
            results,
            recon_dir,
            meta={"record_id": record_id, "name": name},
            started_ms=started_ms,
        )
        source_dir = recon_dir
        source = "reconstructed-from-logs"

    # 2) 生成 HTML
    html = generate_html_report(source_dir, report_dir)

    html_url = None
    if html.get("generated"):
        # report_dir 形如 reports_output/allure/record-1/html
        rel = os.path.relpath(report_dir, ALLURE_ROOT).replace(os.sep, "/")
        html_url = f"{ALLURE_MOUNT}/{rel}/index.html"

    return {
        "results_dir": source_dir.replace(os.sep, "/"),
        "source": source,
        "result_count": count,
        "java": _java_available(),
        "html_generated": bool(html.get("generated")),
        "html_official": bool(html.get("official")),
        "html_reason": html.get("reason", ""),
        "html_url": html_url,
    }
