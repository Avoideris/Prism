"""Allure 报告服务测试（§3.14 · B2）。

用户报的第二件事：「报告管理 allure 报告是错误的」。根子有两条，本文件各钉死一条：

1. **时间是瞎编的**：旧 `write_allure_results` 给每条用例都盖上报告生成时的 `now_ms`，
   所有用例/步骤挤在同一刻——Allure 的时间轴、趋势、耗时全是假的。修法是**顺序排布**：
   用例首尾相接、步骤在用例内顺序展开。`test_sequential_*` 钉这条。

2. **数据源用错 + 冒充官方**：`record.logs` 是平台自己的执行记录（真用例名/步骤/请求响应/
   提取），才是规范源；而执行期 allure-pytest 写到 `record-{id}/pytest-results/` 的那份**无
   语义**——本平台执行夹具没调任何 allure-pytest API，用例名是 `test_atp_case[...]` 节点 id、
   无步骤、还把整坨 ExecItem repr 抖成参数。曾一度反过来"优先真结果"，报告便与测试内容对不上。
   修法：以 logs 为规范源重建、每步带上请求/响应/断言/提取附件（`test_prefer_canonical_logs`
   / `test_reconstruct_attaches_request_response`），pytest-results 仅在 logs 缺失时兜底
   （`test_fallback_to_pytest_results_when_no_logs`）；没 JRE 的降级页**自报家门**、绝不冒充
   （`test_fallback_self_declares`）。

都是纯函数直测（照 test_native_report 的路子），无需异步 client 夹具。涉及
`build_allure_report` 的用例把 CLI 探测强制打成 None，走降级页——这样单测不依赖本机
是否装了 JRE、也不会真去 fork 一个 JVM（真·官方生成留给 scripts/e2e_allure_generate.py）。
"""
from __future__ import annotations

import json
import os

from app.services import allure
from app.services.allure import (
    _find_java_home,
    _java_available,
    _looks_like_java_home,
    _status_to_allure,
    build_allure_report,
    generate_html_report,
    pytest_results_dir,
    write_allure_results,
)


def _case(case_id: int, name: str, status: str, duration: int, steps: list[dict]) -> dict:
    return {
        "case_id": case_id,
        "name": name,
        "status": status,
        "duration_ms": duration,
        "steps": steps,
    }


# ---- 1. 时间顺序排布：不再把所有用例盖在同一刻 ----------------------------------

def test_sequential_case_timing(tmp_path):
    """三条用例应首尾相接：case[i].start == case[i-1].stop，绝不全等于同一个 now。"""
    results = [
        _case(1, "甲", "passed", 100, []),
        _case(2, "乙", "passed", 50, []),
        _case(3, "丙", "failed", 30, []),
    ]
    d = str(tmp_path / "res")
    n = write_allure_results(results, d, started_ms=1_000_000)
    assert n == 3

    objs = []
    for fn in sorted(os.listdir(d)):
        if fn.endswith("-result.json"):
            with open(os.path.join(d, fn), encoding="utf-8") as f:
                objs.append(json.load(f))
    # 按 start 排序后逐条相接
    objs.sort(key=lambda o: o["start"])
    assert objs[0]["start"] == 1_000_000
    assert objs[0]["stop"] == 1_000_100
    assert objs[1]["start"] == 1_000_100  # 接着上一条的 stop，而不是同一个 now
    assert objs[1]["stop"] == 1_000_150
    assert objs[2]["start"] == 1_000_150
    # 三条用例的 start 互不相同（旧 bug 下它们全相等）
    assert len({o["start"] for o in objs}) == 3


def test_sequential_step_timing(tmp_path):
    """一条用例内的步骤也顺序排：step[i].start == step[i-1].stop，且落在用例区间内。"""
    results = [
        _case(
            1,
            "多步",
            "passed",
            90,
            [
                {"name": "s1", "status": "passed", "duration_ms": 30},
                {"name": "s2", "status": "passed", "duration_ms": 60},
            ],
        )
    ]
    d = str(tmp_path / "res")
    write_allure_results(results, d, started_ms=5_000)
    obj = next(
        json.load(open(os.path.join(d, fn), encoding="utf-8"))
        for fn in os.listdir(d)
        if fn.endswith("-result.json")
    )
    steps = obj["steps"]
    assert steps[0]["start"] == 5_000
    assert steps[0]["stop"] == 5_030
    assert steps[1]["start"] == 5_030  # 接着上一步，不是全压在用例 start
    assert steps[1]["stop"] == 5_090
    assert steps[0]["start"] != steps[1]["start"]


