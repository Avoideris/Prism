## Task 1: 扩展执行器断言类型（gt / lt / regex / rt_lt）

**Files:**
- Modify: `backend/app/runner/api_runner.py`（`_assert` 方法约 137-158 行、`_do_request` 中的调用点约 133 行）
- Test: `backend/tests/test_api_runner.py`（追加，现有 3 个测试保持不动）

**Interfaces:**
- Consumes: 无（本任务是起点）
- Produces:
  - `ApiCaseRunner._assert(self, case: dict, response: dict, duration_ms: int = 0) -> list[dict]` —— 签名新增第三参数，默认 0 保证现有 3 个测试不破
  - 断言 `type` 字面量新增 4 个：`"gt"` / `"lt"` / `"regex"` / `"rt_lt"`，Task 4 的前端 `ASSERTION_TYPES` 必须与之逐字对应
  - 返回的每个断言结果结构不变：`{"type", "expected", "actual", "status"}`，`status` ∈ `"passed"|"failed"`

**背景：** 现有 `_assert` 只认 3 种类型（`status_code`/`contains`/`jsonpath`），未知 type 会静默产出一条 `status="failed"` 的结果。本任务加 4 种。`rt_lt`（响应时间）需要拿到耗时，而耗时只存在于 `_do_request` 的 `step.duration_ms`，故 `_assert` 要加参数。

**容错要求（重要）：** `_safe_json` 对非 JSON 响应返回**纯文本字符串**，此时 body 不是 dict。`gt`/`lt` 走 `_jsonpath` 取值，`_jsonpath` 对非 dict 已返回 `None`；取到 `None` 或非数值时必须判 failed，**不得抛异常**（抛异常会让整条用例变 error）。`regex` 遇 dict body 先 `json.dumps`。

- [ ] **Step 1: 写失败测试**

追加到 `backend/tests/test_api_runner.py` 末尾：

```python
def test_assert_gt_and_lt():
    runner = ApiCaseRunner(base_url="http://x")
    response = {"status_code": 200, "body": {"data": {"count": 10}}}

    case_gt = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 5}]}
    assert runner._assert(case_gt, response)[0]["status"] == "passed"

    case_gt_fail = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 50}]}
    assert runner._assert(case_gt_fail, response)[0]["status"] == "failed"

    case_lt = {"assertions": [{"type": "lt", "expr": "$.data.count", "expected": 50}]}
    assert runner._assert(case_lt, response)[0]["status"] == "passed"

    case_lt_fail = {"assertions": [{"type": "lt", "expr": "$.data.count", "expected": 5}]}
    assert runner._assert(case_lt_fail, response)[0]["status"] == "failed"


def test_assert_gt_non_numeric_is_failed_not_error():
    """取不到值 / 非数值 / body 非 dict 时判 failed，不抛异常。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "gt", "expr": "$.data.count", "expected": 5}]}

    # 取不到值
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "failed"
    # 值是字符串，无法比较大小
    resp_str = {"status_code": 200, "body": {"data": {"count": "abc"}}}
    assert runner._assert(case, resp_str)[0]["status"] == "failed"
    # body 根本不是 dict（非 JSON 响应）
    assert runner._assert(case, {"status_code": 200, "body": "plain text"})[0]["status"] == "failed"


def test_assert_regex():
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "regex", "expected": r"token[\"']?\s*:\s*[\"']abc"}]}

    resp_obj = {"status_code": 200, "body": {"token": "abc123"}}
    assert runner._assert(case, resp_obj)[0]["status"] == "passed"

    resp_text = {"status_code": 200, "body": 'raw token: "abc999"'}
    assert runner._assert(case, resp_text)[0]["status"] == "passed"

    resp_miss = {"status_code": 200, "body": {"token": "zzz"}}
    assert runner._assert(case, resp_miss)[0]["status"] == "failed"


def test_assert_regex_invalid_pattern_is_failed():
    """非法正则不应炸掉整条用例。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "regex", "expected": "([unclosed"}]}
    assert runner._assert(case, {"status_code": 200, "body": "x"})[0]["status"] == "failed"


def test_assert_rt_lt_uses_duration():
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "rt_lt", "expected": 1000}]}
    response = {"status_code": 200, "body": {}}

    assert runner._assert(case, response, duration_ms=200)[0]["status"] == "passed"
    assert runner._assert(case, response, duration_ms=5000)[0]["status"] == "failed"
    # 不传 duration_ms 时默认 0，视为通过
    assert runner._assert(case, response)[0]["status"] == "passed"


def test_assert_duration_ms_is_optional_for_existing_types():
    """回归：老调用方不传 duration_ms 仍工作。"""
    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "status_code", "expected": 200}]}
    assert runner._assert(case, {"status_code": 200, "body": {}})[0]["status"] == "passed"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
cd "F:/new_ai/backend" && python -m pytest tests/test_api_runner.py -v
```

预期：5 个新测试 FAIL。`gt`/`lt`/`regex`/`rt_lt` 走到 `_assert` 的兜底逻辑得到 `failed`，所以"应 passed"的断言会失败；`test_assert_rt_lt_uses_duration` 还会因 `_assert() got an unexpected keyword argument 'duration_ms'` 报 TypeError。现有 3 个测试应仍 PASS。

- [ ] **Step 3: 实现**

在 `backend/app/runner/api_runner.py` 顶部 import 区加 `re`（与现有 `import json` 同组）：

```python
import json
import re
import time
```

把 `_assert` 整个方法替换为：

```python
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

            results.append(
                {"type": a_type, "expected": expected,
                 "actual": actual, "status": "passed" if passed else "failed"}
            )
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
```

⚠️ `_as_text` 与 `_compare_num` 放在 `_assert` 之后、`_extract` 之前，保持文件内方法顺序自然。

然后改 `_do_request` 里的调用点，把原来的：

```python
            step.assertions = self._assert(case, step.response)
```

改成：

```python
            step.assertions = self._assert(case, step.response, step.duration_ms)
```

⚠️ 该行原本就在 `step.duration_ms = ...` 之后，顺序无需调整。

- [ ] **Step 4: 运行测试确认通过**

```bash
cd "F:/new_ai/backend" && python -m pytest tests/ -v
```

预期：全部 PASS（原 3 个 + 新 6 个 + importer 的 4 个）。

- [ ] **Step 5: 提交**

⚠️ 见 Global Constraints——项目非 git 仓库。若用户已同意 `git init` 则执行，否则跳过本步：

```bash
cd "F:/new_ai" && git add backend/app/runner/api_runner.py backend/tests/test_api_runner.py && git commit -m "feat(runner): 断言支持 gt/lt/regex/rt_lt 四种类型"
```

---

