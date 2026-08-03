# Task 4 Review — Monaco 代码编辑器包装

**审查对象：** `F:\new_ai\frontend\src\components\case-editor\CodeEditor.tsx`（新建，无 diff，按全文审查）
**对照：** `task-4-brief.md` / `task-4-report.md`

## 8 点全局约束逐条核对

| # | 约束 | 实现 | 结论 |
|---|---|---|---|
| 1 | `"use client"` 在顶部 | L1 `"use client";` | ✅ |
| 2 | `dynamic(() => import("@monaco-editor/react"), { ssr: false })`，`ssr:false` 在对象内 | L11–12 `dynamic(() => import("@monaco-editor/react"), { ssr: false, ... })` —— `ssr:false` 作为 options 对象的属性，**写法正确**；无顶层 `import Editor from "@monaco-editor/react"` | ✅ |
| 3 | `loading` 用 token 样式，禁止 `slate-*` | L13–17 `border border-input bg-muted text-small text-muted-foreground`，全 token，无 `slate-*` | ✅ |
| 4 | props `value`/`onChange`/`language?`(默认 "python")/`height?`(默认 "320px") | L20–30 完全一致：`language = "python"`、`height = "320px"`、签名/类型齐 | ✅ |
| 5 | Monaco options 7 项 | L38–46：`minimap:{enabled:false}` / `fontSize:13` / `lineNumbers:"on"` / `scrollBeyondLastLine:false` / `automaticLayout:true` / `tabSize:2` / `wordWrap:"on"`（**字符串字面量，非布尔**，符合 Monaco `editor.IEditorOptions.wordWrap` 类型） | ✅ |
| 6 | 外层 div `border border-input` + `overflow-hidden` + `style={{height}}` | L32 `className="overflow-hidden rounded-md border border-input"` + `style={{ height }}`，内部 Monaco `height="100%"` 填满 | ✅ |
| 7 | `type-check` 通过 且 build 无 `window is not defined` | 报告称 `✓ Compiled successfully`、`BUILD_EXIT=0`、grep 无 error/window 行；文件本身 SSR 隔离写法正确 | ✅（⚠️ 见 Cannot verify） |
| 8 | 不碰别的文件、不加新依赖 | 仅新建 `CodeEditor.tsx` 一个文件；`@monaco-editor/react@^4.6.0`、`monaco-editor@^0.47.0` 均已在 package.json（已核实） | ✅ |

## 细项核对

- **`onChange` null 兜底**：L37 `onChange={(v) => onChange(v ?? "")}` —— Monaco `OnChange` 签名 `(value: string | undefined, ev) => void`，`v ?? ""` 正确处理 `undefined`。✅
- **多余改动**：无。文件完全等价于 brief Step 1 的样板，无任何额外逻辑/导入/样式。
- **`wordWrap` 类型**：`"on"` 而非 `true`，brief 唯一 ⚠️ 点满足。
- **`ssr:false` 易错写法排查**：未误写 `dynamic(loader, ssr:false)`（裸布尔第二参数）；未顶层 `import`。正确地以对象属性形式传入。

## 发现

- **Critical**：无
- **Important**：无
- **Minor**：无（`rounded-md` 是 loading 占位与外层 div 都有的圆角，与 brief 样板逐字一致，非偏离）

## ⚠️ Cannot verify from diff

- `npm run type-check` / `npm run build` 的真实通过需我（审查者）本机复核。执行者报告声称 EXIT=0 且 25/25 静态页生成、grep 无 `window is not defined`，目前可信任；但 build 是行为验证，diff 静态审查无法确认。建议在合并前由我实跑一次 `cd frontend && npm run type-check && npm run build`。
- 报告提到的二次 build 出现 `PageNotFoundError: Cannot find module for page: /_document` —— 执行者已澄清为残留增量缓存噪声（`/_document` 是 Pages Router 遗物，与本组件无关），`rm -rf .next` 后干净构建通过。此点同样需我复跑确认非系统性问题。

## 结论

文件与 brief 样板逐字一致，8 点约束全部在文件层面满足，无多余改动、无新依赖。可进入下一任务（先决条件：build 实跑复核通过）。

```
SPEC: ✅
质量: Approved
```