def test_status_mapping():
    assert _status_to_allure("passed") == "passed"
    assert _status_to_allure("failed") == "failed"
    assert _status_to_allure("error") == "broken"
    assert _status_to_allure("skipped") == "skipped"
    assert _status_to_allure("weird") == "unknown"


# ---- 2. 数据源：以 record.logs 为规范源重建，logs 缺失才退回 pytest-results 兜底 --------

def _seed_real_pytest_results(root: str, record_id: int, count: int) -> str:
    """伪造一份执行期 allure-pytest 结果目录（含 count 个 -result.json）。

    真实里这些结果是无语义机械转储（`test_atp_case[...]` / 无步骤 / ExecItem repr）；这里给它们
    随便安个名字只是为了让目录"非空"、能被 `_has_allure_results` 识别到，验证兜底选源逻辑。
    """
    d = pytest_results_dir(record_id)  # 依赖 monkeypatch 过的 ALLURE_ROOT
    os.makedirs(d, exist_ok=True)
    for i in range(count):
        with open(os.path.join(d, f"real{i}-result.json"), "w", encoding="utf-8") as f:
            json.dump({"uuid": f"real{i}", "name": f"test_atp_case[x#{i}]", "status": "passed"}, f)
    return d


def test_prefer_canonical_logs(tmp_path, monkeypatch):
    """logs 在场时以 logs 为规范源重建——**即便** pytest-results 目录也存在也不用它。

    这是对早先"优先真结果"的纠偏：那份 pytest-results 是无语义机械转储，用它当源报告就与
    测试内容对不上（用户报的正是这条）。规范源是 `record.logs`。
    """
    monkeypatch.setattr(allure, "ALLURE_ROOT", str(tmp_path))
    monkeypatch.setattr(allure, "_find_allure_cli", lambda: None)  # 强制走降级页，不 fork JVM
    _seed_real_pytest_results(str(tmp_path), 12345, 3)  # 机械转储也在，但不该被选中

    info = build_allure_report(
        record_id=12345,
        name="演示",
        results=[_case(1, "登录用例", "passed", 10, [])],  # 规范源：logs
        started_ms=1_000,
    )
    assert info["source"] == "reconstructed-from-logs"
    assert info["result_count"] == 1
    recon = os.path.join(str(tmp_path), "record-12345", "results")
    assert os.path.isdir(recon)
    # 重建出来的用例名是 logs 里的真名字，不是机械转储的 test_atp_case[...]
    obj = next(
        json.load(open(os.path.join(recon, fn), encoding="utf-8"))
        for fn in os.listdir(recon)
        if fn.endswith("-result.json")
    )
    assert obj["name"] == "登录用例"
    assert "test_atp_case" not in obj["name"]


def test_fallback_to_pytest_results_when_no_logs(tmp_path, monkeypatch):
    """logs 缺失（崩在落库前等罕见情形）且磁盘有执行期转储时：退回 pytest-results 兜底。"""
    monkeypatch.setattr(allure, "ALLURE_ROOT", str(tmp_path))
    monkeypatch.setattr(allure, "_find_allure_cli", lambda: None)
    real_dir = _seed_real_pytest_results(str(tmp_path), 12345, 3)

    info = build_allure_report(record_id=12345, name="演示", results=[], started_ms=1_000)
    assert info["source"] == "pytest-results"
    assert info["result_count"] == 3
    # 兜底目录没被 rmtree 掉，文件数不变；也没冒出重建目录
    assert sum(1 for n in os.listdir(real_dir) if n.endswith("-result.json")) == 3
    assert not os.path.isdir(os.path.join(str(tmp_path), "record-12345", "results"))


def test_reconstruct_when_no_real(tmp_path, monkeypatch):
    """没有执行期转储、logs 在场：按 logs 重建，source=reconstructed-from-logs。"""
    monkeypatch.setattr(allure, "ALLURE_ROOT", str(tmp_path))
    monkeypatch.setattr(allure, "_find_allure_cli", lambda: None)

    info = build_allure_report(
        record_id=67890,
        name="演示",
        results=[_case(1, "甲", "passed", 10, []), _case(2, "乙", "failed", 5, [])],
        started_ms=1_000,
    )
    assert info["source"] == "reconstructed-from-logs"
    assert info["result_count"] == 2
    assert os.path.isdir(os.path.join(str(tmp_path), "record-67890", "results"))


