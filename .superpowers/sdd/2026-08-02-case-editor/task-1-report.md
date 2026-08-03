# Task 1 报告：扩展执行器断言类型（gt / lt / regex / rt_lt）

## 实际改动的文件

1. **`F:\new_ai\backend\app\runner\api_runner.py`** —— 三处改动：
   - 顶部 import 区在 `import json` 与 `import time` 之间加 `import re`（现顺序为 `json` → `re` → `time`）。
   - 替换整个 `_assert` 方法：签名新增第三参数 `duration_ms: int = 0`；新增 `gt` / `lt` / `regex` / `rt_lt` 四个分支，`expected` 提取到局部变量统一引用；`rt_lt` 复用 `_compare_num(actual=duration_ms, expected, "lt")`。
   - 在 `_assert` 之后、`_extract` 之前新增两个静态方法 `_as_text`（dict/list 走 `json.dumps`，其余 `str()`）与 `_compare_num`（`float()` 双侧转换失败判 `False`，含 `TypeError`/`ValueError`）。
   - `_do_request` 调用点由 `self._assert(case, step.response)` 改为 `self._assert(case, step.response, step.duration_ms)`（该行本就在 `step.duration_ms = ...` 之后，顺序无需调整）。

2. **`F:\new_ai\backend\tests\test_api_runner.py`** —— 末尾追加 6 个新测试函数（原 3 个测试一字未动）：`test_assert_gt_and_lt`、`test_assert_gt_non_numeric_is_failed_not_error`、`test_assert_regex`、`test_assert_regex_invalid_pattern_is_failed`、`test_assert_rt_lt_uses_duration`、`test_assert_duration_ms_is_optional_for_existing_types`。

## Step 4 完整 pytest 输出（全绿，13 passed）

```
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.1.1, pluggy-1.6.0 -- F:\new_ai\venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: F:\new_ai\backend
plugins: anyio-4.14.2
collecting ... collected 13 items

tests/test_api_runner.py::test_jsonpath_extract PASSED                   [  7%]
tests/test_api_runner.py::test_variable_render PASSED                    [ 15%]
tests/test_api_runner.py::test_assert_status_code PASSED                 [ 23%]
tests/test_api_runner.py::test_assert_gt_and_lt PASSED                   [ 30%]
tests/test_api_runner.py::test_assert_gt_non_numeric_is_failed_not_error PASSED [ 38%]
tests/test_api_runner.py::test_assert_regex PASSED                       [ 46%]
tests/test_api_runner.py::test_assert_regex_invalid_pattern_is_failed PASSED [ 53%]
tests/test_api_runner.py::test_assert_rt_lt_uses_duration PASSED         [ 61%]
tests/test_api_runner.py::test_assert_duration_ms_is_optional_for_existing_types PASSED [ 69%]
tests/test_importer.py::test_parse_curl_basic PASSED                     [ 76%]
tests/test_importer.py::test_parse_curl_get_default PASSED               [ 84%]
tests/test_importer.py::test_parse_openapi PASSED                        [ 92%]
tests/test_importer.py::test_detect_and_parse_curl PASSED                [100%]

============================= 13 passed in 0.27s ==============================
```

## TDD 红阶段验证（Step 2）

实现前先跑 `pytest tests/test_api_runner.py -v`，结果与 brief 预期一致：

- 3 个原测试 PASS。
- 新增 `test_assert_gt_and_lt`、`test_assert_regex`、`test_assert_rt_lt_uses_duration` 三个 FAIL：
  - gt/lt/regex 因未知 type 走旧兜底得到 `failed`，"应 passed" 的断言失败。
  - `rt_lt` 因 `_assert() got an unexpected keyword argument 'duration_ms'` 直接 `TypeError`。
- 容错型测试 `test_assert_gt_non_numeric_is_failed_not_error`、`test_assert_regex_invalid_pattern_is_failed`、`test_assert_duration_ms_is_optional_for_existing_types` 在红阶段就已 PASS（旧兜底对未知 type 输出 `failed`，恰好满足"判失败不抛"的语义）。

## 自评（对照 brief 验收点逐条勾选）

