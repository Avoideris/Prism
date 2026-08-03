## Task 8: 详情页外壳与列表页跳转

**Files:**
- Create: `frontend/src/app/(main)/design/cases/[id]/page.tsx`
- Modify: `frontend/src/app/(main)/design/cases/page.tsx`（用例名单元格改为链接）

**Interfaces:**
- Consumes: Task 3 的 `parseCase`/`serializeCase`/`CaseDraft`；Task 5 的 `useCase`/`updateCase`；Task 6、7 的五个页签组件
- Produces: 路由 `/design/cases/[id]`

**背景：** 这是装配层。持有唯一的 `CaseDraft` 状态，负责加载、脏标记、保存、错误态、页签切换。

**`expected` 数字回转（重要）：** Task 6 的断言编辑器把 `expected` 统一以字符串上抛，但后端 `status_code` 用 `==` 严格比较，字符串 `"200"` ≠ 整数 `200`。保存前需把纯数字字符串转回 number。

- [ ] **Step 1: 创建详情页**

```tsx
"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Loader2, Save } from "lucide-react";
import { Button, Card, Input, Select, Tabs } from "@/components/ui";
import { useCase, updateCase } from "@/lib/hooks";
import {
  parseCase,
  serializeCase,
  type CaseDraft,
  type Assertion,
} from "@/components/case-editor/types";
import { RequestTab } from "@/components/case-editor/RequestTab";
import { AssertionsTab } from "@/components/case-editor/AssertionsTab";
import { ExtractorsTab } from "@/components/case-editor/ExtractorsTab";
import { PreconditionTab } from "@/components/case-editor/PreconditionTab";
import { UiStepsTab } from "@/components/case-editor/UiStepsTab";

/** 纯数字字符串转 number，供后端严格比较（如 status_code == 200）。 */
function normalizeAssertions(list: Assertion[]): Assertion[] {
  return list.map((a) => {
    const raw = String(a.expected ?? "").trim();
    const isNumeric = raw !== "" && !Number.isNaN(Number(raw));
    return { ...a, expected: isNumeric ? Number(raw) : a.expected };
  });
}

export default function CaseDetailPage() {
  const params = useParams();
  const router = useRouter();
  const caseId = Number(params.id);

  const { data, error, isLoading } = useCase(Number.isFinite(caseId) ? caseId : null);

  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("request");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");

  // 首次拿到数据时初始化草稿；后续 mutate 不覆盖用户正在编辑的内容
  useEffect(() => {
    if (data && !draft) setDraft(parseCase(data));
  }, [data, draft]);

  // 未保存时拦截关闭/刷新
  useEffect(() => {
    if (!dirty) return;
    function onBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  function patch(p: Partial<CaseDraft>) {
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
  }

  function goBack() {
    if (dirty && !confirm("有未保存的修改，确认离开？")) return;
    router.push("/design/cases");
  }

  async function handleSave() {
    if (!draft) return;
    setSaving(true);
    setSaveError("");
    try {
      const payload = serializeCase({
        ...draft,
        assertions: normalizeAssertions(draft.assertions),
      });
      await updateCase(draft.id, payload);
      setDirty(false);
    } catch (e) {
      setSaveError((e as { detail?: string })?.detail ?? "保存失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20 text-muted-foreground">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中...
      </div>
    );
  }

  if (error || !draft) {
    return (
      <Card className="p-10 text-center">
        <p className="text-body text-muted-foreground">用例不存在或加载失败</p>
        <div className="mt-4">
          <Button variant="default" onClick={() => router.push("/design/cases")}>
            返回列表
          </Button>
        </div>
      </Card>
    );
  }

  const tabs = [
    { key: "request", label: "请求" },
    { key: "assertions", label: "断言" },
    { key: "extractors", label: "提取器" },
    { key: "precondition", label: "前置条件" },
    ...(draft.case_type === "ui" ? [{ key: "ui_steps", label: "UI 步骤" }] : []),
  ];

  return (
    <div className="space-y-5">
      {/* 头部 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <button
            onClick={goBack}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="返回"
          >
            <ArrowLeft className="h-5 w-5" />
          </button>
          <Input
            className="w-72 text-body font-medium"
            value={draft.name}
            onChange={(e) => patch({ name: e.target.value })}
          />
          {dirty && <span className="text-small text-warning">未保存</span>}
        </div>
        <Button variant="primary" onClick={handleSave} disabled={saving}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          {saving ? "保存中..." : "保存"}
        </Button>
      </div>

      {saveError && (
        <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
          {saveError}
        </p>
      )}

      {/* 方法 + URL */}
      <Card className="flex items-center gap-2 p-3">
        <Select
          className="w-28"
          value={draft.method}
          onChange={(e) => patch({ method: e.target.value })}
        >
          <option>GET</option>
          <option>POST</option>
          <option>PUT</option>
          <option>DELETE</option>
          <option>PATCH</option>
        </Select>
        <Input
          className="flex-1 font-mono"
          placeholder="/api/xxx"
          value={draft.url}
          onChange={(e) => patch({ url: e.target.value })}
        />
        <Select
          className="w-24"
          value={draft.case_type}
          onChange={(e) => patch({ case_type: e.target.value })}
        >
          <option value="api">API</option>
          <option value="ui">UI</option>
        </Select>
      </Card>

      {/* 页签 */}
      <Card className="p-4">
        <Tabs tabs={tabs} active={tab} onChange={setTab} />
        <div className="pt-5">
          {tab === "request" && (
            <RequestTab value={draft.request} onChange={(request) => patch({ request })} />
          )}
          {tab === "assertions" && (
            <AssertionsTab
              value={draft.assertions}
              onChange={(assertions) => patch({ assertions })}
            />
          )}
          {tab === "extractors" && (
            <ExtractorsTab
              value={draft.extractors}
              onChange={(extractors) => patch({ extractors })}
            />
          )}
          {tab === "precondition" && (
            <PreconditionTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
          {tab === "ui_steps" && draft.case_type === "ui" && (
            <UiStepsTab
              value={draft.ui_steps}
              onChange={(ui_steps) => patch({ ui_steps })}
              projectId={draft.project_id}
            />
          )}
        </div>
      </Card>
    </div>
  );
}
```

