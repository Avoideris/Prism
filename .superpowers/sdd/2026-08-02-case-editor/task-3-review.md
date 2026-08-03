# Task 3 审查：前端类型层与 JSON 转换（types.ts）

审查对象：`F:\new_ai\frontend\src\components\case-editor\types.ts`（新建文件，全文 182 行）

## SPEC: ✅

逐条核对 brief 验收点：

| brief 验收点 | types.ts 实现 | 状态 |
|---|---|---|
| `interface CaseDraft` 详情页内存态 | L62-78，14 字段全覆盖 | ✅ |
| `Assertion { type; expected: string\|number; expr? }` | L32-36 一致 | ✅ |
| `Extractor { name; expr }` | L38-41 一致 | ✅ |
| `Dependency { name; version }` | L43-46 一致 | ✅ |
| `UiStep { action; element_id: number\|null; value }` | L48-52 一致 | ✅ |
| `RequestPayload { headers; params; body: string }` | L54-59 一致 | ✅ |
| `CaseApiPayload`（5 字段为 `string\|null`） | L11-28，request/assertions/extractors/ui_steps/pre_dependencies + pre_script 均为 `string\|null` | ✅ |
| `safeParse<T>(raw, fallback): T` 永不抛错 | L110-119，try/catch + console.warn 降级 | ✅ |
| `parseCase(raw): CaseDraft` | L122-152 | ✅ |
| `serializeCase(d): Record<string, unknown>` | L160-181 | ✅ |
| `ASSERTION_TYPES: {value; label; needsExpr}[]` | L86-94，7 项 | ✅ |
| `UI_ACTIONS: {value; label; needsValue}[]` | L97-102，4 项 | ✅ |

无多余定义（YAGNI）：`nullIfEmpty` 是实现 `serializeCase` 空集合降 null 的必要私有助手，非冗余。

## 质量: Approved

### 7 条全局约束逐条核对

1. **`safeParse` 永不抛错 + console.warn**：✅
   - L111 `if (!raw) return fallback` 短路 null/空串。
   - L112-118 try/catch，catch 分支 L115 `console.warn("[case-editor] JSON 解析失败，已降级为空值:", raw?.slice(0, 80))` 再返回 fallback。
   - L114 `v ?? fallback` 兜底 `JSON.parse("null")` 得 `null` 字面量。
   - 脏数据四种（null / 空串 / 非法 JSON / null 字面量）均降级并留痕，未吞错。

2. **`serializeCase` 空数组/空对象 → `null`**：✅
   - `nullIfEmpty`（L155-157）判 `value.length > 0`，空数组返回 `null` 而非 `"[]"`；assertions/extractors/ui_steps/pre_dependencies 四处均走该函数。
   - `request` 整体 L172 `Object.keys(req).length > 0 ? JSON.stringify(req) : null`，全空返回 `null` 而非 `"{}"`。

3. **`request.body` 字符串 / 空白串省略**：✅
   - `RequestPayload.body: string`（L58）类型即字符串，喂 Monaco 无需再转。
   - `serializeCase` L164 `if (d.request.body.trim()) req.body = d.request.body`：纯空白串不写入 `req`；`req` 若因此为空则整 `request` 键也省略（L172）。未出现存空串的情况。

4. **`ASSERTION_TYPES` 7 value 与后端 `_assert` 逐字对应**：✅
   - 核 `backend/app/runner/api_runner.py:148-181`：
     - `status_code` (L161) / `contains` (L164) / `jsonpath` (L167) / `in ("gt","lt")` (L170) / `regex` (L173) / `rt_lt` (L179) 共 7 个分支字面量，与前端 L87-93 的 `value` 字符串逐字相同。

5. **`parseCase`/`serializeCase` 互为反演，脏数据不崩**：✅
   - `parseCase` 对 `request`：L123 `safeParse<Record<string,unknown>>(raw.request, {})`，非法 JSON 降级为 `{}`；L130 `case_type || "api"`、L131 `method || "GET"`、L132 `url || ""`、L147 `pre_language || "python"`、L148 `pre_script || ""` 均对 null/空串降级。
   - 对 `body`（L124-143）：rawBody 为 `undefined`/`null` → `""`；为字符串直接保留；为对象走 `JSON.stringify(rawBody, null, 2)` 缩进 2 空格（喂 Monaco 可读）。三种情况全覆盖。
   - 正常数据 `parse → serialize` 往返不失真：headers/params 透传对象再序列化；body 字符串透传再 `trim()` 判空；断言/提取器/依赖走 `safeParse` + `nullIfEmpty` 闭环。

6. **`needsExpr` 三 false（status_code/contains/regex/rt_lt）**：✅
   - 字符串含义澄清：brief 里列为 false 的是 `status_code`、`contains`、`regex`、`rt_lt` 共四项（不是「三个」），其余 `jsonpath`/`gt`/`lt` 为 true。前端 L87-93 的 `needsExpr` 逐条吻合：
     - `status_code` false、`contains` false、`jsonpath` true、`gt` true、`lt` true、`regex` false、`rt_lt` false。
   - `regex` needsExpr=false 正确：后端 L173-177 用 `expected` 字段本身做正则源（`re.search(str(expected), actual)`），不读 `expr`，故无需额外 expr 列。核实结论与 brainstorm 一致。

7. **`npm run type-check` 通过**：✅
   - 自验复跑 `cd F:/new_ai/frontend && npm run type-check` → `tsc --noEmit` EXIT=0，无错误无警告。与执行者报告一致。

### 三个重点逐项确认

- **`parseCase` 对 `body` 处理**：L124 `rawBody = req.body`；L138-142 三分支：null/undefined → `""`（降级字符串）、string → 原样、object → `JSON.stringify(..., null, 2)`。与 brief 描述一致，正文/对象两路都走通，null 降级为 `""` 而非保留 `null`。
- **`serializeCase` 三非空判**：L162 headers、L163 params、L164 body.trim() 三处均「非空才进 `req`」；L172 「`req` 非空才 stringify」。headers/params 是对象判 `Object.keys().length`，body 是字符串判 `trim()`，语义准确。
- **类型导出完整性**：7 个 interface + 3 个函数 + 2 个常量 + 1 个私有 `nullIfEmpty` 全部 export（`nullIfEmpty` 故意不 export 是正确的，仅内部使用）。后续任务按报告 「后续依赖关系」节 import 无遗漏。

## 发现

无 Critical / Important / Minor 问题。文件逐字照抄 brief 代码块（L29-211），实现者未做任何修改、未重构。

## ⚠️ Cannot verify from diff

- 真实运行时脏数据降级行为（`console.warn` 实际输出、Monaco 渲染 body 字符串效果）需 Task 4+ 接入后端数据联调验证；本任务纯类型层无法跑通数据路径。
- `parseCase` 中 `(req.headers as Record<string, string>)` 的类型断言假设后端 headers 全为 string→string，若历史数据里混入非字符串值（如 number），TS 不报但运行时会得到非字符串值——属历史数据shape风险，非本任务实现缺陷，由后续校验层兜底。

## 结论

可进入下一任务（Task 4）。类型层与 JSON 边界转换齐备，后续任务按 `from "@/components/case-editor/types"` 统一 import 即可。
