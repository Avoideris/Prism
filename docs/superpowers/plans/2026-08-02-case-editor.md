# 用例管理编辑器 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为用例管理补齐 ApiFox 风格的详情页编辑器（请求/断言/提取器/前置条件/UI 步骤），并把断言类型从 3 种扩展到 7 种。

**Architecture:** 列表页 `/design/cases` 跳转独立详情页 `/design/cases/[id]`。详情页持有单个 `CaseDraft` 状态，五个页签组件受控读写。`types.ts` 集中处理「后端 JSON 字符串 ↔ 前端对象」双向转换，`safeParse` 保证脏数据不白屏。后端仅两处改动：新增单条详情接口、扩展执行器断言。

**Tech Stack:** Next.js 14 App Router、React 18、TypeScript、SWR、Tailwind（设计 token）、Monaco Editor、FastAPI、SQLAlchemy 2.0 async、pytest

设计文档：`docs/superpowers/specs/2026-08-02-case-editor-design.md`

## Global Constraints

- **项目非 git 仓库**：`F:\new_ai` 下无 `.git`。各任务的「Commit」步骤无法执行——先征询用户是否 `git init`，未初始化前跳过提交步骤，其余步骤照常执行。
- **平台**：Windows 11 + bash shell。前端命令在 `F:\new_ai\frontend` 下跑，后端在 `F:\new_ai\backend` 下跑。
- **样式必须用设计 token，禁止裸 `slate-*`**：`components/ui/index.tsx` 已于 2026-08-02 重构为 token 体系。可用 token：文字 `text-foreground` / `text-muted-foreground` / `text-faint-foreground`，字号 `text-body` / `text-small`，边框 `border-border` / `border-input`，底色 `bg-card` / `bg-muted` / `bg-primary` / `bg-destructive`，语义色 `text-success` / `text-warning` / `text-destructive` / `text-accent`，焦点 `focus:border-ring focus:ring-2 focus:ring-ring/20`。注意 `design/cases/page.tsx` 仍是旧的 `slate-*` 写法，**不要照抄它的风格**。
- **复用现有 UI 组件**，不自造：`Button`（variant: primary/default/danger/ghost，size: sm/md）、`Input`、`Textarea`、`Select`、`Card`、`Modal`（props: open/onClose/title/children/footer?/width?）、`Tabs`（props: tabs `{key,label}[]` / active / onChange）、`PageHeader`（title/description?/actions?）、`EmptyState`（title?/action?）、`MethodBadge`、`StatusBadge`。全部从 `@/components/ui` 导入。
- **不新增 npm 依赖**：`monaco-editor` 与 `@monaco-editor/react` 已在 `package.json`。
- **不引入前端测试框架**：前端任务的验证手段是 `npm run type-check` + `npm run build`，外加浏览器手工确认。这是设计阶段已拍板的决策，不要顺手加 vitest。
- **空值策略**：`serializeCase` 把空数组/空对象写成 `null`，不写 `"[]"` / `"{}"`。
- **API 响应解包**：`lib/swr.ts` 的 `fetcher` 已自动解包 `{code,message,data}` 包装体；`response_model` 返回的裸数据原样透传。`/design/cases` 系列用的是 `response_model`（裸数据），写 hook 时不要重复解包。
- **JWT 与错误处理**：`lib/api.ts` 的 axios 实例已注入 token、已把 401 重定向到 `/login`、已在响应拦截器里 `return response.data`。直接用 `api.get/put/post`，返回值即业务数据。

---

## File Structure

**新建（前端）**
| 文件 | 职责 |
|---|---|
| `frontend/src/components/case-editor/types.ts` | `CaseDraft`/`Assertion` 等类型、`safeParse`、`parseCase`、`serializeCase`、`ASSERTION_TYPES`、`UI_ACTIONS` |
| `frontend/src/components/case-editor/CodeEditor.tsx` | Monaco 的 `dynamic(ssr:false)` 包装，隔离 SSR |
| `frontend/src/components/case-editor/RequestTab.tsx` | headers/params 键值对 + body 代码框 |
| `frontend/src/components/case-editor/AssertionsTab.tsx` | 断言行编辑（7 种类型，动态 expr） |
| `frontend/src/components/case-editor/ExtractorsTab.tsx` | 提取器行编辑 |
| `frontend/src/components/case-editor/PreconditionTab.tsx` | 主区 Monaco + 右侧脚本列表/依赖管理 |
| `frontend/src/components/case-editor/UiStepsTab.tsx` | UI 步骤行 + 元素两级下拉 |
| `frontend/src/app/(main)/design/cases/[id]/page.tsx` | 详情页外壳：加载/保存/dirty/错误态/页签装配 |

**修改**
| 文件 | 改动 |
|---|---|
| `backend/app/runner/api_runner.py` | `_assert` 加 `duration_ms` 参数 + 4 种新断言分支 |
| `backend/app/api/v1/testdesign.py` | 新增 `GET /cases/{case_id}` |
| `backend/tests/test_api_runner.py` | 新增断言类型测试 |
| `frontend/src/lib/hooks.ts` | `TestCaseItem` 扩展全字段、新增 `useCase`/`updateCase` |
| `frontend/src/app/(main)/design/cases/page.tsx` | 用例名改为跳转详情页的链接 |

---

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

## Task 2: 新增用例详情接口

**Files:**
- Modify: `backend/app/api/v1/testdesign.py`（在 `list_cases` 之后、`create_case` 之前插入）

**Interfaces:**
- Consumes: 无
- Produces: `GET /api/v1/design/cases/{case_id}` → `CaseOut`（裸对象，非 `{code,data}` 包装体）。Task 5 的 `useCase` hook 依赖此端点。

**背景：** 后端现有 `GET /design/cases`（列表）、`POST`、`PUT/{id}`、`DELETE/{id}`，唯独缺单条查询。详情页要支持刷新和分享 URL，必须有它。