- [x] **Step 1：6 个新测试追加到 `tests/test_api_runner.py` 末尾，原 3 个测试保持不动。** 已逐字抄入，中间隔一个空行。
- [x] **Step 2：新测试 FAIL（红阶段）。** 3 个应 passed 的新测试 FAIL，且 `rt_lt` 报 `TypeError: ... unexpected keyword argument 'duration_ms'`，与 brief 描述逐字对应。
- [x] **顶部 import 加 `re`，与 `import json` 同组。** 现为 `json` / `re` / `time` 三连。
- [x] **`_assert` 整体替换为新实现，签名 `(self, case, response, duration_ms=0)`。** 默认值 0 保证旧调用方（含 `run()` 中无传的隐式路径，以及原 3 个测试）零破坏。
- [x] **`_as_text` 与 `_compare_num` 两个静态方法置于 `_assert` 之后、`_extract` 之前。** 方法顺序自然。
- [x] **`_do_request` 调用点传入 `step.duration_ms`。** 该行位于 `step.duration_ms = ...` 之后，顺序无需调整，未动。
- [x] **Step 4：`pytest tests/ -v` 全绿，13 个全过（原 3 + 新 6 + importer 4）。** 输出已贴上方。
- [x] **Step 5：提交步骤跳过。** 项目非 git 仓库（`/f/new_ai/.git` 不存在，`git rev-parse` 报 fatal），按全局约束跳过，未尝试 `git init`。

### 容错要求复核（brief 中的硬约束）

- [x] `gt`/`lt` 取不到值（`_jsonpath` 对非 dict 返回 `None`）→ `_compare_num` 的 `float(None)` 触发 `TypeError` → 返回 `False` → `failed`，未抛。已由 `test_assert_gt_non_numeric_is_failed_not_error` 的"取不到值"分支覆盖。
- [x] `gt`/`lt` 值为字符串 `"abc"` → `ValueError` → `failed`，未抛。已被同测试"值是字符串"分支覆盖。
- [x] `gt`/`lt` body 非 dict（纯文本响应）→ `_jsonpath` 返回 `None` → `failed`，未抛。已被同测试"body 非 dict"分支覆盖。
- [x] `regex` 遇 dict body → `_as_text` 走 `json.dumps`。已被 `test_assert_regex` 的 `resp_obj` 分支覆盖。
- [x] `regex` 非法正则 → `except re.error` 判 `False`，不抛。已被 `test_assert_regex_invalid_pattern_is_failed` 覆盖。
- [x] `rt_lt` 默认 `duration_ms=0` 时视为通过（`0 < 1000`）。已被 `test_assert_rt_lt_uses_duration` 第三条 assert 覆盖。

## 偏差与疑虑

1. **运行环境偏差（需留意，但未影响结果）**：
   - brief 给的命令是 `python -m pytest`，但本机的两个 Python 环境均不能直接跑这套后端测试：
     - 系统 `python`（`D:\Python\python.exe`，3.12.10）装了 `pytest 8.3.0`，但**未装 `httpx`**，`from app.runner.api_runner import ApiCaseRunner` 直接 `ModuleNotFoundError: No module named 'httpx'`，连 collection 都失败。
     - 项目 venv（`F:\new_ai\venv\Scripts\python.exe`）有 `httpx 0.27.0` 等全部 app 依赖，但**初始未装 `pytest`**。
   - 为对齐"在装齐 app 依赖的环境里跑测试"这一正确语义，我在 venv 内执行 `pip install pytest`（装到 `pytest 9.1.1` / `pluggy 1.6.0` / `iniconfig 2.3.0` / `packaging 26.2` / `pygments 2.20.0`，未动任何 app 依赖）。其后所有 `pytest` 调用均用 `F:\new_ai\venv\Scripts\python.exe -m pytest`，命令前缀与 brief 不同但效果等价。
   - 此举是否需要补充到 `requirements.txt`/`requirements-dev.txt` 由后续任务统一决定；本任务未自作主张改 requirements。

2. **pytest 版本差异**：Step 4 输出里 pytest 版本是 9.1.1（venv 内新装），brief 中系统 python 是 8.3.0。仅作记录，未观察到行为差异。

3. **行号微偏移**：brief 称 `_assert` 约 137-158 行、`_do_request` 调用点约 133 行；实际现网 `_assert` 在 147-166 行、调用点在 132 行。已按"以现有代码实际内容为准做最小适配"处理，未扩大改动。

4. **无其他代码不符**：新实现的字段名（`expected` 局部变量）与旧实现（`a.get("expected")`）语义一致；`status` 仍为 `"passed"|"failed"`，结果结构 `{"type","expected","actual","status"}` 不变，符合 brief 的 Interface 约定及 Task 4 前端逐字对应要求。
