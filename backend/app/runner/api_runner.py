"""API 用例执行器（基于 pytest + httpx）。

设计要点：
- 用例在独立子进程中执行，避免污染主进程（安全隔离）。
- 前置条件支持 Python 代码 / 引用脚本副本。
- 断言与提取器基于 JSONPath / 正则 / 状态码。
- 结果生成 Allure 兼容目录，供报告模块渲染。

本文件为 MVP 骨架，展示核心执行流程；生产可替换为容器化执行。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class StepResult:
    name: str
    status: str  # passed / failed / error
    request: dict = field(default_factory=dict)
    response: dict = field(default_factory=dict)
    assertions: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    error: str | None = None


@dataclass
class CaseResult:
    case_id: int
    name: str
    status: str = "passed"
    steps: list[StepResult] = field(default_factory=list)
    duration_ms: int = 0
    extracted: dict = field(default_factory=dict)


class ApiCaseRunner:
    """单个 API 用例执行器。"""

    def __init__(
        self,
        base_url: str,
        variables: dict[str, Any] | None = None,
        db_urls: dict[int, str] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.variables = variables or {}
        # db_conn_id -> SQLAlchemy 连接串；db 类型断言据此连被测库跑 SQL（无则 db 断言判失败）
        self.db_urls = db_urls or {}

    def _render(self, text: str | None) -> str | None:
        """简单变量替换：${var}。"""
        if not text:
            return text
        for k, v in self.variables.items():
            text = text.replace("${%s}" % k, str(v))
        return text

    def run(self, case: dict) -> CaseResult:
        """执行单个用例。

        case 结构示例::

            {
              "id": 1, "name": "登录", "method": "POST", "url": "/api/login",
              "request": {"headers": {}, "body": {"user": "admin"}},
              "assertions": [{"type": "status_code", "expected": 200}],
              "extractors": [{"name": "token", "expr": "$.data.token"}]
            }
        """
        result = CaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
        start = time.time()

        # 前置条件（Python 代码）—— 生产需在隔离沙箱中执行
        self._run_precondition(case)

        step = self._do_request(case)
        result.steps.append(step)
        result.status = step.status

        # 提取变量
        if step.status == "passed":
            result.extracted = self._extract(case, step.response)
            self.variables.update(result.extracted)

        result.duration_ms = int((time.time() - start) * 1000)
        return result

    def _run_precondition(self, case: dict) -> None:
        """前置条件执行（进程隔离 + 受限内置）。

        - pre_language=python：在独立子进程执行，stdin/stdout 传 JSON 交换变量，
          子进程受限 `__builtins__`，屏蔽危险操作。结果变量并回 self.variables。
        - pre_language=js/javascript：探测 QuickJS 绑定；未装则记录 skipped 不诈称执行。
        - pre_ref_case_id：在执行链路层（execution._exec_one）先跑引用用例并并入变量，
          runner 内无需感知，只消费 variables。
        """
        from app.runner.precondition import run_pre_js, run_pre_python

        pre = case.get("pre_script")
        lang = (case.get("pre_language") or "python").lower()
        if not pre:
            return
        if lang == "python":
            res = run_pre_python(pre, self.variables)
        elif lang in ("js", "javascript"):
            res = run_pre_js(pre, self.variables)
        else:
            return  # 未知语言，跳过

        # skipped（如 JS 未装 quickjs）：不阻断用例，仅记录警示
        if res.get("skipped"):
            case["_pre_skipped"] = res.get("error", "前置脚本被跳过")
            return
        if not res.get("ok"):
            raise RuntimeError(f"前置条件执行失败: {res.get('error')}")
        # 把沙箱里更新/新增的变量并回 runner，供后续步骤 ${var} 替换与跨用例传递
        new_vars = res.get("variables") or {}
        if isinstance(new_vars, dict):
            self.variables.update(new_vars)

    def _set_var(self, key: str, value: Any) -> None:
        self.variables[key] = value

    def _do_request(self, case: dict) -> StepResult:
        method = case.get("method", "GET").upper()
        url = self.base_url + self._render(case.get("url", ""))
        req = case.get("request", {}) or {}
        headers = req.get("headers", {})
        body = req.get("body")

        step = StepResult(name=case.get("name", ""), status="passed")
        step.request = {"method": method, "url": url, "headers": headers, "body": body}

        start = time.time()
        try:
            with httpx.Client(timeout=30) as client:
                resp = client.request(method, url, headers=headers, json=body)
            step.response = {
                "status_code": resp.status_code,
                "headers": dict(resp.headers),
                "body": self._safe_json(resp),
            }
            step.duration_ms = int((time.time() - start) * 1000)
            step.assertions = self._assert(case, step.response, step.duration_ms)
            if any(a["status"] == "failed" for a in step.assertions):
                step.status = "failed"
        except Exception as e:  # noqa: BLE001
            step.status = "error"
            step.error = str(e)
        return step

    @staticmethod
    def _safe_json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except Exception:  # noqa: BLE001
            return resp.text

    def _assert(self, case: dict, response: dict, duration_ms: int = 0) -> list[dict]:
        """执行断言。

        :param duration_ms: 本次请求耗时，供 rt_lt 类型使用。
        任何取值/比较异常一律判 failed，不向上抛——避免单条断言炸掉整个用例。
        """
        results = []
        for a in case.get("assertions", []) or []:
            a_type = a.get("type")
            expected = a.get("expected")
            passed = False
            db_err: str | None = None
            actual: Any = None

            if a_type == "status_code":
                actual = response["status_code"]
                passed = actual == expected
            elif a_type == "contains":
                actual = json.dumps(response["body"], ensure_ascii=False)
                passed = str(expected) in actual
            elif a_type == "jsonpath":
                actual = self._jsonpath(response["body"], a.get("expr", ""))
                passed = actual == expected
            elif a_type in ("gt", "lt"):
                actual = self._jsonpath(response["body"], a.get("expr", ""))
                passed = self._compare_num(actual, expected, a_type)
            elif a_type == "regex":
                actual = self._as_text(response["body"])
                try:
                    passed = re.search(str(expected), actual) is not None
                except re.error:
                    passed = False  # 非法正则判失败，不抛
            elif a_type == "rt_lt":
                actual = duration_ms
                passed = self._compare_num(actual, expected, "lt")
            elif a_type == "db":
                actual, passed, db_err = self._assert_db(case, a)

            row = {
                "type": a_type, "expected": expected,
                "actual": actual, "status": "passed" if passed else "failed",
            }
            if a_type == "db" and db_err:
                row["error"] = db_err
            results.append(row)
        return results

    @staticmethod
    def _as_text(body: Any) -> str:
        """响应体转文本：对象走 json.dumps，其余直接 str。"""
        if isinstance(body, (dict, list)):
            return json.dumps(body, ensure_ascii=False)
        return str(body)

    @staticmethod
    def _compare_num(actual: Any, expected: Any, op: str) -> bool:
        """数值比较。任一侧不可转 float 即判失败（含 None / 字符串 / 非 JSON body）。"""
        try:
            a = float(actual)
            b = float(expected)
        except (TypeError, ValueError):
            return False
        return a > b if op == "gt" else a < b

    def _assert_db(self, case: dict, a: dict) -> tuple[Any, bool, str | None]:
        """数据库断言：跑 SQL 取首行首列标量值，与 expected 按 op 比对。

        约定断言项：{type:"db", sql:"...", expected:..., op:"eq"/"gt"/"lt"}。
        任一步失败（未绑库 / 驱动未装 / SQL 异常 / 比较类型错）判 failed 并回传 error，
        不向上抛——与既有断言口径一致。
        """
        url = self.db_urls.get(case.get("db_conn_id"))
        if not url:
            return None, False, "用例未绑定数据库连接"
        sql = (a.get("sql") or "").strip()
        if not sql:
            return None, False, "未配置 SQL"
        try:
            from sqlalchemy import create_engine, text
            from sqlalchemy.pool import NullPool
        except Exception as exc:  # noqa: BLE001
            return None, False, f"SQLAlchemy 不可用: {exc}"

        actual: Any = None
        try:
            engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 10})
            try:
                with engine.connect() as conn:
                    row = conn.execute(text(sql)).fetchone()
                    if row is not None:
                        actual = row[0]
            finally:
                engine.dispose()
        except Exception as exc:  # noqa: BLE001 —— 驱动未装 / 连接失败 / SQL 语法错
            return None, False, f"SQL 执行失败: {exc}"

        op = a.get("op") or "eq"
        expected = a.get("expected")
        if op == "eq":
            return actual, str(actual) == str(expected), None
        if op in ("gt", "lt"):
            return actual, self._compare_num(actual, expected, op), None
        return actual, False, f"未知比较运算: {op}"

    def _extract(self, case: dict, response: dict) -> dict:
        out = {}
        for ex in case.get("extractors", []) or []:
            val = self._jsonpath(response["body"], ex.get("expr", ""))
            if val is not None:
                out[ex["name"]] = val
        return out

    @staticmethod
    def _jsonpath(data: Any, expr: str) -> Any:
        """极简 JSONPath：仅支持 $.a.b.c 形式（MVP）。"""
        if not expr.startswith("$"):
            return None
        cur = data
        for part in expr.lstrip("$.").split("."):
            if not part:
                continue
            if isinstance(cur, dict):
                cur = cur.get(part)
            else:
                return None
        return cur