**路由顺序说明：** FastAPI 按注册顺序匹配。`/cases/{case_id}` 与同文件的 `/cases`、`/scripts`、`/apis`、`/modules` 路径段不同，不存在吞噬问题。但**必须放在 `@router.get("/cases")` 之后**以保持代码可读性（列表在前、详情在后）。

- [ ] **Step 1: 实现**

在 `backend/app/api/v1/testdesign.py` 中，找到 `list_cases` 函数结尾（`return result.scalars().all()`）与 `@router.post("/cases", response_model=CaseOut)` 之间，插入：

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

无需新增 import——`TestCase`、`CaseOut`、`NotFoundError`、`get_current_user_dep`、`get_db`、`Depends`、`AsyncSession` 在该文件顶部均已导入。

- [ ] **Step 2: 启动后端验证端点存在**

```bash
cd "F:/new_ai/backend" && python -c "
from app.main import app
routes = [f'{list(r.methods)[0]:6} {r.path}' for r in app.routes if hasattr(r, 'methods') and 'cases' in r.path]
print('\n'.join(sorted(routes)))
"
```

预期输出含：`GET    /api/v1/design/cases/{case_id}`

- [ ] **Step 3: 确认现有测试未受影响**

```bash
cd "F:/new_ai/backend" && python -m pytest tests/ -v
```

预期：全部 PASS。

⚠️ 按设计文档决策，本端点**不写集成测试**——现有 `tests/` 无 API 层基建（无 httpx AsyncClient fixture、无 DB fixture），为单个 12 行端点搭一套基建不成比例。

- [ ] **Step 4: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add backend/app/api/v1/testdesign.py && git commit -m "feat(api): 新增用例详情接口 GET /design/cases/{id}"
```

---

## Task 3: 前端类型层与 JSON 转换（types.ts）

**Files:**
- Create: `frontend/src/components/case-editor/types.ts`

**Interfaces:**
- Consumes: Task 1 定义的 4 个断言 type 字面量
- Produces（后续所有前端任务都从这里 import）：
  - `interface CaseDraft` —— 详情页的内存态
  - `interface Assertion { type: string; expected: string | number; expr?: string }`
  - `interface Extractor { name: string; expr: string }`
  - `interface Dependency { name: string; version: string }`
  - `interface UiStep { action: string; element_id: number | null; value: string }`
  - `interface RequestPayload { headers: Record<string,string>; params: Record<string,string>; body: string }`
  - `interface CaseApiPayload` —— 后端 `CaseOut` 的 TS 镜像（5 字段为 `string | null`）
  - `function safeParse<T>(raw: string | null, fallback: T): T`
  - `function parseCase(raw: CaseApiPayload): CaseDraft`
  - `function serializeCase(d: CaseDraft): Record<string, unknown>`
  - `const ASSERTION_TYPES: { value: string; label: string; needsExpr: boolean }[]`
  - `const UI_ACTIONS: { value: string; label: string; needsValue: boolean }[]`

**关键约束：**
- `safeParse` 永不抛错，脏数据降级为 fallback 并 `console.warn`
- `serializeCase` 空数组/空对象 → `null`（不是 `"[]"`）
- `request.body` 在前端存**字符串**（因为要喂给 Monaco 编辑），序列化时若是空白串则整个 body 键省略

- [ ] **Step 1: 创建文件**

```ts
/**
 * 用例编辑器的类型与 JSON 边界转换。
 *
 * 后端 CaseOut 中 request/assertions/extractors/ui_steps/pre_dependencies
 * 五个字段是 JSON 序列化后的字符串，前端内存中用对象。所有转换集中在这里。
 */

// ==================== 后端载荷 ====================

/** 后端 CaseOut 的 TS 镜像。 */
export interface CaseApiPayload {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
  api_id: number | null;
  request: string | null;
  assertions: string | null;
  extractors: string | null;
  ui_steps: string | null;
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
  created_at?: string;
}

// ==================== 内存态 ====================

export interface Assertion {
  type: string;
  expected: string | number;
  expr?: string;
}

export interface Extractor {
  name: string;
  expr: string;
}

export interface Dependency {
  name: string;
  version: string;
}

export interface UiStep {
  action: string;
  element_id: number | null;
  value: string;
}

export interface RequestPayload {
  headers: Record<string, string>;
  params: Record<string, string>;
  /** body 以字符串保存，直接喂给 Monaco 编辑；保存时原样写回 JSON。 */
  body: string;
}

/** 详情页的内存态。 */
export interface CaseDraft {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string;
  url: string;
  api_id: number | null;
  request: RequestPayload;
  assertions: Assertion[];
  extractors: Extractor[];
  ui_steps: UiStep[];
  pre_language: string;
  pre_script: string;
  pre_ref_case_id: number | null;
  pre_dependencies: Dependency[];
}

// ==================== 常量 ====================

/**
 * 断言类型。value 必须与后端 api_runner._assert 的分支逐字对应。
 * needsExpr 决定界面是否显示 JSONPath/正则输入框。
 */
export const ASSERTION_TYPES = [
  { value: "status_code", label: "状态码等于", needsExpr: false },
  { value: "contains", label: "响应包含", needsExpr: false },
  { value: "jsonpath", label: "JSONPath 等于", needsExpr: true },
  { value: "gt", label: "JSONPath 大于", needsExpr: true },
  { value: "lt", label: "JSONPath 小于", needsExpr: true },
  { value: "regex", label: "正则匹配", needsExpr: false },
  { value: "rt_lt", label: "响应时间小于(ms)", needsExpr: false },
];

/** UI 步骤动作。needsValue 决定是否显示值输入框。 */
export const UI_ACTIONS = [
  { value: "click", label: "点击", needsValue: false },
  { value: "fill", label: "输入", needsValue: true },
  { value: "check", label: "校验文本", needsValue: true },
  { value: "wait", label: "等待(ms)", needsValue: true },
];

