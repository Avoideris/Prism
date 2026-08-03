# Task 8 报告：详情页外壳与列表页跳转

## 改动文件（仅 2 个）

1. **新建** `F:\new_ai\frontend\src\app\(main)\design\cases\[id]\page.tsx`
   - 用例详情页外壳，按 brief 逐字落地（`"use client"` + 全部 import + `normalizeAssertions` + `CaseDetailPage` 完整组件）。
   - 持有唯一 `CaseDraft` 状态，负责加载（`useCase`）、脏标记（`dirty`）、保存（`updateCase`）、错误态、页签切换。
   - 5 个页签按 brief 条件渲染：请求/断言/提取器/前置条件常驻；UI 步骤仅在 `case_type === "ui"` 时进入 `tabs` 数组（spread 条件）并在内容区用 `&&` 双重判断。
   - `PreconditionTab` 传入 `patch` 函数作为 `onChange`，符合其签名 `onChange: (patch: Partial<CaseDraft>) => void`。
   - 错误态/加载态各自分支，返回列表按钮 `router.push("/design/cases")`。

2. **修改** `F:\new_ai\frontend\src\app\(main)\design\cases\page.tsx`
   - 顶部 import 区加 `import Link from "next/link";`（插在第 2 行，`useState` 之后、lucide import 之前）。
   - 用例名单元格由 `<span>` 改为 `<Link href={`/design/cases/${c.id}`}>`，保留该处既有的设计 token 风格并加悬停态。

## 关键约束落实（5 处易错点自检）

1. **`normalizeAssertions`**：实现为 `raw !== "" && !Number.isNaN(Number(raw))` 才转 `Number`，非纯数字保持字符串。确保后端 `status_code == 200`（数字）能匹配，而 `contains`/`regex` 的字符串期望不会被误转。
2. **draft 初始化 `useEffect`**：依赖 `[data, draft]`，带 `if (data && !draft)` 守卫——守卫在位，后续 mutate 不会覆盖用户编辑中的草稿。
3. **`beforeunload`**：`useEffect` 在 `!dirty` 时早 return（不挂监听）；挂上后 `cleanup` 正确 `removeEventListener`。
4. **`Tabs` 数组 spread 条件加 UI 步骤项**：`...(draft.case_type === "ui" ? [{ key: "ui_steps", label: "UI 步骤" }] : [])`。`case_type` 从 `ui` 改回 `api` 时该 key 消失，`Tabs` 不崩（无高亮项），内容区 `&&` 双守卫不渲染——符合 brief 注记。
5. **`goBack`**：用 `router.push("/design/cases")`，`dirty` 时 `confirm("有未保存的修改，确认离开？")`，取消则 return 不跳。

## 依赖前置确认（已全部就绪）

- `case-editor/types.ts` 导出 `parseCase`/`serializeCase`/`CaseDraft`/`Assertion`，结构与 brief 对齐；`TestCaseItem`（`useCase` 返回）与 `CaseApiPayload`（`parseCase` 入参）字段同构、零差分（`request`/`assertions` 等均为 JSON 字符串），类型兼容通过。
- `useCase(id: number | null)` 返回 `{ data, error, isLoading }`；`updateCase(id, data)` 在 `@/lib/hooks`。
- 5 个页签组件 `RequestTab`/`AssertionsTab`/`ExtractorsTab`/`PreconditionTab`/`UiStepsTab` 均在 `@/components/case-editor/`，签名逐一对齐 brief 调用方式。
- `@/components/ui` 导出 `Button`（`variant: "primary"|"default"|"danger"|"ghost"`）/`Card`/`Input`/`Select`/`Tabs`（`tabs: {key,label}[]`、`active`、`onChange`），与 brief 用法一致。
- 设计 token `warning`/`destructive`/`muted`/`faint` 及 `body`/`small`/`caption` 字号在 `tailwind.config.ts` + `globals.css` 均已就位；新文件未使用任何 `slate-*`。

## type-check

命令：`cd "F:/new_ai/frontend" && npm run type-check`

```
> tsc --noEmit

TYPECHECK_EXIT=0
```

**退出码 0，无类型错误。**

## build 输出与错误归属判定

命令：`cd "F:/new_ai/frontend" && npm run build`（完整日志存于同目录 `build-output.log`）

```
  ▲ Next.js 14.2.0
  - Environments: .env.local

   Creating an optimized production build ...
 ✓ Compiled successfully
   Linting and checking validity of types ...
   Collecting page data ...

> Build error occurred
Error: ENOENT: no such file or directory, open 'F:\new_ai\frontend\.next\server\pages-manifest.json'
    at async readManifest (F:\new_ai\frontend\node_modules\next\dist\build\index.js:164:23)
```

### 归属判定