⚠️ 若 `case_type` 从 `ui` 改回 `api` 且当前停在 UI 步骤页签，`tabs` 数组会不含该 key，`Tabs` 组件不会崩（只是没有高亮项），内容区也因 `&&` 判断而不渲染。可接受。

- [ ] **Step 2: 列表页用例名改为跳转链接**

在 `frontend/src/app/(main)/design/cases/page.tsx` 顶部 import 区加：

```tsx
import Link from "next/link";
```

把用例名单元格由：

```tsx
                  <td className="px-4 py-3">
                    <span className="flex items-center gap-2 font-medium text-slate-900">
                      <FlaskConical className="h-4 w-4 text-indigo-500" />
                      {c.name}
                    </span>
                  </td>
```

改为：

```tsx
                  <td className="px-4 py-3">
                    <Link
                      href={`/design/cases/${c.id}`}
                      className="flex items-center gap-2 font-medium text-slate-900 hover:text-indigo-600"
                    >
                      <FlaskConical className="h-4 w-4 text-indigo-500" />
                      {c.name}
                    </Link>
                  </td>
```

⚠️ 此处保留该文件既有的 `slate-*` 风格，避免单元格与周围表格不协调。整页的 token 迁移不属于本次范围。

- [ ] **Step 3: 类型检查 + 构建**

```bash
cd "F:/new_ai/frontend" && npm run type-check && npm run build
```

预期：均通过，且无 `window is not defined`。

- [ ] **Step 4: 手工验证**

启动前后端：

```bash
cd "F:/new_ai/backend" && python -m uvicorn app.main:app --reload --port 8000
```

```bash
cd "F:/new_ai/frontend" && npm run dev
```

浏览器逐项确认：
1. `/design/cases` 点击用例名 → 进入详情页
2. 详情页按 F5 刷新 → 正常加载（验证 Task 2 的详情接口）
3. 请求页签：添加 header、填 body JSON（Monaco 有语法高亮与行号）
4. 断言页签：下拉有 7 项；选「JSONPath 大于」时出现 expr 输入框，选「状态码等于」时消失
5. 前置条件：右侧脚本列表点「引入」→ 代码进入编辑器；改动代码后去 `/design/cases` 确认脚本模板本身未变
6. 改任意字段 → 头部出现「未保存」；点返回箭头 → 弹确认框
7. 保存 → 「未保存」消失；刷新页面数据仍在
8. 把类型改为 UI → 出现「UI 步骤」页签且带黄色提示条；改回 API → 页签消失

- [ ] **Step 5: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/app/\(main\)/design/cases/ && git commit -m "feat(case-editor): 用例详情页与列表页跳转"
```

---