// ==================== JSON 边界 ====================

/**
 * 容错解析。脏数据（null / 空串 / 非法 JSON / null 字面量）一律降级为 fallback。
 * 绝不抛错——历史坏数据不应该让整个详情页白屏。
 */
export function safeParse<T>(raw: string | null, fallback: T): T {
  if (!raw) return fallback;
  try {
    const v = JSON.parse(raw);
    return (v ?? fallback) as T;
  } catch {
    console.warn("[case-editor] JSON 解析失败，已降级为空值:", raw?.slice(0, 80));
    return fallback;
  }
}

/** 后端载荷 → 内存态。 */
export function parseCase(raw: CaseApiPayload): CaseDraft {
  const req = safeParse<Record<string, unknown>>(raw.request, {});
  const rawBody = req.body;

  return {
    id: raw.id,
    project_id: raw.project_id,
    name: raw.name,
    case_type: raw.case_type || "api",
    method: raw.method || "GET",
    url: raw.url || "",
    api_id: raw.api_id,
    request: {
      headers: (req.headers as Record<string, string>) ?? {},
      params: (req.params as Record<string, string>) ?? {},
      body:
        rawBody === undefined || rawBody === null
          ? ""
          : typeof rawBody === "string"
            ? rawBody
            : JSON.stringify(rawBody, null, 2),
    },
    assertions: safeParse<Assertion[]>(raw.assertions, []),
    extractors: safeParse<Extractor[]>(raw.extractors, []),
    ui_steps: safeParse<UiStep[]>(raw.ui_steps, []),
    pre_language: raw.pre_language || "python",
    pre_script: raw.pre_script || "",
    pre_ref_case_id: raw.pre_ref_case_id,
    pre_dependencies: safeParse<Dependency[]>(raw.pre_dependencies, []),
  };
}

/** 空数组/空对象写 null，保持库里干净。 */
function nullIfEmpty(value: unknown[]): string | null {
  return value.length > 0 ? JSON.stringify(value) : null;
}

/** 内存态 → 后端载荷（PUT body）。 */
export function serializeCase(d: CaseDraft): Record<string, unknown> {
  const req: Record<string, unknown> = {};
  if (Object.keys(d.request.headers).length > 0) req.headers = d.request.headers;
  if (Object.keys(d.request.params).length > 0) req.params = d.request.params;
  if (d.request.body.trim()) req.body = d.request.body;

  return {
    name: d.name,
    case_type: d.case_type,
    method: d.method,
    url: d.url,
    api_id: d.api_id,
    request: Object.keys(req).length > 0 ? JSON.stringify(req) : null,
    assertions: nullIfEmpty(d.assertions),
    extractors: nullIfEmpty(d.extractors),
    ui_steps: nullIfEmpty(d.ui_steps),
    pre_language: d.pre_language,
    pre_script: d.pre_script.trim() || null,
    pre_ref_case_id: d.pre_ref_case_id,
    pre_dependencies: nullIfEmpty(d.pre_dependencies),
  };
}
```

- [ ] **Step 2: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。

⚠️ 若报 `Cannot find module` 之类，检查 `tsconfig.json` 的 `@/*` 路径别名是否覆盖 `src/components`（现有代码已在用 `@/components/ui`，应无问题）。

- [ ] **Step 3: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/types.ts && git commit -m "feat(case-editor): 类型层与 JSON 双向转换"
```

---

## Task 4: Monaco 代码编辑器包装

**Files:**
- Create: `frontend/src/components/case-editor/CodeEditor.tsx`

**Interfaces:**
- Consumes: 无
- Produces: `<CodeEditor value={string} onChange={(v: string) => void} language={string} height?={string} />` —— Task 5、7 使用

**背景：** `@monaco-editor/react` 在 Next.js App Router 下直接 import 会在构建期报 `window is not defined`（SSR 阶段无 window）。必须用 `next/dynamic` 且 `ssr: false`。本组件把这个坑隔离在一处，后续 AI 对话的代码渲染可直接复用。

- [ ] **Step 1: 创建文件**

```tsx
"use client";

import dynamic from "next/dynamic";

/**
 * Monaco 编辑器包装。
 *
 * 必须 ssr:false —— Monaco 依赖 window，SSR 阶段会报 "window is not defined"。
 * 这里统一隔离该问题，其他组件直接用 <CodeEditor />。
 */
const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center rounded-md border border-input bg-muted text-small text-muted-foreground">
      编辑器加载中...
    </div>
  ),
});

export function CodeEditor({
  value,
  onChange,
  language = "python",
  height = "320px",
}: {
  value: string;
  onChange: (value: string) => void;
  language?: string;
  height?: string;
}) {
  return (
    <div className="overflow-hidden rounded-md border border-input" style={{ height }}>
      <MonacoEditor
        height="100%"
        language={language}
        value={value}
        onChange={(v) => onChange(v ?? "")}
        options={{
          minimap: { enabled: false },
          fontSize: 13,
          lineNumbers: "on",
          scrollBeyondLastLine: false,
          automaticLayout: true,
          tabSize: 2,
          wordWrap: "on",
        }}
      />
    </div>
  );
}
```

⚠️ `wordWrap` 的值必须是字符串 `"on"`（不是布尔），这是 Monaco 的 API 约定；写成 `true` 会类型报错。

- [ ] **Step 2: 类型检查 + 构建验证 SSR 无碍**

```bash
cd "F:/new_ai/frontend" && npm run type-check && npm run build
```

预期：均通过。构建期**不得**出现 `window is not defined`。

⚠️ 若 build 阶段报 Monaco 相关 SSR 错误，说明 `dynamic` 的 `ssr:false` 没生效——检查是否误写成了顶层 `import Editor from "@monaco-editor/react"`。

- [ ] **Step 3: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/CodeEditor.tsx && git commit -m "feat(case-editor): Monaco 编辑器 SSR 安全包装"
```

