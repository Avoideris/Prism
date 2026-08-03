# 用例管理编辑器设计

日期：2026-08-02
状态：待实现

## 背景

需求文档第 21 行要求用例管理「页面参考 apifox，支持新增页面可切换断言、提取器、前置条件（支持引用用例，编写 python/js）代码。前置条件旁边增加一个依赖管理……旁边加一个脚本列表，可以维护前置脚本列表，然后前置条件的时候可以选择对应的脚本（可编辑，但编辑不会影响原来的脚本）」。

审计发现：后端数据层与 API 已完整就绪（`TestCase` 表含 `assertions`/`extractors`/`pre_script`/`pre_ref_case_id`/`pre_dependencies`，`TestScript` 模板表及 `/design/scripts` CRUD 齐备，`lib/hooks.ts` 已导出 `useTestScripts` 等函数），但前端 `design/cases/page.tsx` 仅 205 行，新建表单只有 `name`/`case_type`/`method`/`url` 四个字段。后端能力存在但用户无法触达。

本设计补齐前端编辑器，并扩展断言类型。

## 目标

- 用例详情页支持页签化编辑：请求、断言、提取器、前置条件（四者恒显示），UI 步骤（仅 `case_type=ui` 显示）
- 前置条件支持引用用例、Python/JS 代码、脚本模板引入（复制脱钩）、依赖管理
- 断言类型从 3 种扩展到 7 种，同步扩展执行器
- UI 步骤可编辑保存，但明确标注执行引擎未接入

## 非目标

- 不接入 Playwright（UI 步骤存而不执行，独立任务）
- 不实现 JS 前置脚本执行（`api_runner` 明确不支持，需嵌入 JS 引擎）
- 不实现依赖自动安装（`pre_dependencies` 仅记录）
- 不引入前端测试框架（独立决策，本轮靠 type-check + build 把关）

## 架构

### 形态：独立详情页

列表页 `/design/cases` 点击用例名跳转 `/design/cases/[id]`。详情页整屏宽度可用，支持刷新、新标签页打开、分享 URL。

### 文件结构

```
frontend/src/app/(main)/design/cases/[id]/page.tsx   外壳：加载/保存/页签切换
frontend/src/components/case-editor/
  types.ts              JSON 字段类型 + parseCase/serializeCase/safeParse
  CodeEditor.tsx        Monaco 的 dynamic 包装（ssr: false）
  RequestTab.tsx        headers/params 键值对 + body 代码框
  AssertionsTab.tsx     断言行编辑（7 种类型）
  ExtractorsTab.tsx     提取器行编辑
  PreconditionTab.tsx   主区 Monaco + 右侧脚本列表/依赖管理
  UiStepsTab.tsx        步骤行 + 元素两级下拉
```

每个页签是独立单元，可单独理解与修改。`types.ts` 集中处理 JSON 字符串与对象的双向转换。`CodeEditor.tsx` 隔离 Monaco 的 SSR 问题，后续 AI 对话的代码渲染可复用。

## 数据流

### JSON 边界

后端 `CaseOut` 中 `request`/`assertions`/`extractors`/`ui_steps`/`pre_dependencies` 五个字段为 `string | null`（JSON 序列化后的文本）。前端在内存中使用对象。

加载：
```
GET /design/cases/{id} → CaseOut
      ↓ parseCase()
    CaseDraft（五字段为对象/数组）
      ↓ props
    各页签组件受控读写
```

保存：
```
    CaseDraft
      ↓ serializeCase()
PUT /design/cases/{id}
```

### safeParse 永不抛错

```ts
function safeParse<T>(raw: string | null, fallback: T): T {
  if (!raw) return fallback;
  try {
    const v = JSON.parse(raw);
    return v ?? fallback;
  } catch {
    console.warn("字段 JSON 解析失败，已降级为空值");
    return fallback;
  }
}
```

历史脏数据（`null`、空串、非法 JSON）一律降级为空数组或空对象，不允许整页白屏。解析失败时 `console.warn` 留痕，但不打断用户操作。

### 空值策略

