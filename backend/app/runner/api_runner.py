"""API 用例执行器（基于 pytest + httpx）。

设计要点：
- 用例在独立子进程中执行，避免污染主进程（安全隔离）。
- 前置条件支持 Python 代码 / 引用脚本副本。
- 断言基于 JSONPath / 正则 / 状态码 / 响应时间 / 数据库。
- 变量提取来自**被引用的接口资产**（``apis.extractors``，§5.35）：七种来源
  （响应体 JSONPath / 原文 / 正则 / 响应头 / Cookie / 状态码 / 耗时），逐条明细进报告。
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

from app.core.kv import as_kv_map
from app.runner.varsub import (
    join_base_url,
    render_deep,
    render_vars,
    unresolved_error,
    unroutable_url_error,
)

# JSONPath 的一段：``.键``、``['键']``、``["键"]``、``[下标]``（见 ApiCaseRunner._parse_path）。
# 键里不许出现 ``.`` / ``[`` / ``]``；真有这种键名走引号形式 ``$['a.b']``。
_PATH_TOKEN = re.compile(
    r"""
      \.\s*(?P<key>[^.\[\]]+)                  # .key
    | \[\s*'(?P<sq>[^']*)'\s*\]                # ['key']
    | \[\s*"(?P<dq>[^"]*)"\s*\]                # ["key"]
    | \[\s*(?P<idx>-?\d+)\s*\]                 # [0] / [-1]
    """,
    re.VERBOSE,
)


@dataclass
class StepResult:
    name: str
    status: str  # passed / failed / error
    request: dict = field(default_factory=dict)
    response: dict = field(default_factory=dict)
    assertions: list[dict] = field(default_factory=list)
    # 变量提取的逐条明细（§5.35）：每条 {name, source, expr, ok, value?}。
    # **未命中的也在里面**——只往变量表里写命中的话，症状会推迟到后续步骤的
    # 「${token} 未命中」上（那是"变量没建"，真因是"提取没匹配上"），差一层。
    extractions: list[dict] = field(default_factory=list)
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
        # 内置函数的求值作用域（§5.34）：**每个请求**开头清空（见 _do_request），于是
        # url / headers / params / body / 该请求的断言里的 ${$uuid} 全是同一个值，
        # 下一个请求、下一行参数化数据、每次重试都重新求。作用域定在请求而不是用例上，
        # 是因为"两个步骤各自建一条记录"要的是两个不同 uuid。
        self._eval_cache: dict[str, str] = {}

    def _render(self, text: str | None) -> str | None:
        """简单变量替换：${var} / {{var}}（实现见 runner/varsub.py，与 UI runner 同口径）。"""
        return render_vars(text, {**self.variables, **self.temp_variables}, self._eval_cache)

    def run(self, case: dict) -> CaseResult:
        """执行单个用例。

        - 若含 ``api_steps``（多步编排）：按序执行每一步，每步自带接口引用与断言；
          **变量提取来自被引用的接口资产**（§5.35，`apis.extractors`），提取结果在步骤间
          透传（前一步提取并入 self.variables，后一步 ${var} 替换）。
          用例状态 = 任一步 failed/error 即 failed。
        - 否则（单请求兜底）：用 case.method/url/request/assertions 跑一次请求。
          **这条路没有提取**——它不引用任何接口资产，而提取器只在接口上维护
          （2026-08-21 用户定夺：两处都能配的话"系统很难判断去哪个"）。
        """
        result = CaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
        start = time.time()
        self.temp_variables = {}
        # 参数化数据驱动（§3.7）：本次迭代的数据行以**用例级**变量注入，${k} 可直接引用。
        # 刻意不进 self.variables——那是跨用例共享的，参数行漏进去会污染后续用例。
        self.temp_variables.update(case.get("param_values") or {})
        # 用例级 pre_script 已迁到 runner 之外（pytest_driver.exec_case /
        # pytest_driver._run_case_precondition，2026-08-26 修真），原因见那处注释：
        # 修真前 UI 用例走 run_ui_case 那条分支根本不进 runner，前置永远不被执行。
        # 接口级前置（§3.9）：仍在本 runner 内，由 _run_steps 每步调一次，见
        # _run_api_precondition。

        steps_def = case.get("api_steps") or []
        if steps_def:
            self._run_steps(case, steps_def, result)
        else:
            step = self._do_request(case)
            result.steps.append(step)
            result.status = step.status

        result.duration_ms = int((time.time() - start) * 1000)
        return result

    def _run_steps(self, case: dict, steps_def: list[dict], result: CaseResult) -> None:
        """执行多步接口编排。

        每步结构：{title?, api_id:int, request?:{method?,url?,headers?,params?,body?},
                   assertions:[...]}
        历史 api_ids:[int] 只取第一条兼容；请求模板来源优先级：step.request 显式字段 > api_id 对应接口定义 > case 兜底。
        每步用 result 聚合：任一步 failed/error → 用例 failed；变量逐步透传。

        **提取器只从接口资产来**（§5.35）：``tmpl["extractors"]``，步骤上不再有这一维。
        断言是两级（接口默认 + 步骤追加），提取器**刻意不做两级**——两处都能配时
        「系统很难判断去哪个」（2026-08-21 用户定夺）。代价是同一个接口在一个用例里被
        引用两次会提到同名变量、后者覆盖前者；要分别拿就建两条接口资产。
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
            # 模板 headers/params 提供默认，step.request 同字段覆盖合并。
            # 两边都过 as_kv_map：KV 行数组（接口编辑器存的形态）用 dict() 转不会报错，
            # 而是安静地变成 {"key": "value"}——头名叫 key、值叫 value 地发出去。
            headers = as_kv_map(tmpl.get("headers"))
            headers.update(as_kv_map(sreq.get("headers")))
            params = as_kv_map(tmpl.get("params"))
            params.update(as_kv_map(sreq.get("params")))
            # body 与它的 kind 必须同源：kind 决定用 httpx 的哪个关键字发（见 _split_body）。
            # 只有接口资产那条路带 kind（exec_engine 用 app.core.body 解析出来的）；
            # 步骤覆盖与历史用例级 body 都是编辑器里的原始文本，只能按内容猜（"auto"）。
            if "body" in sreq:
                body, body_kind = sreq.get("body"), sreq.get("body_kind") or "auto"
            elif "body" in tmpl:
                body, body_kind = tmpl.get("body"), tmpl.get("body_kind") or "auto"
            else:
                body, body_kind = (case.get("request", {}) or {}).get("body"), "auto"

            step_case = {
                "name": title,
                "method": method,
                "url": url,
                "request": {"headers": headers, "params": params, "body": body, "body_kind": body_kind},
                "assertions": [
                    *(tmpl.get("assertions") or []),
                    *(step_spec.get("assertions") or []),
                ],
                # 提取器单源：只认接口资产那份（§5.35）。步骤上的 extractors **刻意不读**——
                # 读一眼当兜底也不行，那就又是两个源，只是把"判断去哪个"藏进了代码。
                "extractors": tmpl.get("extractors") or [],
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
            details = self._extract(step_case, step.response, step.duration_ms)
            step.extractions = details
            extracted = {d["name"]: d["value"] for d in details if d["ok"]}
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

    def _exec_pre_script(self, pre: str, language: str | None, sink: dict) -> None:
        """跑一段前置脚本并把沙箱变量并回 runner。用例级/接口级共用。

        sink 承接 skipped 标记（键 ``_pre_skipped``）；执行失败抛 RuntimeError,
        由调用方决定是整例 error 还是仅该步 error。
        """
        from app.runner.precondition import is_js, run_pre_js, run_pre_python, unknown_language_note

        lang = (language or "python").lower()
        if lang == "python":
            res = run_pre_python(pre, self.variables)
        elif is_js(lang):
            res = run_pre_js(pre, self.variables)
        else:
            # 修真（§1.5）：原来这里是 ``return  # 未知语言，跳过``——**静默删**。
            # 用例级那条路 2026-08-26 已改成显式留痕，接口级这条当时漏了：脚本写在
            # 那里、该步照样 passed、脚本没生效，而现场没有任何一条报文提到它。
            # 前端下拉只暴露 python/javascript，所以这条主要命中"从脚本库粘内容时
            # 把 ts/node 一并粘过来"这个口子。话术与用例级/压测共用同一份。
            sink["_pre_skipped"] = unknown_language_note(lang)
            return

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

        实现搬去了 ``runner/varsub.render_deep``：接口调试端点要对 body 做同一件事，
        留在这儿当私有方法就得抄第二份。
        """
        return render_deep(value, {**self.variables, **self.temp_variables}, self._eval_cache)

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
        # 本次请求的内置函数求值作用域（§5.34）。清空必须在任何渲染之前：
        # ${$uuid} 在 url / headers / body / 断言里同值，靠的就是它们共用这一份。
        self._eval_cache = {}
        # 步骤/用例的地址若自带 scheme 就是完整地址，不能再拼环境 base_url——
        # 旧写法是裸 ``self.base_url + 路径``，那种情况会拼出
        # ``https://envhttps://real.com/x`` 这种废地址。UI 那条路（ui_runner）一直
        # 有这个判断，API 这条路没有，同一个界面上两种用例类型行为不一致。
        url = join_base_url(self.base_url, self._render(case.get("url", "")))
        req = case.get("request", {}) or {}
        # 环境级 headers 在此单点并入：多步（_run_steps 组装后）与单请求两条路径共用
        headers = self._merge_headers(req.get("headers"))
        # query 参数：接口资产的 params 经 _run_steps 合并后到这里，须真正下发。
        # （历史上此处漏读，导致 §3.9 维护的 Params 在执行时被静默丢弃。）
        params = self._render_deep(req.get("params")) or None
        body = self._render_deep(req.get("body"))

        step = StepResult(name=case.get("name", ""), status="passed")
        step.request = {
            "method": method,
            "url": url,
            "headers": headers,
            "params": params,
            "body": body,
            # 报告里要能看出"这个体是怎么发出去的"：表单体渲染出来也是个 dict，
            # 光看 body 分不出走的是 data= 还是 json=，而这正是本轮修的那类偏差。
            "body_kind": req.get("body_kind") or "auto",
        }

        # 占位符未命中一律**拒发**（§5.33）。把 ${写错的名字} 原样发出去，被测系统只会回一个
        # 语义无关的 4xx/5xx，真因（那个写错的名字）从此不出现在任何一条报文里——用例红了，
        # 人却在查被测系统。step.request 已经填好，报告里照样看得见本来要发什么。
        # 传的是**渲染前的原文**：unresolved_error 自己渲染一遍，口径与上面完全一致。
        gate = unresolved_error(
            {
                "请求地址": case.get("url", ""),
                "请求头": {**self.env_headers, **(req.get("headers") or {})},
                "查询参数": req.get("params"),
                "请求体": req.get("body"),
            },
            {**self.variables, **self.temp_variables},
            aborted="未发送请求",
        )
        if gate:
            step.status = "error"
            step.error = gate
            return step

        # 拼不出完整 URL 也**拒发**（口径同上，函数在 varsub 里与接口调试共用）。
        # 不拦的话 httpx 抛的是那句 "Request URL is missing an 'http://' …"，
        # 而它会原样透到夹具提示与报告首屏上——人看不出是"没选环境"还是"环境写漏了协议头"。
        gate = unroutable_url_error(
            url,
            base_url=self.base_url,
            path=case.get("url", ""),
            aborted="未发送请求",
        )
        if gate:
            step.status = "error"
            step.error = gate
            return step

        # 文本 body 必须先解析再下发，否则被 json= 二次编码成一个 JSON 字符串。
        # 接口资产那条路的 body 是 exec_engine 解析过的（还带 kind），而
        # **用例级单请求**与**步骤级 body 覆盖**都是编辑器里的原始文本，一路 str 传到这里，
        # 结果被测接口收到 "\"{...}\"" 这种字符串体、清一色回 422。
        # 参数化数据最常见的用法就是往 JSON body 里塞 ${列名}，正好全踩在这条路上。
        json_body, form_data, raw_body = self._split_body(body, req.get("body_kind"))

        start = time.time()
        try:
            # trust_env=False：测试执行器不读系统代理/环境变量，避免本机或 localhost
            # 请求被系统代理拦截返回 502（中国区 Windows 常配科学上网代理）。
            # 被测系统若需代理应通过 base_url 显式指向，而非隐式继承主机环境。
            with httpx.Client(timeout=30, trust_env=False) as client:
                resp = client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    data=form_data,
                    content=raw_body,
                )
            step.response = {
                "status_code": resp.status_code,
                "headers": dict(resp.headers),
                # cookies 必须单独存：``dict(resp.headers)`` 会把多个 Set-Cookie 合成一条，
                # 从 headers 里再也切不出单个 cookie，而"提 cookie 里的 token"是最常见的提取场景。
                "cookies": dict(resp.cookies),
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
    def _split_body(body: Any, kind: str | None = None) -> tuple[Any, dict | None, bytes | None]:
        """把 body 分派到 httpx 的 ``json=`` / ``data=`` / ``content=``（最多一个非空）。

        ``kind`` 来自接口资产的 Body 页签（``app.core.body.parse_body_payload`` 解出来的）：

        - ``none``    → 三个都不带（GET 之类不该带体）
        - ``json``    → ``json=``
        - ``data``    → ``data=``，httpx 自己写 ``x-www-form-urlencoded`` 的 Content-Type；
          用户在 Headers 里显式声明的 Content-Type 优先（httpx 不覆盖已给的头）
        - ``content`` → ``content=``。**即使原文长得像 JSON 也照原样发**——用户选了 raw
          就是要自己控制字节，替他猜等于把他的选择静默改掉

        ``kind`` 为 None / ``"auto"``（用例级单请求、步骤级 body 覆盖，编辑器原始文本）
        或形态与 kind 不符的脏数据，才按内容猜：能解析成 JSON 走 ``json=``，
        否则原样字节走 ``content=``（XML、纯文本、query string），
        Content-Type 由用户在 headers 里自己声明，这里不替他猜。
        """
        if kind == "none":
            return None, None, None
        if kind == "data" and isinstance(body, dict):
            return None, {str(k): "" if v is None else str(v) for k, v in body.items()}, None
        if kind == "content" and isinstance(body, str):
            return (None, None, body.encode("utf-8")) if body.strip() else (None, None, None)
        if kind == "json" and isinstance(body, (dict, list)):
            return body, None, None

        if body is None:
            return None, None, None
        if isinstance(body, (dict, list)):
            return body, None, None
        if isinstance(body, str):
            if not body.strip():
                return None, None, None
            try:
                return json.loads(body), None, None
            except (ValueError, TypeError):
                return None, None, body.encode("utf-8")
        # 数字 / 布尔等标量：JSON 合法，原样交给 json=
        return body, None, None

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

            # 占位符未命中 → 这条断言直接判失败并写明是哪个名字（§5.33）。
            # 请求已经发出去了，拦不住，但"拿字面量去比"必须说清楚：否则报文会是
            # 「期望 ${uid}，实际 42」，看着像被测系统返回错了。
            gate = unresolved_error(
                {"期望值": a.get("expected"), "取值表达式": a.get("expr"), "SQL": a.get("sql")},
                {**self.variables, **self.temp_variables},
                aborted="该条断言判失败",
            )
            if gate:
                results.append({
                    "type": a_type, "expected": expected, "actual": None,
                    "status": "failed", "error": gate,
                })
                continue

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
            # 连接超时参数按方言给（sqlite3 / oracledb 不收 connect_timeout，硬塞会让
            # connect 当场 TypeError，报错跟 SQL 毫无关系）。判据与清理 SQL 那条路共用
            # dbconn.sql_connect_args 这一份，别在这里另写一份方言表。
            from app.services.dbconn import sql_connect_args

            engine = create_engine(url, poolclass=NullPool, connect_args=sql_connect_args(url))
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

    # ---- 变量提取（§5.35）------------------------------------------------
    # 七种来源。expr 的含义随来源变（界面上按来源换 placeholder），见 _extract_one。
    EXTRACT_SOURCES: tuple[str, ...] = (
        "body", "raw", "regex", "header", "cookie", "status", "elapsed",
    )

    @classmethod
    def _extract(cls, case: dict, response: dict, duration_ms: int = 0) -> list[dict]:
        """按提取器逐条取值，返回**逐条明细**——命中与未命中都在里面。

        每条 ``{name, source, expr, ok, value?, error?}``；调用方自己按 ``ok`` 过滤出要写进
        变量表的那些。为什么不是"只返回命中的 dict"（改之前就是）：没命中时变量根本不存在，
        症状会推迟到后续步骤的「``${token}`` 未命中」上——那句话说的是"变量没建"，
        真因却是"提取没匹配上"，差这一层就只能靠人猜。明细进报告，未命中那条标红。

        提取器只来自**接口资产**（``apis.extractors``，2026-08-21 用户定夺）。

        classmethod 是为了让接口调试端点（``api/v1/testdesign.debug_api``）能直接复用：
        调试页要能当场验一条表达式，而它没有 runner 实例。同一份实现供两边用，
        于是不会出现"调试说取到了、执行说没取到"。
        """
        out: list[dict] = []
        for ex in case.get("extractors", []) or []:
            ex = ex or {}
            name = str(ex.get("name") or "").strip()
            source = str(ex.get("source") or "body").lower()
            expr = str(ex.get("expr") or "")
            row: dict[str, Any] = {"name": name, "source": source, "expr": expr, "ok": False}
            if not name:
                row["error"] = "未填变量名"
            elif source not in cls.EXTRACT_SOURCES:
                row["error"] = f"未知来源: {source}"
            elif not response:
                # 请求没发出去 / 炸了：这里刻意不静默跳过，否则报告上看不出"提取压根没机会跑"
                row["error"] = "没有响应可提取（请求未发出或已出错）"
            else:
                value, err = cls._extract_one(source, expr, response, duration_ms)
                if err:
                    row["error"] = err
                else:
                    row["ok"] = True
                    row["value"] = value
            out.append(row)
        return out

    @classmethod
    def _extract_one(
        cls, source: str, expr: str, response: dict, duration_ms: int
    ) -> tuple[Any, str | None]:
        """取一条的值。返回 ``(值, 错误说明)``——错误说明非空即视为未命中。

        没匹配上与"格式写错了"分开报：前者要去看被测系统返回了什么，后者要去改表达式，
        两件事查的方向完全不同，合成一句"提取失败"等于把线索抹掉。
        """
        if source == "status":
            return response.get("status_code"), None
        if source == "elapsed":
            return duration_ms, None
        if source == "raw":
            return cls._as_text(response.get("body")), None
        if source == "regex":
            if not expr:
                return None, "未填正则表达式"
            try:
                m = re.search(expr, cls._as_text(response.get("body")))
            except re.error as e:
                return None, f"正则不合法: {e}"
            if not m:
                return None, "正则未匹配到内容"
            # 有捕获组取第 1 组（"提括号里那截"是这个来源的主要用途），否则取整段命中
            return (m.group(1) if m.groups() else m.group(0)), None
        if source == "header":
            if not expr:
                return None, "未填响应头名"
            # HTTP 头名大小写不敏感（RFC 9110）；httpx 转 dict 后保留的是服务端原始大小写，
            # 用户按自己习惯写 Authorization / authorization 都得能取到
            wanted = expr.strip().lower()
            for k, v in (response.get("headers") or {}).items():
                if str(k).lower() == wanted:
                    return v, None
            return None, f"响应头里没有 {expr.strip()}"
        if source == "cookie":
            if not expr:
                return None, "未填 Cookie 名"
            cookies = response.get("cookies") or {}
            if expr.strip() in cookies:  # cookie 名**大小写敏感**，与响应头相反
                return cookies[expr.strip()], None
            return None, f"响应 Cookie 里没有 {expr.strip()}"
        # source == "body"
        if cls._parse_path(expr) is None:
            return None, f"JSONPath 格式不对: {expr or '(空)'}"
        value = cls._jsonpath(response.get("body"), expr)
        if value is None:
            return None, f"响应体里取不到 {expr}"
        return value, None

    @staticmethod
    def _parse_path(expr: str) -> list[str | int] | None:
        """把 JSONPath 切成键/下标序列。**格式不对返回 None**，与"路径不存在"区分开。

        支持 ``$``（整段）、``$.a.b``、``$.a[0]``、``$.a[-1]``、``$.a[0].b``、``$['带.点的键']``。
        不支持通配 / 过滤 / 递归下降——那些该引 jsonpath 库，而本机装不上包
        （直连 pypi 一律 SSL EOF），且这三种写法在接口测试里极少出现。

        切分器单点：``_jsonpath`` 与 ``_extract_one`` 都用它，不会出现"能取值但被判格式错"
        或反过来的自相矛盾。
        """
        expr = (expr or "").strip()
        if not expr.startswith("$"):
            return None
        rest, pos = expr[1:], 0
        out: list[str | int] = []
        while pos < len(rest):
            m = _PATH_TOKEN.match(rest, pos)
            if not m:
                return None
            if m.group("idx") is not None:
                out.append(int(m.group("idx")))
            else:
                key = m.group("key")
                key = key.strip() if key is not None else (m.group("sq") or m.group("dq") or "")
                if not key:
                    return None
                out.append(key)
            pos = m.end()
        return out

    @classmethod
    def _jsonpath(cls, data: Any, expr: str) -> Any:
        """按 JSONPath 取值；格式不对或路径不存在都返回 None。

        **断言也在用这个函数**（eq/gt/lt 的 expr），所以它不抛异常——非法表达式在断言那边
        本来就该判 failed 而不是把整条用例打成 error。要区分"格式错/取不到"的调用方
        （提取器）自己先调一次 ``_parse_path``。

        下标是 2026-08-21 补的：此前只支持 ``$.a.b.c``，``$.data.list[0].id`` 恒返回 None，
        等于"写了没用"——而这是接口测试里最常见的一种取值写法。
        """
        path = cls._parse_path(expr)
        if path is None:
            return None
        cur = data
        for part in path:
            if isinstance(part, int):
                if not isinstance(cur, (list, tuple)):
                    return None
                try:
                    cur = cur[part]
                except IndexError:
                    return None
            elif isinstance(cur, dict):
                cur = cur.get(part)
            else:
                return None
        return cur