---

## Task 5: hooks 层扩展

**Files:**
- Modify: `frontend/src/lib/hooks.ts`（`TestCaseItem` 定义约 35-42 行；`useCases`/`createCase` 约 108-124 行）

**Interfaces:**
- Consumes: Task 2 的 `GET /design/cases/{id}`；Task 3 的 `CaseApiPayload`
- Produces:
  - `useCase(id: number | null)` → SWR 结果，`data` 类型 `CaseApiPayload`
  - `updateCase(id: number, data: Record<string, unknown>): Promise<void>` —— 内部 mutate 详情 + 列表两个 key
  - `TestCaseItem` 扩展为 `CaseApiPayload` 的别名

**背景：** 现有 `TestCaseItem` 只有 6 个字段（id/project_id/name/case_type/method/url），列表页够用但详情页不够。后端 `CaseOut` 返回的是全字段，扩展类型不会破坏列表页（多出来的字段列表页不读）。

**缓存失效要点：** 列表 key 形如 `/design/cases?project_id=1&keyword=x`，含查询串。用 SWR 的函数式匹配批量失效，与文件中现有 `updateTestScript` 的 `startsWith` 写法保持一致。

- [ ] **Step 1: 替换 TestCaseItem 定义**

把 `frontend/src/lib/hooks.ts` 中的：

```ts
export interface TestCaseItem {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
}
```

替换为：

```ts
/** 用例（后端 CaseOut 全字段）。列表页只读前几个字段，详情页读全部。 */
export interface TestCaseItem {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
  api_id: number | null;
  request: string | null;
  assertions: string | null;
  extractors: string | null;
  ui_steps: string | null;
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
  created_at?: string;
}
```

- [ ] **Step 2: 新增 useCase 与 updateCase**

在现有 `createCase` 函数之后追加：

```ts
/** 单条用例详情（详情页用）。 */
export function useCase(id: number | null) {
  return useApi<TestCaseItem>(id ? `/design/cases/${id}` : null);
}

/** 更新用例。同时失效详情与列表两处缓存。 */
export async function updateCase(id: number, data: Record<string, unknown>) {
  await api.put(`/design/cases/${id}`, data);
  await mutate(`/design/cases/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/design/cases?"));
}
```

⚠️ `useApi`、`api`、`mutate` 在该文件顶部已导入，无需新增 import。

- [ ] **Step 3: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。若 `design/cases/page.tsx` 因 `TestCaseItem` 扩展而报错，说明它在某处构造了该类型的字面量——检查并修正（正常情况下它只消费不构造，应无影响）。

- [ ] **Step 4: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/lib/hooks.ts && git commit -m "feat(hooks): 用例类型扩展全字段 + useCase/updateCase"
```

---

## Task 6: 请求 / 断言 / 提取器 三个页签

**Files:**
- Create: `frontend/src/components/case-editor/RequestTab.tsx`
- Create: `frontend/src/components/case-editor/AssertionsTab.tsx`
- Create: `frontend/src/components/case-editor/ExtractorsTab.tsx`

**Interfaces:**
- Consumes: Task 3 的 `RequestPayload`/`Assertion`/`Extractor`/`ASSERTION_TYPES`；Task 4 的 `CodeEditor`
- Produces（Task 8 装配时使用）：
  - `<RequestTab value={RequestPayload} onChange={(v: RequestPayload) => void} />`
  - `<AssertionsTab value={Assertion[]} onChange={(v: Assertion[]) => void} />`
  - `<ExtractorsTab value={Extractor[]} onChange={(v: Extractor[]) => void} />`

三者都是**受控组件**：不持有自身状态，改动即 `onChange` 上抛。

**样式提醒：** 用 token（`text-muted-foreground` / `border-border` / `bg-card` 等），**不要用 `slate-*`**。

- [ ] **Step 1: 创建 RequestTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input } from "@/components/ui";
import { CodeEditor } from "./CodeEditor";
import type { RequestPayload } from "./types";

