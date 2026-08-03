# Task 5 Report — hooks 层扩展

## 改动文件

仅 `frontend/src/lib/hooks.ts`（page.tsx 未改动）。

## Step 1: 替换 TestCaseItem 定义

`hooks.ts` 第 35-42 行的原 6 字段接口：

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

已替换为后端 `CaseOut` 全字段版本（18 字段）：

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

## Step 2: 追加 useCase 与 updateCase

在现有 `createCase` 之后插入：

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

- `useCase(id)`：`id` 为 null 时传 null 给 `useApi`（SWR 不请求），与文件中 `useApi(key)` 现有用法一致。
- `updateCase(id, data)`：内部 mutate 两个 key —— 详情 `/design/cases/${id}`（字符串 key）+ 列表（函数式匹配 `k.startsWith("/design/cases?")`），与文件中 `updateTestScript` 的 `startsWith` 风格一致。
- 无新增 import：`useApi`/`api`/`mutate` 已在第 3-5 行顶部导入。

## Step 3: 类型检查

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

完整输出：

```
> api-automation-platform-frontend@1.0 type-check
> tsc --noEmit
```

无错误，无警告，退出码 0。

## page.tsx 影响核查

`frontend/src/app/(main)/design/cases/page.tsx` 引用 `TestCaseItem` 仅两处：

1. 第 7 行 `import { ..., type TestCaseItem } from "@/lib/hooks";`
2. 第 45 行 `async function handleDelete(item: TestCaseItem)` —— 仅作参数类型标注，消费 `item.name`/`item.id`。

页面通过 `useCases()` 拿到 `cases` 数组后只用 `c.id`/`c.name`/`c.case_type`/`c.method`/`c.url` 渲染表格，未在任何位置构造 `TestCaseItem` 类型的字面量。新增字段全部可选或后端返回，前端不读不报错，因此无需修改 page.tsx。

## Step 4: 提交

非 git 仓库（`F:\new_ai` 无 `.git`），跳过。

## 自评

- 完成度：Step 1 / 2 / 3 全部完成，type-check 通过。
- 风格一致性：`updateCase` 的双 key mutate（字符串 + 函数式 startsWith）与同文件 `updateTestScript` 完全对齐；`useCase` 的 null 短路与 `useEnvironments`/`useCases` 等一致。
- API 解包：`/design/cases/${id}` 走 `useApi`（底层 `lib/swr.ts` 的 fetcher 已用 `response_model` 解包裸数据），未重复解包。
- page.tsx：未触碰，符合「正常它只消费不构造」的预期。

## 偏差

无。brief 的两段代码逐字落地，未做任何偏离。
