# Task 7 审查：前置条件与 UI 步骤页签

SPEC: ✅
质量: Approved

## 审查方法

逐条核对 brief 的 10 点全局约束，并对支撑文件做交叉验证：
- `frontend/src/lib/hooks.ts`（hooks 签名与返回类型）
- `frontend/src/lib/api.ts`（响应拦截器解包层级）
- `frontend/src/components/case-editor/types.ts`（`CaseDraft`/`Dependency`/`UiStep`/`UI_ACTIONS`）
- `frontend/src/components/case-editor/CodeEditor.tsx`（props 签名）
- `frontend/src/components/ui/index.tsx`（`Button`/`Input`/`Select`/`Card`/`EmptyState` 具名导出与签名）
- grep 两文件确认无 `slate-*`

两份审查对象与 brief 中的代码块逐字一致（仅 JSX trim/缩进差异，无语义偏差）。

## 逐条核对（10 点）

1. **PreconditionTab Partial 补丁风格** ✅
   `onChange: (patch: Partial<CaseDraft>) => void`，所有调用均传单字段补丁（`{ pre_script }` / `{ pre_language }` / `{ pre_ref_case_id }` / `{ pre_dependencies }`），与 Task 6 整值替换有意区隔。`PreconditionTab.tsx:9-17, 29, 51-53, 70, 86, 103, 141, 158, 169-171`。

2. **引用用例排除自身** ✅
   `refCandidates = (allCases ?? []).filter((c) => c.id !== draft.id)`，`PreconditionTab.tsx:22`。`useCases(projectId)` 返回 `TestCaseItem[]`（`hooks.ts:36-53`，含 `id: number`、`name: string`），字段使用一致。

3. **importScript 覆盖确认 + 脱钩** ✅
   `PreconditionTab.tsx:25-30`。短路逻辑正确：`draft.pre_script.trim() && !confirm(...)` —— 当且仅当「已有内容」且「用户取消」时 `return`，否则继续 `onChange({ pre_script: content })` 复制模板内容。复制后内容与原 `s` 引用无关联（字符串拷贝），脱钩成立。`useTestScripts` 返回 `TestScriptItem[]`（`hooks.ts:186-194`），含 `content: string`，`s.content`/`s.name` 可用。

4. **JS 选项 + 「暂不执行」警告** ✅
   `PreconditionTab.tsx:71-74` 语言 `<Select>` 保留 `python`/`javascript` 两个 option；`:78-82` 当 `draft.pre_language !== "python"` 时渲染 `border-warning/30 bg-warning/10 text-warning` 警告条「JS 前置脚本可保存，但执行引擎暂不支持，运行时会跳过」。

5. **依赖管理附「仅记录不自动安装」说明** ✅
   `PreconditionTab.tsx:182-184`：「依赖当前仅作记录，执行时不会自动安装。」`types.ts:43-46` 的 `Dependency = {name, version}` 与 `updateDep(i, { name | version })` 字段一致；空态、增删行均完整。

6. **UiStepsTab 元素下拉按页聚合** ✅
   `UiStepsTab.tsx:29-51` 用 `useElementPages(projectId)` 拿页面（`hooks.ts:511-516` 的 `ElementPageItem` 含 `id`/`name`），再 `Promise.all` 对每页 `api.get('/elements?page_id=${p.id}')`，`then` 里 `list.map((e) => ({ id, name, pageName: p.name }))`；`:114-122` 用 `Object.entries(grouped)` 渲染 `<optgroup label={pageName}>`。`types.ts:48-52` 的 `UiStep` 字段（`action`/`element_id`/`value`）使用一致，`UI_ACTIONS`（`types.ts:97-102`）4 项支持 `find` 与 `meta?.needsValue`。

7. **`/elements` 解包层级** ✅（重点核对）
   `lib/api.ts:21-22` 拦截器 `(response) => response.data` —— 已剥掉 axios 自身一层 `response.data`，故 `api.get(...)` 的 Promise 解析值是后端响应体 `{code, message, data:[...]}`。`UiStepsTab.tsx:40` 的 `(res as unknown as { data?: { id: number; name: string }[] }).data ?? []` 再取一层 `.data` 才是元素数组 —— **解包层级正确**。该模式与 `hooks.ts` 中 `runTests`（:410-423 取 `res.data`）、`generateReport`（:642-648）、`searchKnowledgeBase`（:927-932）等「`as {code, data}` 后取 `.data`」的既有写法一致，无风格漂移。`.catch(() => [] as FlatElement[])` 单页失败降级不拖累其它页。

8. **`useEffect` cancelled 防竞态 + 依赖 `[pages]`** ✅
   `UiStepsTab.tsx:34-51`：`let cancelled = false`，`Promise.all(...).then((groups) => { if (!cancelled) setElements(groups.flat()) })`，cleanup `return () => { cancelled = true }`，依赖数组 `[pages]`。当 SWR 重新解析页面（新数组引用触发 effect）时旧请求被取消，无竞态写回。`pages` 为空时 `setElements([])` 后 `return`，跳过空 `Promise.all`。

9. **顶部黄色提示条** ✅
   `UiStepsTab.tsx:65-70`：`AlertTriangle` + `border-warning/30 bg-warning/10`，文案「UI 步骤可以保存，但执行引擎（Playwright）尚未接入，保存的步骤暂不会被执行」—— 与 brief 完全一致。

10. **设计 token，无 `slate-*`；不加依赖；type-check EXIT=0** ✅
    两文件 grep `slate-` 无匹配。所用 token：`text-muted-foreground` / `text-faint-foreground` / `text-foreground` / `text-warning` / `border-border` / `border-warning/30` / `bg-warning/10` / `bg-card` / `text-card-foreground` / `text-destructive` —— 全为既有墨色 token 体系，未引入禁用色。`import` 仅来自 `react`、`lucide-react`、`@/components/ui`、`@/lib/hooks`、`@/lib/api`、`./types`、`./CodeEditor` —— 均既有依赖，无新增包。未触碰其它文件（仅两个 Create）。

## ⚠️ Cannot verify from diff

- `npm run type-check` 真实退出码：执行者报告 EXIT=0（`task-7-report.md:14-23` 含输出尾部）。已据此裁定为可信任，但审查者未在本会话复跑该命令。
  - 静读推断无类型错误：所有字段访问均有支撑文件中明确类型（`TestScriptItem.content`、`TestCaseItem.id/name`、`ElementPageItem.id/name`、`UiStep`、`UI_ACTIONS[].needsValue`、`Card`/`Button`/`Input`/`Select`/`EmptyState` 具名导出齐备、`CodeEditor` props 签名匹配）。

## 其它观察（不计入裁定）

- Minor：`UiStep` 行的 `key={i}` 使用数组下标（`UiStepsTab.tsx:92, 154 PreconditionTab 依赖行 :154`）。步骤/依赖无稳定 id，当前增删是整行替换式写回 `value`/`pre_dependencies`，下标键在顺序变化时可能引发受控 Input 失焦/错位；这是 brief 给定设计的固有取舍，不属本任务偏差。
- Minor：`useEffect` 依赖 `[pages]` 依赖 SWR 返回数组引用稳定性。SWR 默认在数据未变时保持同引用，effect 不会无谓重跑；行为正常，仅作为注意事项记录。

## 结论

可进入下一任务。