`serializeCase` 遇到空数组或空对象时写入 `null`，而非 `"[]"`/`"{}"`。理由：数据库中更干净，且 `safeParse` 对两种形式都能正确降级。

### 状态管理

详情页单个 `useState<CaseDraft>`，子页签通过 `value` + `onChange` 受控。不引入 zustand——仅单页面使用，`useState` 足够。`dirty` 标记跟踪未保存改动。

保存成功后 `mutate` 列表页 SWR key（`/design/cases?project_id=...`），保证返回列表时数据最新。

## 页签设计

### 请求页签

对应 `request` 字段，结构 `{headers: {}, params: {}, body: any}`。

- headers / params：键值对行编辑（key 输入框 + value 输入框 + 删除按钮 + 末尾添加按钮）
- body：`CodeEditor`，language=json
- method 下拉与 url 输入框位于页签外的详情页头部（这两个是 `TestCase` 的独立列，不属于 `request`）

### 断言页签

对应 `assertions` 字段，结构 `[{type, expected, expr?}]`。

| UI 显示 | type | expr 用途 | 执行器现状 |
|---|---|---|---|
| 状态码等于 | `status_code` | — | 已支持 |
| 响应包含 | `contains` | — | 已支持 |
| JSONPath 等于 | `jsonpath` | JSONPath | 已支持 |
| JSONPath 大于 | `gt` | JSONPath | 本轮新增 |
| JSONPath 小于 | `lt` | JSONPath | 本轮新增 |
| 正则匹配 | `regex` | 正则表达式 | 本轮新增 |
| 响应时间小于(ms) | `rt_lt` | — | 本轮新增 |

选择类型时动态显示或隐藏 `expr` 输入框（`status_code`、`contains`、`rt_lt` 不需要 `expr`）。

### 提取器页签

对应 `extractors` 字段，结构 `[{name, expr}]`。两列行编辑。附说明文字「提取的变量可在后续用例中用 `${name}` 引用」——与 `api_runner._render` 的替换语法一致。

### 前置条件页签

主区 + 右侧边栏布局。

主区：
- 引用用例下拉（`pre_ref_case_id`）：选项为同项目其他用例，**排除当前用例自身**以防自引用
- 语言单选（`pre_language`）：Python / JS
- `CodeEditor`（`pre_script`），language 随语言单选切换

右侧边栏上半——脚本列表：
- 数据源 `/design/scripts?project_id=`
- 每项一个「引入」按钮，点击后**将脚本 content 复制进 `pre_script`**，覆盖前 confirm
- 复制即脱钩，这正是需求「编辑不影响原来的脚本」的实现方式

右侧边栏下半——依赖管理：
- 对应 `pre_dependencies`，结构 `[{name, version}]`，行编辑
- 附说明「依赖当前仅记录，执行时不会自动安装」——与 `api_runner` 仅透传的实际行为一致

JS 语言选项保留（需求要求），但需在界面标注「JS 前置脚本暂不执行」，因 `api_runner._run_precondition` 对非 python 语言直接跳过。

### UI 步骤页签

对应 `ui_steps` 字段，结构 `[{action, element_id, value}]`。仅在 `case_type=ui` 时显示。

- 每行：动作下拉（click/fill/check/wait）+ 元素下拉 + 值输入框
- 元素下拉：后端无「按项目列全部元素」接口，需先 `/elements/pages?project_id=` 拉页面，再对每个页面 `/elements?page_id=` 拉元素，前端聚合为两级分组下拉（`<optgroup>` 按页面名分组）。现有 `useElements(pageId)` 是单页面 hook，N 个页面需 N 次请求——本轮在 `UiStepsTab` 内用一次 `Promise.all` 聚合拉取，不改后端；若页面数量增长成为瓶颈，再考虑加后端聚合接口
- 页签顶部黄色提示条：**「UI 步骤可保存，但执行引擎（Playwright）尚未接入，保存的步骤暂不会被执行」**

## 后端改动

### 1. 新增单条详情接口

`backend/app/api/v1/testdesign.py`，约 12 行：

```python
@router.get("/cases/{case_id}", response_model=CaseOut)
async def get_case(
    case_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """用例详情。"""
    case = await db.get(TestCase, case_id)
    if not case:
        raise NotFoundError("用例不存在")
    return case
```

