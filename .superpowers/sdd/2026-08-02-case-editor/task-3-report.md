# Task 3 报告：前端类型层与 JSON 转换（types.ts）

## 执行结果

| Step | 内容 | 状态 |
|---|---|---|
| Step 1 | 创建 `frontend/src/components/case-editor/types.ts`，逐字抄 brief 代码 | 完成 |
| Step 2 | `cd frontend && npm run type-check` | 通过（EXIT 0） |
| Step 3 | git add/commit | 跳过（非 git 仓库，已确认 `git rev-parse` 报 fatal） |

## Step 1 — 创建文件

- 路径：`F:\new_ai\frontend\src\components\case-editor\types.ts`（新建 `case-editor/` 目录）
- 内容：逐字照抄 brief 第 29-211 行的 TS 代码块，无任何修改（无行号、无 Markdown 标记）。
- 导出：`CaseApiPayload`、`Assertion`、`Extractor`、`Dependency`、`UiStep`、`RequestPayload`、`CaseDraft` 七个接口；`safeParse`、`parseCase`、`serializeCase` 三个函数（含私有 `nullIfEmpty`）；`ASSERTION_TYPES`、`UI_ACTIONS` 两个常量数组。

## Step 2 — type-check 完整输出

```
$ cd "F:/new_ai/frontend" && npm run type-check
> api-automation-platform-frontend@0.1.0 type-check
> tsc --noEmit

EXIT_CODE=0
```

无错误、无警告、无 `Cannot find module`。`tsconfig.json` 的 `@/* → ./src/*` 路径别名覆盖 `src/components`（现有 `@/components/ui` 已在用）；且本文件不 import 任何 `@/` 别名，纯自包含类型/函数，无外部耦合。

## 三个设计点自检（逐条勾选）

- [x] **`safeParse` 永不抛错**：`try/catch` 包住 `JSON.parse`，catch 分支 `console.warn("[case-editor] JSON 解析失败...")` 并降级返回 `fallback`；`raw` 为 null/空串时短路返回 `fallback`；`JSON.parse` 得 `null` 字面量时 `v ?? fallback` 兜底。脏数据（null / 空串 / 非法 JSON / null 字面量）四种情况均已覆盖。
- [x] **`serializeCase` 空数组/空对象 → `null`**：`nullIfEmpty` 判 `value.length > 0`，空数组返回 `null` 而非 `"[]"`；`request` 对象用 `Object.keys(req).length > 0` 判空，全空返回 `null` 而非 `"{}"`；`headers`/`params` 子对象空则该键省略。
- [x] **`request.body` 前端存字符串、空白串则省略**：`RequestPayload.body: string` 字段类型即字符串（喂 Monaco）；`serializeCase` 中 `if (d.request.body.trim()) req.body = d.request.body`，空白/纯空格串不写入 `req`，进而 `request` 若因此变空则整体 `request` 键也省略。

## ASSERTION_TYPES 与后端 `_assert` 逐字核对

后端 `backend/app/runner/api_runner.py:148` 的 `_assert` 分支字面量：

| 后端分支 | 前端 `ASSERTION_TYPES.value` | 一致 | 后端读 `expr` | 前端 `needsExpr` |
|---|---|---|---|---|
| `== "status_code"` | `"status_code"` | 是 | 否 | false |
| `== "contains"` | `"contains"` | 是 | 否 | false |
| `== "jsonpath"` | `"jsonpath"` | 是 | 是 (`a.get("expr")`) | true |
| `in ("gt","lt")` | `"gt"` / `"lt"` | 是 | 是 | true / true |
| `== "regex"` | `"regex"` | 是 | 否（用 `expected` 做正则源） | false |
| `== "rt_lt"` | `"rt_lt"` | 是 | 否（用 `duration_ms`） | false |

七个 value 与后端分支逐字对应，`needsExpr` 与后端是否读 `expr` 一致。无偏差。

## 偏差说明

无偏差。文件逐字照抄 brief，未做任何修正、未重构，直接通过 `tsc --noEmit`。

## 后续依赖关系

Task 4-8 应从 `@/components/case-editor/types` 导入：
- 类型：`CaseApiPayload`、`CaseDraft`、`Assertion`、`Extractor`、`Dependency`、`UiStep`、`RequestPayload`
- 函数：`parseCase`、`serializeCase`、`safeParse`
- 常量：`ASSERTION_TYPES`、`UI_ACTIONS`