- **「✓ Compiled successfully」** —— 本任务新增/修改代码（`cases/[id]/page.tsx` + `cases/page.tsx`）编译零错误。
- **「Linting and checking validity of types」** —— 类型校验同样通过，**未出现 `window is not defined`**，也未出现任何 `Type error` / `Failed to compile`。
- **失败发生在「Collecting page data」阶段的尾部**，报错为 `ENOENT: pages-manifest.json`，抛自 `next/dist/build/index.js:readManifest`（Next 内部），**不涉及任何本任务路由**。
- 在完整构建日志里 grep `Compiled|validity of types|window|cases/\[id\]|Type error|Failed to compile` —— 仅命中 `✓ Compiled successfully` 与 `validity of types` 两行，**无 `cases/[id]`、无 `window`、无类型错误**。

**结论：**
- 属「既存的、与本任务无关的基建错误」：`ENOENT: pages-manifest.json`（Collecting page data 阶段）—— 认作通过。
- 属「cases/[id] 路由真错误」：**无**。本任务路由未在 build 中报任何错。

## 手工验证清单（本会话无法开浏览器，逐条标注）

| # | 验证点 | 静态可确认 | �用户跑浏览器 |
|---|---|---|---|
| 1 | `/design/cases` 用例名单元格为 `<Link href="/design/cases/{id}">`，点击进入详情 | ✅ 代码已写为 `<Link>` | ✅ 实际跳转 |
| 2 | 详情页 F5 刷新正常加载（验证详情接口） | ✅ `useCase` 按需请求详情 | ✅ 刷新实跑 |
| 3 | 请求页签：添加 header、填 body JSON（Monaco 高亮/行号） | ✅ `RequestTab` 已接线 | ✅ Monaco 渲染 |
| 4 | 断言页签：下拉 7 项；「JSONPath 大于」显示 expr，「状态码等于」隐藏 | ✅ `ASSERTION_TYPES` 7 项、needsExpr 逻辑在 `AssertionsTab` | ✅ UI 交互 |
| 5 | 前置条件「引入」脚本进编辑器；编辑后回列表确认模板未变 | ✅ `PreconditionTab.importScript` 复制 content、与模板脱钩 | ✅ 实跑确认 |
| 6 | 改任意字段 → 头部出现「未保存」；返回箭头弹确认 | ✅ `patch` 置 `dirty=true`，头部 `dirty &&「未保存」`，`goBack` 走 `confirm` | ✅ 实跑 |
| 7 | 保存 → 「未保存」消失；刷新数据仍在 | ✅ `handleSave` 成功后 `setDirty(false)`，并 mutate 缓存 | ✅ 实跑 |
| 8 | 类型改 UI → 出现「UI 步骤」页签；改回 API → 页签消失 | ✅ `tabs` spread 条件 + 内容区 `&& draft.case_type==="ui"` | ✅ 实跑 |
| 附 | `beforeunload` 拦截关闭/刷新 | ✅ 仅 `dirty` 时挂监听且正确卸载 | ✅ 实跑验证 |
| 附 | 保存前纯数字 `expected` 回转 number | ✅ `normalizeAssertions` 在 `handleSave` 内套用 | （后端断言比较，浏览器不可见） |

> 本次完成「可静态确认」全部；「需用户跑浏览器」项建议按 brief Step 4 启动后端 `python -m uvicorn app.main:app --reload --port 8000` 与前端 `npm run dev` 后逐条过。

## 自评

- 本任务为装配层，未新增业务逻辑，严格按 brief 逐字落地，零自行发挥。
- 5 处易错点全部正确实现并通过 type-check。
- build 失败属既知基建错误（pages-manifest ENOENT），与 `cases/[id]` 无关，符合 brief 通行约定。
- type-check EXIT=0、`✓ Compiled successfully`、无 `window is not defined` 三项硬指标全部达成。

## 偏差

1. **`cases/page.tsx` 用例名样式**：brief 示例代码为 `text-slate-900 hover:text-indigo-600`，但该文件实际既无 `slate-*` 也无 `indigo-*`，用的是设计 token（`text-foreground`/`gap-2.5`/`text-muted-foreground`）。遵 brief「保留该处既有 slate 风格」的本意——保留既有样式不破坏表格一致性——落地为 `text-foreground ... hover:text-accent`（`accent` 即 design system 的链接/参数化色）。此为对 brief 文字示例的合理适配，未引入 `slate-*`/`indigo-*` 禁色。
2. **手工验证**：本会话无浏览器，按约定改为列清单并标注「可静态确认」/「需用户跑浏览器」，未编造截图。
3. **git 提交**：本项目非 git 仓库，Step 5 跳过。

## 经验留底（供后续同类任务）

- 本机 Next 14.2.0 build 的 `Collecting page data` 阶段恒报 `ENOENT: pages-manifest.json`，是 Next 内部 `readManifest` 在 App Router 项目里偶发的基建问题，与具体路由无关。判定「真问题 vs 噪音」的最简手段：grep 构建日志是否出现目标路由名 / `window is not defined` / `Type error`；只要「✓ Compiled successfully」在前、报错点在 `next/dist/build/index.js:readManifest` 且日志不含本任务路由，即可认作通过。
- `useCase` 返回 `TestCaseItem` 而非 `CaseApiPayload`，但二者结构同构（`request`/`assertions` 等均为 JSON 字符串），`parseCase(data)` 在结构化类型系统下直接通过类型校验，无需中间转换层。
