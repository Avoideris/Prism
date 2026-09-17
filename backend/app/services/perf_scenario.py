"""压测场景求值：断言 / 提取变量 / 加权轮转——两条引擎（locust 子进程 / httpx）共用。

**为什么独立成模块**：断言与提取的判定逻辑必须与功能测试**同源**（同一个人写的口径，
"接口调试通过、压测却全失败"这种分叉才不会出现），所以直接复用 `runner/api_runner`
的实现；但压测侧有两个特殊约束：

* 子进程连不了库 → `db` 类型断言在 `perf.py` 组装 targets 时就过滤掉，根本不进引擎；
* 每个虚拟用户要有**自己的变量上下文**（登录接口提取的 token 只属于该用户，不能串号）
  → 每用户一份 variables dict + 一个轻量 `ApiCaseRunner` 实例。构造是纯 dict 赋值、
  零 I/O（已核实 `api_runner.ApiCaseRunner.__init__`），且 `self.variables = variables or {}`
  存的是**引用**——提取结果 update 进这份 dict，断言渲染立即看得见。

用例上下文是纯内存对象，多线程/多 greenlet 各持一个，无共享可变状态（_extract 是
纯 classmethod，_jsonpath 是手写解析器、无第三方库线程安全问题）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from app.runner.api_runner import ApiCaseRunner

# 单条错误摘要的截断长度：top_errors 要在报告里当表格读，整页 traceback 没人看
ERR_SUMMARY_MAX = 120

# 请求历史样本池上限（View Results Tree 对标）：每条带完整报文（截断后）。
# 报文体上限放宽到 16KB（JSON API 的错误 payload 常超 4KB，截断会看不到关键信息）；
# 100 条 × ~16KB ≈ 1.6MB，metrics JSON 可承受；要全量走导出而非内联。
REQUEST_SAMPLES_CAP = 100


def weighted_sequence(items: list[Any], weights: list[int] | None) -> list[Any]:
    """确定性加权轮转：``items=[A,B], weights=[3,1]`` → ``[A,A,A,B]``。

    引擎侧拿到展开后的序列照旧 ``i % len`` 轮转，多接口的流量比就是权重比。
    权重非法（长度不齐 / 非正数 / 全缺）退化为原序列——配置坏了不能把压测搞挂。
    """
    if (
        not weights
        or len(weights) != len(items)
        or not items
        or any(not isinstance(w, int) or w < 1 for w in weights)
    ):
        return list(items)
    out: list[Any] = []
    for item, w in zip(items, weights):
        out.extend([item] * w)
    return out


def response_dict(
    *, status_code: int, headers: Any, cookies: Any, body: Any
) -> dict[str, Any]:
    """把任一 HTTP 库的响应转成 `api_runner` 断言/提取器吃的 plain dict（同 `_do_request` 口径）。

    ``body`` 已在调用侧按"json() 失败退 text"取好；cookies 必须单独传——
    headers 会把多条 Set-Cookie 压成一条，cookie 来源的提取器会取错值。
    """
    return {
        "status_code": status_code,
        "headers": dict(headers or {}),
        "cookies": dict(cookies or {}),
        "body": body,
    }


class UserContext:
    """一个虚拟用户的变量上下文：数据行打底 + 提取器产出 + 断言求值。

    生命周期 = 虚拟用户的一生（locust 是一个 HttpUser 实例，httpx 是一个 worker 线程）。
    「一个用户一个账号」的登录态链路靠它成立：第 1 个请求提取 token，后续请求的
    ``${token}`` 在**本用户内**有效、跨用户互不可见。
    """

    def __init__(self, base_vars: dict[str, Any] | None = None):
        self.variables: dict[str, Any] = dict(base_vars or {})
        self._runner = ApiCaseRunner(base_url="", variables=self.variables)
        # 显式再钉一次引用：__init__ 的 `variables or {}` 在空 dict 时会换新对象，
        # 不钉的话提取结果写进 self.variables、断言渲染却看的是另一个 dict。
        self._runner.variables = self.variables

    def _run_one_precondition(self, t: dict, pool: Any = None) -> str | None:
        """跑单个 target 的前置脚本并把产出并回本用户上下文。

        两种执行时机（on_start / per_request）的唯一实现：判定、变量并入、
        失败消息格式都在这里，不得在调用侧再写第二份——一开两份，
        “每用户一次”与“每请求一次”的语义必定漂。

        ``pool`` 不为 None 时走常驻 worker 池（python 脚本）：一次性子进程
        启动要 3.4s，每请求都付不现实；池化后热态 ~107ms。``pool=None``
        时 ``run_pre_python_pooled`` 自己退回一次性路径，调用侧无需分支。

        返回失败说明字符串，成功（或被跳过）返回 None。
        """
        script = (t.get("pre_script") or "").strip()
        if not script:
            return None
        from app.runner.precondition import (
            is_js,
            run_pre_js,
            run_pre_python_pooled,
            unknown_language_note,
        )

        lang = (t.get("pre_language") or "python").lower()
        if lang == "python":
            res = run_pre_python_pooled(script, self.variables, pool)
        elif is_js(lang):
            res = run_pre_js(script, self.variables)
        else:
            # 修真（§1.5）：原来这里是 ``return None  # 未知语言，跳过``——**静默删**。
            # 压测现场最难查的就是"脚本没跑"，因为压测只看吞吐与错误率，一个没生效的
            # 前置脚本不会让任何指标变红。与用例级/接口级共用同一份话术留痕。
            self.variables["_pre_skipped"] = unknown_language_note(lang)
            return None
        if res.get("skipped"):
            self.variables["_pre_skipped"] = res.get("error", "前置脚本被跳过")
            return None
        if not res.get("ok"):
            return f"前置条件执行失败: {res.get('error')}"
        new_vars = res.get("variables") or {}
        if isinstance(new_vars, dict):
            self.variables.update(new_vars)
        return None

    def run_preconditions(self, targets: list[dict], pool: Any = None) -> str | None:
        """启动阶段执行 ``pre_mode=on_start`` 的 target 前置脚本（每用户一次）。

        ``per_request`` 的 target 在这里**跳过**，由引擎在每次发请求前调
        ``run_precondition_for``。默认（缺 pre_mode 键）按 on_start 算，这是既有行为。
        """
        for t in targets:
            if (t.get("pre_mode") or "on_start") == "per_request":
                continue
            err = self._run_one_precondition(t, pool)
            if err:
                return err
        return None

    def run_precondition_for(self, t: dict, pool: Any = None) -> str | None:
        """发请求前执行该 target 的前置脚本（仅 ``pre_mode=per_request``）。

        验证码 / nonce / 一次性 token 必须走这条路：on_start 取一次然后整场复用，
        从第 2 个请求起就在拿已被消费的凭据打，服务端只回业务错误码而 HTTP 仍 200。
        非 per_request 的 target 直接返回 None（不重复跑 on_start 已经跑过的脚本）。
        """
        if (t.get("pre_mode") or "on_start") != "per_request":
            return None
        return self._run_one_precondition(t, pool)

    def evaluate(
        self,
        assertions: list[dict] | None,
        extractors: list[dict] | None,
        response: dict[str, Any],
        duration_ms: int,
        cache: dict[str, str] | None = None,
    ) -> tuple[bool, str | None, list[dict]]:
        """提取 → 断言。返回 ``(ok, 失败消息, 断言明细)``。

        断言明细 = ``_assert`` 的原始行（type/expected/actual/status/error），进请求样本
        ——报告/请求历史里每条请求能看到"哪条断言、期望什么、实际什么、过没过"
        （对标 JMeter View Results Tree 的断言结果列）。

        :param cache: 本次请求的内置函数求值作用域——调用方渲染请求字段时用的同一份 dict，
            断言期望值里的 ``${$uuid}`` 才与请求里发出去的同值（关联字段校验的根基）。
            不传则断言渲染另起一份（仅历史调用路径）。
        先提取后断言：断言的期望值里可以引用同请求刚提取的变量（与功能测试步骤序一致）。
        提取未命中的变量**不写入**——后续请求的 ``${token}`` 会原样保留，由断言的
        占位符闸门给出「未命中」的明确失败，而不是拿字面量去比。
        """
        if extractors:
            details = ApiCaseRunner._extract(
                {"extractors": extractors}, response, duration_ms
            )
            for d in details:
                if d.get("ok"):
                    self.variables[d["name"]] = d.get("value")
        if not assertions:
            return True, None, []
        # 内置函数作用域 = 每请求（api_runner 在 _do_request 里清 _eval_cache，同口径）
        self._runner.temp_variables = {}
        self._runner._eval_cache = cache if cache is not None else {}
        # _assert 从 case dict 里取断言列表——必须把断言装进 case 传进去，
        # 传 {} 等于"零断言恒通过"（首轮集成测试抓到的）。
        results = self._runner._assert({"assertions": assertions}, response, duration_ms=duration_ms)
        for r in results:
            if r.get("status") != "passed":
                msg = f"断言失败[{r.get('type')}]：期望 {r.get('expected')!r}，实际 {r.get('actual')!r}"
                if r.get("error"):
                    msg += f"（{r['error']}）"
                return False, msg, results
        return True, None, results


def record_request_sample(pool: list[dict], sample: dict, *, cap: int) -> None:
    """把一条请求样本收进池（原地上限管理）。

    池满时**失败样本顶替成功样本**（从尾部往前找第一个成功的替换）——请求历史里
    失败请求的信息价值远高于成功请求；成功样本先到先得，超出上限的丢弃。
    报文细节（headers/body）由调用方在样本里预先截断。
    """
    if sample.get("ok") and len(pool) >= cap:
        return
    if len(pool) < cap:
        pool.append(sample)
        return
    for i in range(len(pool) - 1, -1, -1):
        if pool[i].get("ok"):
            pool[i] = sample
            return


def truncate_text(v: Any, limit: int) -> str:
    """报文字段截断：dict/list 序列化成 JSON 文本再截。"""
    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) if v is not None else ""
    if len(text) > limit:
        text = text[:limit] + f"…（截断，原文 {len(text)} 字符）"
    return text


def build_sample(
    *,
    rt: int,
    ok: bool,
    name: str,
    err: str | None = None,
    status_code: int | None = None,
    body: Any = "",
    ts: float | None = None,
) -> dict:
    """构造一条**指标样本**（summarize/timeline 的输入行）。两条引擎共用。

    失败样本附带 err_detail（状态码 + 响应体片段，截到 20k）供错误钻取；
    成功样本不带——报文细节是失败专属，样本池有总量意识。
    """
    return {
        "rt": rt,
        "ok": ok,
        "ts": ts if ts is not None else time.time(),
        "name": name,
        **({"err": err} if err else {}),
        **({
            "err_detail": {
                "status_code": status_code,
                "body": (body if isinstance(body, str)
                         else json.dumps(body, ensure_ascii=False))[:20000],
            }
        } if not ok and err else {}),
    }


def build_request_sample(
    *,
    name: str,
    t: dict,
    rt_ms: int,
    ok: bool,
    err: str | None = None,
    status_code: int | None = None,
    body: Any = "",
    assertion_rows: list[dict] | None = None,
    ts: float | None = None,
) -> dict:
    """构造一条**请求历史样本**（View Results Tree 对标，进 requests 池）。

    与 build_sample 的分工：这条带请求侧报文（headers/params/body 4k 截断）与
    响应体（16k 截断），是"人在报告里逐条回看"的数据。两条引擎 + locust 的
    前置失败分支共用此构造，键集与截断口径只维护这一份。
    """
    return {
        "ts": ts if ts is not None else time.time(),
        "name": name,
        "method": t.get("method", ""),
        "url": t.get("url", ""),
        "req_headers": t.get("headers") or {},
        "req_params": t.get("params") or {},
        "req_body": truncate_text(t.get("body"), 4000),
        "status_code": status_code,
        "resp_body": truncate_text(body, 16000),
        "rt_ms": rt_ms,
        "ok": ok,
        **({"err": err} if err else {}),
        **({"assertions": assertion_rows} if assertion_rows else {}),
    }


def summarize_top_errors(samples: list[dict], *, limit: int = 5) -> list[dict[str, Any]]:
    """把样本的 err 摘要聚成高频错误榜（BlazeMeter 式错误明细的最小可用形态）。

    样本没有 err 字段（历史数据/未启用断言）时返回空列表，报告按既有"诚实退化"跳过。
    """
    counts: dict[str, int] = {}
    for s in samples:
        if s.get("ok"):
            continue
        err = s.get("err")
        if not err:
            continue
        counts[err] = counts.get(err, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:limit]
    return [{"msg": msg, "count": n} for msg, n in ranked]


# 单条错误样本的报文截断：样本是给人在报告里"看一眼哪错了"的，不是取证的
# 抓包文件；body 太长截断并注明。总条数上限同步收紧——这是压测不是错误仓库。
ERR_SAMPLE_BODY_MAX = 2000
ERR_SAMPLES_MAX = 20


def collect_error_samples(samples: list[dict], *, limit: int = ERR_SAMPLES_MAX) -> list[dict]:
    """从失败样本里捞**带报文细节**的错误样本（对标错误钻取：消息榜说"错了多少"，
    样本说"错在哪"——具体断言的期望/实际、HTTP 状态码、响应体片段）。

    样本结构（引擎在请求循环里注入 err_detail）：{err(消息), name(接口), status_code,
    body(响应体文本，截断)}。无 err_detail 的失败样本（历史数据/连接失败）跳过。
    """
    out: list[dict] = []
    for s in samples:
        if len(out) >= limit:
            break
        if s.get("ok") or not s.get("err_detail"):
            continue
        d = s["err_detail"]
        body = str(d.get("body") or "")
        if len(body) > ERR_SAMPLE_BODY_MAX:
            body = body[:ERR_SAMPLE_BODY_MAX] + f"…（截断，原文 {len(d.get('body') or '')} 字符）"
        out.append(
            {
                "msg": s["err"],
                "name": s.get("name", ""),
                "status_code": d.get("status_code"),
                "body": body,
            }
        )
    return out


# ==================== 阶梯加压段表（JMeter Custom Thread Groups 风格） ====================
def schedule_from(
    stages: list[dict] | None, *, fallback_users: int = 1, fallback_duration: int = 1
) -> list[tuple[float, float, int, int]]:
    """阶段表 → [(t0, t1, target_users, from_users)] 段表（秒，左闭右开）。

    累计并发语义：阶段 i 的 ramp 段从上一阶段的目标值（from_users）线性爬到本阶段
    users，hold 段持住 users。回落（后段 users 更低）合法——ramp 段自然下行，
    对应 JMeter Stepping Thread Group 的 ramp-down。ramp_sec=0 的阶段不生成 ramp 段，
    hold 段 from_users 直接取 users（立即到达语义）。

    stages 为空/非法时退化为单段简单模式 [0, fallback_duration) 持 fallback_users——
    调用方不需要双分支，段表是唯一真相。
    """
    if not stages:
        return [(0.0, float(max(1, fallback_duration)), max(1, fallback_users),
                 max(1, fallback_users))]
    segs: list[tuple[float, float, int, int]] = []
    t = 0.0
    prev = 0
    for s in stages:
        try:
            users = max(0, int(s.get("users") or 0))
            ramp = max(0.0, float(s.get("ramp_sec") or 0))
            hold = max(0.0, float(s.get("hold_sec") or 0))
        except (TypeError, ValueError):
            continue
        if ramp <= 0 and hold <= 0:
            continue  # 零长阶段跳过（API 校验挡在前，这里兜底）
        if ramp > 0:
            segs.append((t, t + ramp, users, prev))  # ramp 段：从 prev 线性爬到 users
            t += ramp
        else:
            # **零爬坡跳变**：保留一个零宽段 (t, t, users, prev)——段边界驱动的
            # 引擎靠它知道"此刻并发要从 prev 跳到 users"；users==prev 的 hold 段
            # 不产跳变，两种情况由此区分（此前用 hold 段冒充导致跳变丢失，
            # 用户阶梯 10→20→30…全部不切换——2026-09-09 真机取证）。
            segs.append((t, t, users, prev))
        if hold > 0:
            segs.append((t, t + hold, users, users))  # hold 段：值恒为 users
            t += hold
        prev = users
    return segs or [(0.0, float(max(1, fallback_duration)), max(1, fallback_users),
                     max(1, fallback_users))]


def effective_duration(
    stages: list[dict] | None, fallback_duration: int | float
) -> float:
    """阶梯模式的有效总时长（段表总长）；非阶梯返回 fallback_duration。

    **看门狗/deadline 必须用这个值**：阶梯总时长可以远超遗留 duration_sec 字段，
    沿用旧字段会让压测跑到一半被强杀（"阶梯效果不满足需求"的根因）。
    """
    if stages:
        return schedule_total(schedule_from(stages, fallback_duration=1, fallback_users=1))
    return float(fallback_duration)


def schedule_total(segs: list[tuple[float, float, int]]) -> float:
    """段表总时长（最晚 t1）。"""
    return max((seg[1] for seg in segs), default=0.0)


def users_at(segs: list[tuple[float, float, int, int]], t: float) -> int:
    """时刻 t 的目标并发（按段插值）。t 超过末尾返回末段目标值（压完保持，不自动
    归零——收尾由 duration 到点负责，与 JMeter 行为一致）。

    每段自带插值起点（from_users）：ramp 段从 from_users 线性到 users；hold 段
    from_users==users 恒值——ramp_sec=0 的"立即到达"语义由此天然成立。
    """
    seen = 0
    for t0, t1, users, from_users in segs:
        if t >= t1:
            seen = users  # 已完整经过的段：目标值生效
            continue
        if t >= t0:
            span = t1 - t0
            if span <= 0:
                return users  # 零宽跳变段：立即到达
            progress = (t - t0) / span
            return int(round(from_users + (users - from_users) * progress))
    return seen


def build_steps(segs: list[tuple[float, float, int, int]]) -> list[tuple[float, int, int]]:
    """段表 → (切换时刻, 目标并发, 爬坡率) 调度点列表。

    ramp 段产一个点（到达时刻 + 目标 + 平滑爬坡率），hold 段不产点（并发不变
    无需调度）。**本地引擎与分布式 master 共用**——此前两处各写一份，连注释里
    记的缺陷都是同一个，改一处漏一处只是时间问题。
    """
    steps: list[tuple[float, int, int]] = []
    for t0, t1, seg_users, seg_from in segs:
        if seg_users != seg_from:
            steps.append((t0, seg_users, max(1, int(round(abs(seg_users - seg_from) / max(t1 - t0, 0.001))))))
    return steps


def initial_start(
    segs: list[tuple[float, float, int, int]],
    stepping: bool,
    users: int,
    spawn_rate: int,
) -> tuple[int, int]:
    """压测起步的 (并发, 加压速率)。

    起点：恒并发阶梯（无 ramp 段 → steps 为空）用首段目标；有 step 且首段
    ramp=0（立即到达）时其 hold 段首就是第一个 step 的目标。**速率同样取自段表**
    （首段 ramp 段的爬坡率），沿用线程组级 spawn_rate 会把"立即到达"降级成
    1 用户/秒——2026-09-10 真机取证过的缺陷，两条引擎曾各修各的。
    并发兜底 max(1, ...)：None/0 都不许传给 locust。
    """
    steps = build_steps(segs)
    first_step = steps[0] if stepping and steps and steps[0][0] == 0.0 else None
    initial = (
        first_step[1]
        if first_step
        else (users_at(segs, 0.0) if stepping else users) or users
    )
    initial = max(1, int(initial or users))
    initial_rate = first_step[2] if first_step else spawn_rate
    return initial, initial_rate