放置于现有 `@router.get("/cases")` 之后。与 `/scripts`、`/apis`、`/modules` 等路径前缀不同，不存在路由吞噬问题。

### 2. 扩展 api_runner 断言

`backend/app/runner/api_runner.py`：

`_assert` 签名增加 `duration_ms` 参数（`rt_lt` 需要）：
```python
def _assert(self, case: dict, response: dict, duration_ms: int = 0) -> list[dict]:
```

调用处 `_do_request` 传 `self._assert(case, step.response, step.duration_ms)`。现有代码中 `step.duration_ms` 在 `_assert` 调用之前已赋值，顺序正确，直接传递即可。需确认 `step.response["body"]` 对非 JSON 响应（`_safe_json` 返回的纯文本）的处理：`jsonpath`/`gt`/`lt` 在 body 为字符串时应返回 failed 而非抛异常，`_jsonpath` 已对非 dict 返回 None，需确认其它分支同样容忍。

新增四个分支：
- `gt` / `lt`：JSONPath 取值后数值比较。取不到值、非 dict body 或非数值类型返回 failed，不抛异常
- `regex`：`re.search` 对响应体字符串匹配（body 为对象时先 `json.dumps`）
- `rt_lt`：比较 `duration_ms < expected`，`expected` 比较 int

### 3. hooks.ts 扩展（前端，非后端）

`TestCaseItem` 接口从 6 个字段扩展至 `CaseOut` 全字段。`createCase` 参数扩展。新增 `useCase(id)`、`updateCase(id, data)`。

注意 `updateCase` 后需 `mutate` 两个 key：详情 `/design/cases/{id}` 与列表 `/design/cases?...`（列表 key 含查询串，用 `mutate` 的函数式匹配，与现有 `updateTestScript` 的 `startsWith` 写法一致）。

## 错误处理

| 场景 | 处理 |
|---|---|
| 加载失败（不存在/无权限） | 详情页显示错误态 + 「返回列表」按钮，不白屏 |
| 保存失败 | 顶部红色横幅显示后端 `detail`，草稿保留不丢失 |
| 脏 JSON | `safeParse` 降级为空值 + `console.warn` |
| 未保存离开 | `beforeunload` + 路由拦截 confirm |
| Monaco 加载失败 | `dynamic` 的 `loading` 态显示占位，不影响其他页签 |

## 测试

### 后端（pytest）

与现有 `tests/test_api_runner.py` 同风格，新增断言类型测试：
- 四种新断言各覆盖通过与失败两条路径
- `gt` / `lt` 遇到非数值或取不到值时返回 failed 而非抛异常
- `rt_lt` 的 `duration_ms` 参数正确传递

现有 `tests/` 无 API 层测试基建（无 httpx AsyncClient fixture），新增详情接口不写集成测试，保持与现有测试风格一致。

### 前端

项目当前无前端测试框架（`package.json` 中无 jest/vitest/testing-library）。本轮不引入——属独立决策。质量靠 `npm run type-check` 与 `npm run build` 把关。

## 技术风险

**Monaco 的 SSR**：Next.js App Router 下必须 `dynamic(() => import("@monaco-editor/react"), { ssr: false })`，否则构建期报 `window is not defined`。封装在 `CodeEditor.tsx` 中隔离。`monaco-editor` 与 `@monaco-editor/react` 已在 `package.json`，无需新装依赖。

**JSON 双向转换**：五个字段的解析与序列化是主要 bug 源。集中在 `types.ts`，配合 `safeParse` 容错。

## 验收标准

- 列表页点击用例名进入详情页，各页签均可编辑并保存，保存后刷新数据不丢失
- 刷新详情页、新标签页打开 URL 均正常加载
- 前置条件从脚本列表「引入」后修改代码，原脚本模板不受影响
- 七种断言类型在界面可选，且四种新类型在后端真实执行
- `case_type=api` 时 UI 步骤页签隐藏；`ui` 时显示且带未接入提示
- `npm run type-check` 与 `npm run build` 通过
- 新增 pytest 全部通过
