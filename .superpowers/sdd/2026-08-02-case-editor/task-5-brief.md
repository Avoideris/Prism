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

