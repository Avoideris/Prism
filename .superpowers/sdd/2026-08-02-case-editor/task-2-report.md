# Task 2 报告：新增用例详情接口 GET /design/cases/{case_id}

## 改动概要

- **文件：** `F:\new_ai\backend\app\api\v1\testdesign.py`
- **插入位置：** `list_cases` 函数结尾（`return result.scalars().all()`，原第 284 行）与 `@router.post("/cases", response_model=CaseOut)`（原第 287 行）之间，即文件当前第 286–298 行附近。
- **改动内容：** 在两者之间插入 `get_case` 函数（含 `@router.get("/cases/{case_id}", response_model=CaseOut)` 装饰器），共 12 行，逐字采用 brief 给出的代码：

```python
@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用例详情（供详情页加载）。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    return case
```

- **未新增任何 import。** 已核对文件顶部（第 5–13 行）：`Depends`（fastapi）、`AsyncSession`（sqlalchemy.ext.asyncio）、`get_current_user_dep`（app.api.v1.auth）、`NotFoundError`（app.core.exceptions）、`get_db`（app.database）、`User`（app.models.system）、`TestCase` 与 `CaseOut`（app.models.testdesign / app.schemas.testdesign）均已存在，brief 所述属实，按现实为准无需适配。

## 路由顺序与冲突确认

- 新 `GET /cases/{case_id}` 放在 `GET /cases`（列表）之后——满足「列表在前、详情在后」的可读性约定。
- 同文件其它路径段为 `/modules`、`/apis`、`/scripts`、`/apis/import`，与 `/cases/{case_id}` 的首段 `/cases` 全部不同，不存在路径吞噬。
- FastAPI 路由按注册顺序匹配：`GET /cases`（字面量）与 `GET /cases/{case_id}`（参数化）为不同 path pattern，且 `/cases` 字面量优先；`/cases/123` 只会命中 `{case_id}` 路由，无冲突。

## Step 2 路由验证输出（全量）

```
DELETE /api/v1/design/cases/{case_id}
GET    /api/v1/design/cases
GET    /api/v1/design/cases/{case_id}
GET    /api/v1/suites/{suite_id}/cases
POST   /api/v1/design/cases
PUT    /api/v1/design/cases/{case_id}
PUT    /api/v1/suites/{suite_id}/cases
```

含预期 `GET    /api/v1/design/cases/{case_id}`。（输出中另有 `/api/v1/suites/{suite_id}/cases` 系其它 router 注册的路由，与本任务无关，未受改动影响。）

## Step 3 pytest 输出（全量）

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

============================= 13 passed in 0.23s ==============================
```

13 passed，与改动前一致，现有测试未受影响。按 brief 设计决策，本端点不新增集成测试（无 API 层基建，搭基建不成比例）。

## Step 4 提交

跳过——`F:\new_ai` 非 git 仓库（环境提示 `Is directory a git repo: No`）。

## 自评勾选

- [x] Step 1 实现：在 `testdesign.py` 指定位置逐字插入 `get_case` 函数
- [x] Step 2 启动后端验证路由存在：输出含 `GET    /api/v1/design/cases/{case_id}`
- [x] Step 3 pytest 全 PASS（13 passed）
- [x] Step 4 跳过（非 git 仓库）
- [x] 未新增 import（已核对顶部导入齐全）
- [x] 路由顺序正确（`/cases/{case_id}` 位于 `/cases` 列表之后）
- [x] 路径段无冲突（与 `/modules`、`/apis`、`/scripts` 首段均不同）
- [x] 无扩大改动范围

## 偏差 / 疑虑

无偏差。brief 所列全部 import 在文件顶部确实存在，代码逐字采用，未做任何适配。Step 2 路由打印输出中除预期路由外另出现 `/api/v1/suites/{suite_id}/cases`（GET/PUT）两条，属其它 router（`/suites`）注册的路由，因 `'cases' in r.path` 过滤被一并打印，与本任务无关，未受改动影响，无隐患。