def test_reconstruct_attaches_request_response(tmp_path):
    """重建时每步把请求/响应/断言/提取带成 allure 附件，失败步补 statusDetails——
    这是"报告与测试内容一致"的核心：官方 Allure 据此在每步下展示真实报文。"""
    passed_step = {
        "name": "管理员登录", "status": "passed", "duration_ms": 1204,
        "request": {"method": "POST", "url": "http://h/login", "body": {"u": "admin"}},
        "response": {"status_code": 200, "body": {"ok": True}},
        "assertions": [],  # 空 → 不产生「断言」附件
        "extractions": [{"name": "access_token", "value": "tok"}],
        "error": None,
    }
    failed_step = {
        "name": "校验状态码", "status": "failed", "duration_ms": 8,
        "assertions": [{"ok": False, "expect": 200, "actual": 500}],
        "error": "期望 200 实际 500",
    }
    results = [
        _case(1, "测试", "passed", 1204, [passed_step]),
        _case(2, "会失败", "failed", 8, [failed_step]),
    ]
    d = str(tmp_path / "res")
    write_allure_results(results, d, started_ms=1_000)

    objs = {
        json.load(open(os.path.join(d, fn), encoding="utf-8"))["name"]:
        json.load(open(os.path.join(d, fn), encoding="utf-8"))
        for fn in os.listdir(d) if fn.endswith("-result.json")
    }
    # 通过用例：请求/响应/提取三项附件，assertions 空所以没有「断言」附件；无 statusDetails
    st_ok = objs["测试"]["steps"][0]
    names_ok = [a["name"] for a in st_ok.get("attachments", [])]
    assert names_ok == ["请求", "响应", "提取变量"]
    assert "statusDetails" not in st_ok
    # 附件文件真落盘，且内容含关键串（登录 URL / 提取的变量名）
    src = {a["name"]: a["source"] for a in st_ok["attachments"]}
    req_body = open(os.path.join(d, src["请求"]), encoding="utf-8").read()
    assert "http://h/login" in req_body and "admin" in req_body
    extr_body = open(os.path.join(d, src["提取变量"]), encoding="utf-8").read()
    assert "access_token" in extr_body
    # 失败用例：有「断言」「错误」附件，且该步 statusDetails.message 带上 error
    st_bad = objs["会失败"]["steps"][0]
    names_bad = [a["name"] for a in st_bad.get("attachments", [])]
    assert "断言" in names_bad and "错误" in names_bad
    assert st_bad["statusDetails"]["message"] == "期望 200 实际 500"


# ---- 3. 降级页自报家门，绝不冒充官方 Allure ------------------------------------

def test_fallback_self_declares(tmp_path):
    """没 CLI/JRE 时的降级页：标题写「非官方」、横幅写「不是官方 Allure」+ 原因，类名 rpt-banner。"""
    res_dir = str(tmp_path / "res")
    write_allure_results([_case(1, "甲", "passed", 10, [])], res_dir, started_ms=1)
    rep_dir = str(tmp_path / "html")
    out = allure._generate_builtin_report(res_dir, rep_dir, "本机未检测到 Java 运行环境（JRE）")

    assert out["generated"] is True
    assert out["official"] is False  # 关键：降级页绝不标 official
    html = open(os.path.join(rep_dir, "index.html"), encoding="utf-8").read()
    assert "非官方" in html
    assert "不是官方 Allure" in html
    assert "本机未检测到 Java 运行环境（JRE）" in html  # 原因据实写出
    assert "rpt-banner" in html  # 与 native/pytest 共用外壳的横幅类名


def test_generate_html_without_cli_is_unofficial(tmp_path, monkeypatch):
    """没 allure CLI 时 generate_html_report 走降级页，official=False 但 generated=True。"""
    monkeypatch.setattr(allure, "_find_allure_cli", lambda: None)
    res_dir = str(tmp_path / "res")
    write_allure_results([_case(1, "甲", "passed", 10, [])], res_dir, started_ms=1)
    out = generate_html_report(res_dir, str(tmp_path / "html"))
    assert out["generated"] is True and out["official"] is False


# ---- 4. Java 发现的自洽（机器无关断言） -----------------------------------------

def test_java_available_matches_find():
    """_java_available 就是 _find_java_home 是否为 None 的镜像——两处别各判各的。"""
    assert _java_available() == (_find_java_home() is not None)


def test_found_java_home_looks_valid():
    """若本机找得到 JRE，那个目录必须真像个 JAVA_HOME（bin 下有 java），且 env 带得上。"""
    jh = _find_java_home()
    if jh is None:
        # 本机没 JRE：_allure_env 必须返回 None（调用方据此走降级页）
        assert allure._allure_env() is None
        return
    assert _looks_like_java_home(jh)
    env = allure._allure_env()
    assert env is not None
    assert env["JAVA_HOME"] == jh
    assert os.path.join(jh, "bin") in env["PATH"]


def test_looks_like_java_home_rejects_junk(tmp_path):
    assert _looks_like_java_home("") is False
    assert _looks_like_java_home(str(tmp_path)) is False  # 没有 bin/java
