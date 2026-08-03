# Task 7 报告：前置条件与 UI 步骤页签

## 产物

- `F:\new_ai\frontend\src\components\case-editor\PreconditionTab.tsx`（新建）
- `F:\new_ai\frontend\src\components\case-editor\UiStepsTab.tsx`（新建）

未触碰 `types.ts` / `CodeEditor.tsx` / `hooks.ts` / Task 6 的三个文件。

## Step 3：类型检查

命令：`cd "F:/new_ai/frontend" && npm run type-check`

退出码：`EXIT=0`

输出尾部：

```
> api-automation-platform-frontend@1.0.0 type-check
> tsc --noEmit

EXIT=0
```

无 `.next/types` 噪音，无任何报错。

## Step 4：提交

非 git 仓库，按 brief 跳过。

## 逐字抄写核对（自评）

### PreconditionTab.tsx
- [x] `import` 完整：`Trash2/Plus/FileCode` from lucide-react；`Button/Input/Select/Card` from `@/components/ui`；`useTestScripts/useCases` from `@/lib/hooks`；`CodeEditor` from `./CodeEditor`；`CaseDraft/Dependency` 类型 from `./types`。
- [x] props 三件：`draft: CaseDraft` / `onChange: (patch: Partial<CaseDraft>) => void` / `projectId: number`——**Partial 补丁风格**与 brief 一致。
- [x] `refCandidates` 用 `c.id !== draft.id` 排除自身。
- [x] `importScript` 用 `draft.pre_script.trim()` 判断已有内容决定是否 `confirm`，确认后才覆盖。
- [x] 引用用例下拉 + 语言单选（python/javascript）+ Monaco（`height="360px"`）。
- [x] JS 语言时显示 `border-warning/30 bg-warning/10 text-warning` 警告条「JS 前置脚本可保存...」。
- [x] 右侧栏脚本列表每项有「引入」按钮 + 脱钩说明「引入即复制...」。
- [x] 依赖管理行编辑（包名/版本 Input + 删除图标按钮），附说明「依赖当前仅作记录，执行时不会自动安装」。
- [x] 删除按钮用 `text-faint-foreground transition-colors hover:text-destructive`。

### UiStepsTab.tsx
- [x] `import`：`useEffect/useState` from react；`Trash2/Plus/AlertTriangle` from lucide-react；`Button/Input/Select/EmptyState` from `@/components/ui`；`useElementPages` from `@/lib/hooks`；`api` default from `@/lib/api`；`UI_ACTIONS` + `type UiStep` from `./types`。
- [x] props 三件：`value: UiStep[]` / `onChange: (v: UiStep[]) => void` / `projectId: number`。
- [x] 元素聚合：`useEffect` 依赖数组 `[pages]`，`pages` 为空时 `setElements([])` 直接 return。
- [x] `Promise.all` 对每个 page 拉取 `/elements?page_id=${p.id}`，`res.data ?? []`（再取一层 `.data`，因 `lib/api.ts` 拦截器只剥了 axios 的 `response.data`，而该端点手写返回 `{code,message,data}`）。
- [x] `cancelled` 标志在 cleanup 中置 `true`，防竞态。
- [x] `catch(() => [] as FlatElement[])` 单页失败降级为空数组，不拖累其它页。
- [x] 顶部黄色提示条 `border-warning/30 bg-warning/10 text-warning`「UI 步骤可以保存，但执行引擎（Playwright）尚未接入...」。
- [x] 元素下拉用 `<optgroup label={pageName}>` 按页面分两级分组。
- [x] `meta?.needsValue` 控制值输入框显示。
- [x] 删除按钮同样 `text-faint-foreground ... hover:text-destructive`。

## 偏差

无。两文件均按 brief 逐字抄写，未做任何功能性或样式性改动。

## 前置依赖验证（创建前已核对，确保照抄不致类型错误）

- `types.ts`：`CaseDraft` 含 `pre_script: string` / `pre_language: string` / `pre_ref_case_id: number | null` / `pre_dependencies: Dependency[]`；`Dependency` = `{name, version}`；`UiStep` = `{action, element_id, value}`；`UI_ACTIONS` 4 项含 `needsValue`。
- `hooks.ts`：`useTestScripts` 返回 `TestScriptItem[]`（含 `content: string`，`importScript` 依赖项可用）；`useCases` 返回 `TestCaseItem[]`（含 `id: number`、`name: string`，`refCandidates` 可用）；`useElementPages` 返回 `ElementPageItem[]`（含 `id`、`name`，`p.id`/`p.name` 可用）；`ElementItem` 含 `id`、`name`。
- `api.ts`：`export default api`（axios 实例），拦截器剥一层 `response.data`，故组件中需再 `.data`。
- `CodeEditor.tsx`：`{ value, onChange, language?, height? }` 签名与 brief 调用一致。
- `@/components/ui`：`Button/Input/Select/Card/EmptyState` 全部具名导出存在。