/** 键值对编辑器（headers / params 共用）。 */
function KeyValueEditor({
  label,
  value,
  onChange,
}: {
  label: string;
  value: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
}) {
  const entries = Object.entries(value);

  function updateKey(oldKey: string, newKey: string) {
    const next: Record<string, string> = {};
    for (const [k, v] of entries) next[k === oldKey ? newKey : k] = v;
    onChange(next);
  }

  function updateValue(key: string, v: string) {
    onChange({ ...value, [key]: v });
  }

  function remove(key: string) {
    const next = { ...value };
    delete next[key];
    onChange(next);
  }

  function add() {
    if ("" in value) return; // 已有空行，避免重复添加
    onChange({ ...value, "": "" });
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-small font-medium text-foreground">{label}</span>
        <Button variant="ghost" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加
        </Button>
      </div>
      {entries.length === 0 ? (
        <p className="text-small text-faint-foreground">暂无{label}</p>
      ) : (
        <div className="space-y-1.5">
          {entries.map(([k, v], i) => (
            <div key={i} className="flex items-center gap-2">
              <Input
                className="flex-1"
                placeholder="名称"
                value={k}
                onChange={(e) => updateKey(k, e.target.value)}
              />
              <Input
                className="flex-1"
                placeholder="值"
                value={v}
                onChange={(e) => updateValue(k, e.target.value)}
              />
              <button
                onClick={() => remove(k)}
                className="text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function RequestTab({
  value,
  onChange,
}: {
  value: RequestPayload;
  onChange: (v: RequestPayload) => void;
}) {
  return (
    <div className="space-y-6">
      <KeyValueEditor
        label="请求头"
        value={value.headers}
        onChange={(headers) => onChange({ ...value, headers })}
      />
      <KeyValueEditor
        label="查询参数"
        value={value.params}
        onChange={(params) => onChange({ ...value, params })}
      />
      <div className="space-y-2">
        <span className="text-small font-medium text-foreground">请求体（JSON）</span>
        <CodeEditor
          value={value.body}
          onChange={(body) => onChange({ ...value, body })}
          language="json"
          height="240px"
        />
      </div>
    </div>
  );
}
```

⚠️ `updateKey` 用 `Object.entries` 重建而非直接改键，是为了保留顺序。空键 `""` 作为"新行"的占位是有意为之——`add()` 里有防重入判断。

- [ ] **Step 2: 创建 AssertionsTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
import { ASSERTION_TYPES, type Assertion } from "./types";

export function AssertionsTab({
  value,
  onChange,
}: {
  value: Assertion[];
  onChange: (v: Assertion[]) => void;
}) {
  function update(index: number, patch: Partial<Assertion>) {
    onChange(value.map((a, i) => (i === index ? { ...a, ...patch } : a)));
  }

  function remove(index: number) {
    onChange(value.filter((_, i) => i !== index));
  }

  function add() {
    onChange([...value, { type: "status_code", expected: 200 }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          所有断言全部通过，用例才判定为通过。
        </p>
        <Button variant="default" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加断言
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无断言" />
      ) : (
        <div className="space-y-2">
          {value.map((a, i) => {
            const meta = ASSERTION_TYPES.find((t) => t.value === a.type);
            return (
              <div key={i} className="flex items-center gap-2">
                <Select
                  className="w-44"
                  value={a.type}
                  onChange={(e) => update(i, { type: e.target.value })}
                >
                  {ASSERTION_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>

                {meta?.needsExpr && (
                  <Input
                    className="flex-1 font-mono"
                    placeholder="$.data.token"
                    value={a.expr ?? ""}
                    onChange={(e) => update(i, { expr: e.target.value })}
                  />
                )}

                <Input
                  className={meta?.needsExpr ? "w-48" : "flex-1"}
                  placeholder="期望值"
                  value={String(a.expected ?? "")}
                  onChange={(e) => update(i, { expected: e.target.value })}
                />

                <button
                  onClick={() => remove(i)}
                  className="text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            );
          })}
        </div>
      )}

      <p className="text-small text-faint-foreground">
        JSONPath 目前支持 <code className="font-mono">$.a.b.c</code> 形式的逐层取值。
      </p>
    </div>
  );
}
```

⚠️ `expected` 统一以字符串上抛。后端 `_compare_num` 用 `float()` 转换、`status_code` 用 `==` 比较——**注意 `status_code` 的 `expected` 若是字符串 `"200"`，与 `int` 200 比较会失败**。这是已知取舍：Task 8 的保存逻辑会把纯数字字符串转回 number，见 Task 8 Step 3。

- [ ] **Step 3: 创建 ExtractorsTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, EmptyState } from "@/components/ui";
import type { Extractor } from "./types";

export function ExtractorsTab({
  value,
  onChange,
}: {
  value: Extractor[];
  onChange: (v: Extractor[]) => void;
}) {
  function update(index: number, patch: Partial<Extractor>) {
    onChange(value.map((x, i) => (i === index ? { ...x, ...patch } : x)));
  }

  function remove(index: number) {
    onChange(value.filter((_, i) => i !== index));
  }

  function add() {
    onChange([...value, { name: "", expr: "" }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          提取的变量可在后续用例中用 <code className="font-mono">${"{名称}"}</code> 引用。
        </p>
        <Button variant="default" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加提取器
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无提取器" />
      ) : (
        <div className="space-y-2">
          {value.map((x, i) => (
            <div key={i} className="flex items-center gap-2">
              <Input
                className="w-56"
                placeholder="变量名，如 token"
                value={x.name}
                onChange={(e) => update(i, { name: e.target.value })}
              />
              <Input
                className="flex-1 font-mono"
                placeholder="$.data.token"
                value={x.expr}
                onChange={(e) => update(i, { expr: e.target.value })}
              />
              <button
                onClick={() => remove(i)}
                className="text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 4: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。

- [ ] **Step 5: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/ && git commit -m "feat(case-editor): 请求/断言/提取器三个页签"
```

---

## Task 7: 前置条件与 UI 步骤两个页签

**Files:**
- Create: `frontend/src/components/case-editor/PreconditionTab.tsx`
- Create: `frontend/src/components/case-editor/UiStepsTab.tsx`

**Interfaces:**
- Consumes: Task 3 的 `Dependency`/`UiStep`/`UI_ACTIONS`；Task 4 的 `CodeEditor`；现有 hooks `useTestScripts`/`useElementPages`/`useElements`/`useCases`
- Produces（Task 8 装配时使用）：
  - `<PreconditionTab draft={CaseDraft} onChange={(patch: Partial<CaseDraft>) => void} projectId={number} />`
  - `<UiStepsTab value={UiStep[]} onChange={(v: UiStep[]) => void} projectId={number} />`

⚠️ `PreconditionTab` 的 `onChange` 收的是 **`Partial<CaseDraft>` 补丁**（因为它要同时改 `pre_script`/`pre_language`/`pre_ref_case_id`/`pre_dependencies` 四个字段），与 Task 6 三个页签的整值替换风格不同——这是有意的。

- [ ] **Step 1: 创建 PreconditionTab.tsx**

```tsx
"use client";

import { Trash2, Plus, FileCode } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import { useTestScripts, useCases } from "@/lib/hooks";
import { CodeEditor } from "./CodeEditor";
import type { CaseDraft, Dependency } from "./types";

export function PreconditionTab({
  draft,
  onChange,
  projectId,
}: {
  draft: CaseDraft;
  onChange: (patch: Partial<CaseDraft>) => void;
  projectId: number;
}) {
  const { data: scripts } = useTestScripts(projectId);
  const { data: allCases } = useCases(projectId);

  // 排除自身，防止自引用死循环
  const refCandidates = (allCases ?? []).filter((c) => c.id !== draft.id);

  /** 引入脚本模板：复制 content 进 pre_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (draft.pre_script.trim() && !confirm(`将覆盖当前前置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ pre_script: content });
  }

  function updateDep(index: number, patch: Partial<Dependency>) {
    onChange({
      pre_dependencies: draft.pre_dependencies.map((d, i) =>
        i === index ? { ...d, ...patch } : d
      ),
    });
  }

  return (
    <div className="flex gap-5">
      {/* 主区 */}
      <div className="flex-1 space-y-4">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">引用用例</span>
            <Select
              className="w-56"
              value={draft.pre_ref_case_id ?? ""}
              onChange={(e) =>
                onChange({
                  pre_ref_case_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">无</option>
              {refCandidates.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </Select>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">语言</span>
            <Select
              className="w-32"
              value={draft.pre_language}
              onChange={(e) => onChange({ pre_language: e.target.value })}
            >
              <option value="python">Python</option>
              <option value="javascript">JavaScript</option>
            </Select>
          </div>
        </div>

        {draft.pre_language !== "python" && (
          <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
            JS 前置脚本可保存，但执行引擎暂不支持，运行时会跳过。
          </p>
        )}

        <CodeEditor
          value={draft.pre_script}
          onChange={(pre_script) => onChange({ pre_script })}
          language={draft.pre_language === "python" ? "python" : "javascript"}
          height="360px"
        />

        <p className="text-small text-faint-foreground">
          可用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code> 写入变量，
          或读写 <code className="font-mono">variables</code> 字典。
        </p>
      </div>

      {/* 右侧栏 */}
      <div className="w-72 shrink-0 space-y-4">
        {/* 脚本列表 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center gap-1.5 text-small font-medium text-foreground">
            <FileCode className="h-4 w-4" /> 脚本列表
          </div>
          {!scripts || scripts.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无脚本模板</p>
          ) : (
            <div className="space-y-1.5">
              {scripts.map((s) => (
                <div
                  key={s.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-border px-2 py-1.5"
                >
                  <span className="truncate text-small text-foreground" title={s.name}>
                    {s.name}
                  </span>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => importScript(s.content, s.name)}
                  >
                    引入
                  </Button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            引入即复制，此后修改不影响原脚本。
          </p>
        </Card>

        {/* 依赖管理 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-small font-medium text-foreground">依赖管理</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                onChange({
                  pre_dependencies: [...draft.pre_dependencies, { name: "", version: "" }],
                })
              }
            >
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>

          {draft.pre_dependencies.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无依赖</p>
          ) : (
            <div className="space-y-1.5">
              {draft.pre_dependencies.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <Input
                    className="flex-1"
                    placeholder="包名"
                    value={d.name}
                    onChange={(e) => updateDep(i, { name: e.target.value })}
                  />
                  <Input
                    className="w-20"
                    placeholder="版本"
                    value={d.version}
                    onChange={(e) => updateDep(i, { version: e.target.value })}
                  />
                  <button
                    onClick={() =>
                      onChange({
                        pre_dependencies: draft.pre_dependencies.filter((_, j) => j !== i),
                      })
                    }
                    className="text-faint-foreground transition-colors hover:text-destructive"
                    aria-label="删除"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            依赖当前仅作记录，执行时不会自动安装。
          </p>
        </Card>
      </div>
    </div>
  );
}
```

⚠️ `useTestScripts(projectId)` 返回的项含 `content` 字段（见 `hooks.ts` 的 `TestScriptItem`），`importScript` 依赖它。

- [ ] **Step 2: 创建 UiStepsTab.tsx**

```tsx
"use client";

import { useEffect, useState } from "react";
import { Trash2, Plus, AlertTriangle } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
import { useElementPages } from "@/lib/hooks";
import api from "@/lib/api";
import { UI_ACTIONS, type UiStep } from "./types";

interface FlatElement {
  id: number;
  name: string;
  pageName: string;
}

export function UiStepsTab({
  value,
  onChange,
  projectId,
}: {
  value: UiStep[];
  onChange: (v: UiStep[]) => void;
  projectId: number;
}) {
  const { data: pages } = useElementPages(projectId);
  const [elements, setElements] = useState<FlatElement[]>([]);

  // 后端无「按项目列全部元素」接口，需按页面逐个拉取后聚合
  useEffect(() => {
    if (!pages || pages.length === 0) {
      setElements([]);
      return;
    }
    let cancelled = false;
    Promise.all(
      pages.map((p) =>
        api
          .get(`/elements?page_id=${p.id}`)
          .then((res) => {
            const list = (res as unknown as { data?: { id: number; name: string }[] }).data ?? [];
            return list.map((e) => ({ id: e.id, name: e.name, pageName: p.name }));
          })
          .catch(() => [] as FlatElement[])
      )
    ).then((groups) => {
      if (!cancelled) setElements(groups.flat());
    });
    return () => {
      cancelled = true;
    };
  }, [pages]);

  function update(index: number, patch: Partial<UiStep>) {
    onChange(value.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  }

  // 按页面分组，供 optgroup 渲染
  const grouped = elements.reduce<Record<string, FlatElement[]>>((acc, e) => {
    (acc[e.pageName] ??= []).push(e);
    return acc;
  }, {});

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
        <p className="text-small text-warning">
          UI 步骤可以保存，但执行引擎（Playwright）尚未接入，保存的步骤暂不会被执行。
        </p>
      </div>

      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          步骤引用元素管理中的定位器，页面改版只需改元素，用例自动生效。
        </p>
        <Button
          variant="default"
          size="sm"
          onClick={() => onChange([...value, { action: "click", element_id: null, value: "" }])}
        >
          <Plus className="h-3.5 w-3.5" /> 添加步骤
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无步骤" />
      ) : (
        <div className="space-y-2">
          {value.map((s, i) => {
            const meta = UI_ACTIONS.find((a) => a.value === s.action);
            return (
              <div key={i} className="flex items-center gap-2">
                <span className="w-6 text-small text-faint-foreground">{i + 1}</span>
                <Select
                  className="w-32"
                  value={s.action}
                  onChange={(e) => update(i, { action: e.target.value })}
                >
                  {UI_ACTIONS.map((a) => (
                    <option key={a.value} value={a.value}>
                      {a.label}
                    </option>
                  ))}
                </Select>

                <Select
                  className="flex-1"
                  value={s.element_id ?? ""}
                  onChange={(e) =>
                    update(i, { element_id: e.target.value ? Number(e.target.value) : null })
                  }
                >
                  <option value="">选择元素</option>
                  {Object.entries(grouped).map(([pageName, list]) => (
                    <optgroup key={pageName} label={pageName}>
                      {list.map((el) => (
                        <option key={el.id} value={el.id}>
                          {el.name}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </Select>

                {meta?.needsValue && (
                  <Input
                    className="w-48"
                    placeholder="值"
                    value={s.value}
                    onChange={(e) => update(i, { value: e.target.value })}
                  />
                )}

                <button
                  onClick={() => onChange(value.filter((_, j) => j !== i))}
                  className="text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
```

⚠️ `/elements` 返回的是 `{code,message,data}` 包装体（该端点手写返回，非 `response_model`）。`lib/api.ts` 的拦截器已取过一层 `response.data`，所以这里再取 `.data` 才是数组——与 `lib/swr.ts` 中 `fetcher` 的解包逻辑一致。

- [ ] **Step 3: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。若 `useTestScripts` 返回类型不含 `content`，去 `hooks.ts` 确认 `TestScriptItem` 定义。

- [ ] **Step 4: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/ && git commit -m "feat(case-editor): 前置条件与 UI 步骤页签"
```

---

## Task 8: 详情页外壳与列表页跳转

**Files:**
- Create: `frontend/src/app/(main)/design/cases/[id]/page.tsx`
- Modify: `frontend/src/app/(main)/design/cases/page.tsx`（用例名单元格改为链接）

**Interfaces:**
- Consumes: Task 3 的 `parseCase`/`serializeCase`/`CaseDraft`；Task 5 的 `useCase`/`updateCase`；Task 6、7 的五个页签组件
- Produces: 路由 `/design/cases/[id]`

**背景：** 这是装配层。持有唯一的 `CaseDraft` 状态，负责加载、脏标记、保存、错误态、页签切换。

**`expected` 数字回转（重要）：** Task 6 的断言编辑器把 `expected` 统一以字符串上抛，但后端 `status_code` 用 `==` 严格比较，字符串 `"200"` ≠ 整数 `200`。保存前需把纯数字字符串转回 number。

- [ ] **Step 1: 创建详情页**

```tsx
"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Loader2, Save } from "lucide-react";
import { Button, Card, Input, Select, Tabs } from "@/components/ui";
import { useCase, updateCase } from "@/lib/hooks";
import {
  parseCase,
  serializeCase,
  type CaseDraft,
  type Assertion,
} from "@/components/case-editor/types";
import { RequestTab } from "@/components/case-editor/RequestTab";
import { AssertionsTab } from "@/components/case-editor/AssertionsTab";
import { ExtractorsTab } from "@/components/case-editor/ExtractorsTab";
import { PreconditionTab } from "@/components/case-editor/PreconditionTab";
import { UiStepsTab } from "@/components/case-editor/UiStepsTab";

/** 纯数字字符串转 number，供后端严格比较（如 status_code == 200）。 */
function normalizeAssertions(list: Assertion[]): Assertion[] {
  return list.map((a) => {
    const raw = String(a.expected ?? "").trim();
    const isNumeric = raw !== "" && !Number.isNaN(Number(raw));
    return { ...a, expected: isNumeric ? Number(raw) : a.expected };
  });
}

export default function CaseDetailPage() {
  const params = useParams();
  const router = useRouter();
  const caseId = Number(params.id);

  const { data, error, isLoading } = useCase(Number.isFinite(caseId) ? caseId : null);

  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("request");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");

  // 首次拿到数据时初始化草稿；后续 mutate 不覆盖用户正在编辑的内容
  useEffect(() => {
    if (data && !draft) setDraft(parseCase(data));
  }, [data, draft]);

  // 未保存时拦截关闭/刷新
  useEffect(() => {
    if (!dirty) return;
    function onBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  function patch(p: Partial<CaseDraft>) {
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
  }

  function goBack() {
    if (dirty && !confirm("有未保存的修改，确认离开？")) return;
    router.push("/design/cases");
  }

  async function handleSave() {
    if (!draft) return;
    setSaving(true);
    setSaveError("");
    try {
      const payload = serializeCase({
        ...draft,
        assertions: normalizeAssertions(draft.assertions),
      });
      await updateCase(draft.id, payload);
      setDirty(false);
    } catch (e) {
      setSaveError((e as { detail?: string })?.detail ?? "保存失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20 text-muted-foreground">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中...
      </div>
    );
  }

  if (error || !draft) {
    return (
      <Card className="p-10 text-center">
        <p className="text-body text-muted-foreground">用例不存在或加载失败</p>
        <div className="mt-4">
          <Button variant="default" onClick={() => router.push("/design/cases")}>
            返回列表
          </Button>
        </div>
      </Card>
    );
  }

  const tabs = [
    { key: "request", label: "请求" },
    { key: "assertions", label: "断言" },
    { key: "extractors", label: "提取器" },
    { key: "precondition", label: "前置条件" },
    ...(draft.case_type === "ui" ? [{ key: "ui_steps", label: "UI 步骤" }] : []),
  ];

  return (
    <div className="space-y-5">
      {/* 头部 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <button
            onClick={goBack}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="返回"
          >
            <ArrowLeft className="h-5 w-5" />
          </button>
          <Input
            className="w-72 text-body font-medium"
            value={draft.name}
            onChange={(e) => patch({ name: e.target.value })}
          />
          {dirty && <span className="text-small text-warning">未保存</span>}
        </div>
        <Button variant="primary" onClick={handleSave} disabled={saving}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          {saving ? "保存中..." : "保存"}
        </Button>
      </div>

      {saveError && (
        <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
          {saveError}
        </p>
      )}

      {/* 方法 + URL */}
      <Card className="flex items-center gap-2 p-3">
        <Select
          className="w-28"
          value={draft.method}
          onChange={(e) => patch({ method: e.target.value })}
        >
          <option>GET</option>
          <option>POST</option>
          <option>PUT</option>
          <option>DELETE</option>
          <option>PATCH</option>
        </Select>
        <Input
          className="flex-1 font-mono"
          placeholder="/api/xxx"
          value={draft.url}
          onChange={(e) => patch({ url: e.target.value })}
        />
        <Select
          className="w-24"
          value={draft.case_type}
          onChange={(e) => patch({ case_type: e.target.value })}
        >
          <option value="api">API</option>
          <option value="ui">UI</option>
        </Select>
      </Card>

      {/* 页签 */}
      <Card className="p-4">
        <Tabs tabs={tabs} active={tab} onChange={setTab} />
        <div className="pt-5">
          {tab === "request" && (
            <RequestTab value={draft.request} onChange={(request) => patch({ request })} />
          )}
          {tab === "assertions" && (
            <AssertionsTab
              value={draft.assertions}
              onChange={(assertions) => patch({ assertions })}
            />
          )}
          {tab === "extractors" && (
            <ExtractorsTab
              value={draft.extractors}
              onChange={(extractors) => patch({ extractors })}
            />
          )}
          {tab === "precondition" && (
            <PreconditionTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
          {tab === "ui_steps" && draft.case_type === "ui" && (
            <UiStepsTab
              value={draft.ui_steps}
              onChange={(ui_steps) => patch({ ui_steps })}
              projectId={draft.project_id}
            />
          )}
        </div>
      </Card>
    </div>
  );
}
```

⚠️ 若 `case_type` 从 `ui` 改回 `api` 且当前停在 UI 步骤页签，`tabs` 数组会不含该 key，`Tabs` 组件不会崩（只是没有高亮项），内容区也因 `&&` 判断而不渲染。可接受。

- [ ] **Step 2: 列表页用例名改为跳转链接**

在 `frontend/src/app/(main)/design/cases/page.tsx` 顶部 import 区加：

```tsx
import Link from "next/link";
```

把用例名单元格由：

```tsx
                  <td className="px-4 py-3">
                    <span className="flex items-center gap-2 font-medium text-slate-900">
                      <FlaskConical className="h-4 w-4 text-indigo-500" />
                      {c.name}
                    </span>
                  </td>
```

改为：

```tsx
                  <td className="px-4 py-3">
                    <Link
                      href={`/design/cases/${c.id}`}
                      className="flex items-center gap-2 font-medium text-slate-900 hover:text-indigo-600"
                    >
                      <FlaskConical className="h-4 w-4 text-indigo-500" />
                      {c.name}
                    </Link>
                  </td>
```

⚠️ 此处保留该文件既有的 `slate-*` 风格，避免单元格与周围表格不协调。整页的 token 迁移不属于本次范围。

- [ ] **Step 3: 类型检查 + 构建**

```bash
cd "F:/new_ai/frontend" && npm run type-check && npm run build
```

预期：均通过，且无 `window is not defined`。

- [ ] **Step 4: 手工验证**

启动前后端：

```bash
cd "F:/new_ai/backend" && python -m uvicorn app.main:app --reload --port 8000
```

```bash
cd "F:/new_ai/frontend" && npm run dev
```

浏览器逐项确认：
1. `/design/cases` 点击用例名 → 进入详情页
2. 详情页按 F5 刷新 → 正常加载（验证 Task 2 的详情接口）
3. 请求页签：添加 header、填 body JSON（Monaco 有语法高亮与行号）
4. 断言页签：下拉有 7 项；选「JSONPath 大于」时出现 expr 输入框，选「状态码等于」时消失
5. 前置条件：右侧脚本列表点「引入」→ 代码进入编辑器；改动代码后去 `/design/cases` 确认脚本模板本身未变
6. 改任意字段 → 头部出现「未保存」；点返回箭头 → 弹确认框
7. 保存 → 「未保存」消失；刷新页面数据仍在
8. 把类型改为 UI → 出现「UI 步骤」页签且带黄色提示条；改回 API → 页签消失

- [ ] **Step 5: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/app/\(main\)/design/cases/ && git commit -m "feat(case-editor): 用例详情页与列表页跳转"
```

---

## 完成标准

全部任务完成后，逐条核对设计文档的验收标准：

- [ ] 列表页点击用例名进入详情页，各页签均可编辑并保存，保存后刷新数据不丢失
- [ ] 刷新详情页、新标签页打开 URL 均正常加载
- [ ] 前置条件从脚本列表「引入」后修改代码，原脚本模板不受影响
- [ ] 七种断言类型在界面可选，且四种新类型在后端真实执行
- [ ] `case_type=api` 时 UI 步骤页签隐藏；`ui` 时显示且带未接入提示
- [ ] `npm run type-check` 与 `npm run build` 通过
- [ ] `python -m pytest tests/ -v` 全部通过

**已知遗留（设计阶段明确的非目标，不在本计划范围）：**
- UI 步骤存而不执行（Playwright 未接入）
- JS 前置脚本存而不执行（`api_runner` 仅支持 python）
- 依赖仅记录不安装
- 用户提出「实现完再改措辞」——上述三处提示文案待完成后统一调整

