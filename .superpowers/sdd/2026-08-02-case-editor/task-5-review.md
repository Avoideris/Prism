# Task 5 Review — hooks 层扩展

## SPEC: ✅

逐条核对 brief 验收点：

### Step 1: 替换 TestCaseItem 定义 ✅
- 原 6 字段已扩展为 16 字段，逐字对照 brief 的新定义，全部 10 个新字段在位且类型正确：
  - `api_id: number | null` ✅
  - `request: string | null` ✅
  - `assertions: string | null` ✅
  - `extractors: string | null` ✅
  - `ui_steps: string | null` ✅
  - `pre_language: string` ✅
  - `pre_script: string | null` ✅
  - `pre_ref_case_id: number | null` ✅
  - `pre_dependencies: string | null` ✅
  - `created_at?: string` ✅
- 文档注释 `/** 用例（后端 CaseOut 全字段）。列表页只读前几个字段，详情页读全部。 */` 已加 ✅

### Step 2: 新增 useCase 与 updateCase ✅
- `useCase(id: number | null)` 用的是 `useApi`（非裸 `useSWR`），与文件内其他 hook 一致 ✅
  - `id` 为 null 时传 null（SWR 不请求）；非 null 时请求 `/design/cases/${id}` ✅
- `updateCase(id, data)` 签名 `Promise<void>` ✅
  - 先 `await api.put(`/design/cases/${id}`, data)` 再 mutate ✅
  - mutate 详情 key `/design/cases/${id}`（字符串）✅
  - mutate 列表 key 用函数式匹配 `(k) => typeof k === "string" && k.startsWith("/design/cases?")` ✅
  - 与文件内现有 `updateTestScript`（L213-216）的 `startsWith` 写法风格一致 ✅
  - SWR 的 `mutate(filter)` 接受 predicate，签名正确 ✅

### Step 3: 类型检查 ✅
- 实跑 `cd "F:/new_ai/frontend" && npm run type-check`，输出 `> tsc --noEmit` 无错误无警告，`EXIT=0`。
  （本次未触发既存的 `.next/types/app/page.ts not found` 噪音，但即便出现也按全局约束忽略。）

### Step 4: 提交 ✅
- `F:\new_ai` 非 git 仓库（环境信息标明 `Is directory a git repo: No`），跳过提交，与 brief 「非 git 仓库则跳过」一致 ✅

### 其它全局约束
- 未新增 import：`useApi`（L5）、`api`（L4）、`mutate`（L3）顶部已有，diff 仅追加注释与成员，无 import 行 ✅
- `createCase` 未被改动（diff 中 `createCase` 函数体 `await api.post("/design/cases", data);` 保持原样）✅
- `TestCaseItem` 扩展未破坏现有引用点：全仓 grep 仅 `hooks.ts`（定义/两处消费）与 `design/cases/page.tsx`（L7 import + L45 `handleDelete(item: TestCaseItem)` 参数标注，仅读 `item.id`/`item.name`），page.tsx 未构造该类型字面量 ✅
- 无多余改动（YAGNI）：diff 仅含 hooks.ts 的注释+成员+两函数，page.tsx 未触碰 ✅
- 执行者报告声称未改 page.tsx，与 diff 范围一致 ✅

## 质量: Approved

发现（Critical > Important > Minor）：
- 无 Critical。
- 无 Important。
- Minor：无。

补充观察（非缺陷）：
- diff 第一行 `--- .superpowers/sdd/2026-08-02-case-editor/snapshots/hooks.ts.before` 表明执行者用了 before 快照对齐，落点干净。
- `useCase` 的 null 短路写法 `id ? ... : null` 与 `useEnvironments`（L84）、`useTestScripts`（L197-200）完全同形，文件一致性良好。
- `updateCase` 双 mutate（字符串详情 key + 函数式列表 startsWith）与 `updateTestScript` 风格对齐，且比 `updateProject` 仅 mutate 字符串 key 的写法更完整——这是 brief 明确要求的（列表 key 含查询串，必须函数式匹配）。
- API 解包链路确认：`useApi` → `lib/swr.ts` 的 `fetcher` 已对 `{code,message,data}` 包装体或裸数据统一解包，`useCase` 未重复解包，符合预期。

⚠️ Cannot verify from diff：
- 后端 `CaseOut` 是否真的包含这 10 个新字段且字段名/可空性匹配——审查范围仅含前端 hooks.ts，未读后端 schema 文件。brief 已声明「后端 CaseOut 返回的是全字段」，按 brief 采信。
- `updateCase` 在真实运行时调用 `api.put` 后两端 mutate 是否真能失效列表缓存——需运行期验证，diff 静态审查无法覆盖。但写法与文件内 `updateTestScript` 同构，已有先例可用。

## 结论
可进入下一任务。hooks.ts 改动逐字落地 brief，type-check EXIT=0，无多余改动，无破坏现有引用。
