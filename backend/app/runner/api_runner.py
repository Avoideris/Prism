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
        apis: dict[int, dict] | None = None,
        env_headers: dict[str, str] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.variables = variables or {}
        self.temp_variables: dict[str, Any] = {}
        # db_conn_id -> SQLAlchemy 连接串；db 类型断言据此连被测库跑 SQL（无则 db 断言判失败）
        self.db_urls = db_urls or {}
        # api_id -> 接口定义模板（method/path/headers/params/body）；api_steps 步骤据此组装请求
        self.apis = apis or {}
        # 环境级默认请求头（§3.6）：每个请求都带，但优先级最低——接口资产 /
        # 步骤 / 用例的同名头覆盖它。在 _do_request 单点合并，多步与单请求两条路径同时覆盖。
        self.env_headers = env_headers or {}

    def _render(self, text: str | None) -> str | None:
        """简单变量替换：${var}。"""
        if not text:
            return text
        merged = {**self.variables, **self.temp_variables}
        for k, v in merged.items():
            text = text.replace("${%s}" % k, str(v)).replace("{{%s}}" % k, str(v))
        return text

    def run(self, case: dict) -> CaseResult:
        """执行单个用例。

        - 若含 ``api_steps``（多步编排）：按序执行每一步，每步自带接口引用、
          断言、提取器；变量在步骤间透传（前一步提取并入 self.variables，
          后一步 ${var} 替换）。用例状态 = 任一步 failed/error 即 failed。
        - 否则（单请求兜底）：用 case.method/url/request/assertions/extractors 跑一次请求。
        """
        result = CaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
        start = time.time()
        self.temp_variables = {}
        # 参数化数据驱动（§3.7）：本次迭代的数据行以**用例级**变量注入，${k} 可直接引用。
        # 刻意不进 self.variables——那是跨用例共享的，参数行漏进去会污染后续用例。
        self.temp_variables.update(case.get("param_values") or {})

        # 前置条件（Python 代码）—— 生产需在隔离沙箱中执行
        self._run_precondition(case)

        steps_def = case.get("api_steps") or []
        if steps_def:
            self._run_steps(case, steps_def, result)
        else:
            step = self._do_request(case)
            result.steps.append(step)
            result.status = step.status
            # 提取变量
            if step.status == "passed":
                result.extracted = self._extract(case, step.response)
                self._store_extracted(case.get("extractors") or [], result.extracted)

        result.duration_ms = int((time.time() - start) * 1000)
        return result

    def _run_steps(self, case: dict, steps_def: list[dict], result: CaseResult) -> None:
        """执行多步接口编排。

        每步结构：{title?, api_id:int, request?:{method?,url?,headers?,params?,body?},
                   assertions:[...], extractors:[...]}
        历史 api_ids:[int] 只取第一条兼容；请求模板来源优先级：step.request 显式字段 > api_id 对应接口定义 > case 兜底。
        每步用 result 聚合：任一步 failed/error → 用例 failed；变量逐步透传。
        """
        for idx, step_spec in enumerate(steps_def):
            step_spec = step_spec or {}
            # 新结构一个步骤引用一个 api_id；api_ids[0] 仅用于兼容历史用例。
            api_id = step_spec.get("api_id")
            legacy_api_ids = step_spec.get("api_ids") or []
            if not isinstance(api_id, int) and legacy_api_ids and isinstance(legacy_api_ids[0], int):
                api_id = legacy_api_ids[0]
            sreq = step_spec.get("request") or {}

            # 取接口模板；缺失时回退到历史用例级 method/url/request。
            tmpl: dict = {}
            if isinstance(api_id, int):
                tmpl = self.apis.get(api_id, {}) or {}
            title = step_spec.get("title") or tmpl.get("name") or f"步骤 {idx + 1}"

            method = (sreq.get("method") or tmpl.get("method") or case.get("method") or "GET").upper()
            url = sreq.get("url") or tmpl.get("path") or case.get("url") or ""
            # 模板 headers/params 提供默认，step.request 同字段覆盖合并
            headers = dict(tmpl.get("headers") or {})
            headers.update(sreq.get("headers") or {})
            params = dict(tmpl.get("params") or {})
            params.update(sreq.get("params") or {})
            body = sreq.get("body") if "body" in sreq else (tmpl.get("body") if "body" in tmpl else (case.get("request", {}) or {}).get("body"))

            step_case = {
                "name": title,
                "method": method,
                "url": url,
                "request": {"headers": headers, "params": params, "body": body},
                "assertions": [
                    *(tmpl.get("assertions") or []),
                    *(step_spec.get("assertions") or []),
                ],
                "extractors": step_spec.get("extractors") or [],
                # 数据库断言目标库沿用用例级绑定（步骤断言与用例 db_conn_id 同源）
                "db_conn_id": case.get("db_conn_id"),
            }

            # 接口级前置脚本：先于本步请求执行，可为本步准备 ${var}。
            # 时序 = 用例级前置（run 入口，整例一次）→ 接口级前置（每步一次）→ 本步请求。
            pre_sink: dict = {}
            if tmpl:
                self._run_api_precondition(tmpl, pre_sink)
            if pre_sink.get("api_pre_error"):
                # 接口前置炸了就不发这一步请求：请求本就依赖它准备的前提，
                # 硬发只会产生误导性的断言失败。仅该步 error，其它步骤继续。
                step = StepResult(
                    name=title,
                    status="error",
                    duration_ms=0,
                    error=f"接口前置脚本执行失败: {pre_sink['api_pre_error']}",
                )
                result.steps.append(step)
                if result.status == "passed":
                    result.status = "error"
                continue

            step = self._do_request(step_case)
            if pre_sink.get("api_pre_skipped"):
                # JS 前置未装 quickjs 等：透出提示但不改判该步状态
                step.error = (step.error or "") + f"[接口前置被跳过] {pre_sink['api_pre_skipped']}"
            result.steps.append(step)
            if step.status != "passed":
                # 任一步失败/出错 → 用例同步为该态；多步中首个非 passed 决定最终态
                if result.status == "passed":
                    result.status = step.status  # failed / error
            # 步骤提取的变量逐步并入 self.variables，供后续步骤 ${var} 替换与跨用例传递。
            # 即使该步未通过也尝试提取（提取仅返回匹配到的值；不通过时多为空，无副作用）。
            extracted = self._extract(step_case, step.response)
            if extracted:
                self._store_extracted(step_case.get("extractors") or [], extracted)
                result.extracted.update(extracted)

    def _store_extracted(self, specs: list[dict], extracted: dict[str, Any]) -> None:
        """按提取器 scope 保存变量：global 跨用例，temp 仅当前用例。"""
        # 历史提取器未带 scope 时保持原语义：跨用例变量（global）。
        scopes = {str(s.get("name")): str(s.get("scope") or "global").lower() for s in specs}
        for name, value in extracted.items():
            if scopes.get(name) == "global":
                self.variables[name] = value
            else:
                self.temp_variables[name] = value

    def _run_api_precondition(self, tmpl: dict, sink: dict) -> None:
        """接口级前置脚本（§3.9 接口资产自带 setup）。

        与用例级前置的区别：用例级整个用例只跑一次，接口级在**每次**该接口被步骤
        引用时都跑一次，且先于本步请求发起。变量并回同一 self.variables，
        因此接口前置可为本步请求准备 ${var}。

        失败语义与用例级前置有意不同：用例级前置失败抛错让整个用例 error，
        而接口级前置失败只应影响引用它的那一步——异常在此吞掉并写入 sink，
        由调用方 _run_steps 把该步判为 error，不波及同用例其它步骤。
        """
        script = (tmpl.get("pre_script") or "").strip()
        if not script:
            return
        # 用局部 dict 承接 skipped 标记：tmpl 是 self.apis 里跨步骤/跨用例共享的
        # 接口模板，不能就地写标记，否则会串到下一次引用。
        local: dict = {}
        try:
            self._exec_pre_script(script, tmpl.get("pre_language"), local)
        except Exception as exc:  # noqa: BLE001
            sink["api_pre_error"] = str(exc)
            return
        if local.get("_pre_skipped"):
            sink["api_pre_skipped"] = local["_pre_skipped"]

    def _run_precondition(self, case: dict) -> None:
        """用例级前置条件执行（进程隔离 + 受限内置）。

        - pre_language=python：在独立子进程执行，stdin/stdout 传 JSON 交换变量，
          子进程受限 `__builtins__`，屏蔽危险操作。结果变量并回 self.variables。
        - pre_language=js/javascript：探测 QuickJS 绑定；未装则记录 skipped 不诈称执行。
        - pre_ref_case_id：在执行链路层（execution._exec_one）先跑引用用例并并入变量，
          runner 内无需感知，只消费 variables。
        """
        pre = case.get("pre_script")
        if not pre:
            return
        self._exec_pre_script(pre, case.get("pre_language"), case)

    def _exec_pre_script(self, pre: str, language: str | None, sink: dict) -> None:
        """跑一段前置脚本并把沙箱变量并回 runner。用例级/接口级共用。

        sink 承接 skipped 标记（键 ``_pre_skipped``）；执行失败抛 RuntimeError,
        由调用方决定是整例 error 还是仅该步 error。
        """
        from app.runner.precondition import run_pre_js, run_pre_python

        lang = (language or "python").lower()
        if lang == "python":
            res = run_pre_python(pre, self.variables)
        elif lang in ("js", "javascript"):
            res = run_pre_js(pre, self.variables)
        else:
            return  # 未知语言，跳过

        # skipped（如 JS 未装 quickjs）：不阻断用例，仅记录警示
        if res.get("skipped"):
            sink["_pre_skipped"] = res.get("error", "前置脚本被跳过")
            return
        if not res.get("ok"):
            raise RuntimeError(f"前置条件执行失败: {res.get('error')}")
        # 把沙箱里更新/新增的变量并回 runner，供后续步骤 ${var} 替换与跨用例传递
        new_vars = res.get("variables") or {}
        if isinstance(new_vars, dict):
            self.variables.update(new_vars)

    def _set_var(self, key: str, value: Any) -> None:
        self.variables[key] = value

    def _render_deep(self, value: Any) -> Any:
        """递归渲染容器内的 ``${var}``：body / params 里的变量此前从不替换。

        参数化数据驱动（§3.7）必须依赖它——数据行多半落在 body 字段或 query 上，
        不渲染就等于把字面量 ``${username}`` 发给被测系统。
        无匹配变量时原样返回，因此对既有用例是零影响。
        """
        if isinstance(value, str):
            return self._render(value)
        if isinstance(value, dict):
            return {k: self._render_deep(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._render_deep(v) for v in value]
        return value

    def _merge_headers(self, req_headers: Any) -> dict[str, str]:
        """合成本次请求的最终请求头。

        优先级：环境级 headers（最低）< 接口模板/步骤/用例 headers。
        头值支持 ``${var}`` / ``{{var}}`` 替换——环境头最典型的写法就是
        ``Authorization: Bearer ${token}``，不渲染等于白配。
        值为 None 的头直接丢掉（httpx 只接受字符串，``str(None)`` 会发出 "None"）。
        """
        merged: dict[str, Any] = {**self.env_headers, **(req_headers or {})}
        out: dict[str, str] = {}
        for k, v in merged.items():
            if v is None:
                continue
            if isinstance(v, str):
                out[str(k)] = self._render(v) or ""
            else:
                out[str(k)] = str(v)
        return out

    def _do_request(self, case: dict) -> StepResult:
        method = case.get("method", "GET").upper()
        url = self.base_url + self._render(case.get("url", ""))
        req = case.get("request", {}) or {}
        # 环境级 headers 在此单点并入：多步（_run_steps 组装后）与单请求两条路径共用
        headers = self._merge_headers(req.get("headers"))
        # query 参数：接口资产的 params 经 _run_steps 合并后到这里，须真正下发。
        # （历史上此处漏读，导致 §3.9 维护的 Params 在执行时被静默丢弃。）
        params = self._render_deep(req.get("params")) or None
        body = self._render_deep(req.get("body"))

        step = StepResult(name=case.get("name", ""), status="passed")
        step.request = {"method": method, "url": url, "headers": headers, "params": params, "body": body}

        start = time.time()
        try:
            # trust_env=False：测试执行器不读系统代理/环境变量，避免本机或 localhost
            # 请求被系统代理拦截返回 502（中国区 Windows 常配科学上网代理）。
            # 被测系统若需代理应通过 base_url 显式指向，而非隐式继承主机环境。
            with httpx.Client(timeout=30, trust_env=False) as client:
                resp = client.request(method, url, headers=headers, params=params, json=body)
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
            # 期望值/取值表达式同样渲染 ${var}：参数化数据驱动下每行的期望值不同
            # （数据行里带 expect_xxx 列），不渲染就只能对所有行断同一个字面量。
            expected = self._render_deep(a.get("expected"))
            expr = self._render(a.get("expr", "")) or ""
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
                actual = self._jsonpath(response["body"], expr)
                passed = actual == expected
            elif a_type in ("gt", "lt"):
                actual = self._jsonpath(response["body"], expr)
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
        # SQL 与期望值都渲染 ${var}：参数化数据驱动要按行查库对比（where id=${uid}）
        sql = (self._render(a.get("sql")) or "").strip()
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
        expected = self._render_deep(a.get("expected"))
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
