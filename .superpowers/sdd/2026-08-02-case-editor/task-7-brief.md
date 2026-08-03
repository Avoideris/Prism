## Task 7: 前置条件与 UI 步骤两个页签

**Files:**
- Create: `frontend/src/components/case-editor/PreconditionTab.tsx`
- Create: `frontend/src/components/case-editor/UiStepsTab.tsx`

**Interfaces:**
- Consumes: Task 3 的 `Dependency`/`UiStep`/`UI_ACTIONS`；Task 4 的 `CodeEditor`；现有 hooks `useTestScripts`/`useElementPages`/`useElements`/`useCases`
- Produces（Task 8 装配时使用）：
  - `<PreconditionTab draft={CaseDraft} onChange={(patch: Partial<CaseDraft>) => void} projectId={number} />`
  - `<UiStepsTab value={UiStep[]} onChange={(v: UiStep[]) => void} projectId={number} />`

⚠️ `PreconditionTab` 的 `onChange` 收的是 **`Partial<CaseDraft>` 补丁**（因为它要同时改 `pre_script`/`pre_language`/`pre_ref_case_id`/`pre_dependencies` 四个字段），与 Task 6 三个页签的整值替换风格不同——这是有意的。

- [ ] **Step 1: 创建 PreconditionTab.tsx**

```tsx
"use client";

import { Trash2, Plus, FileCode } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import { useTestScripts, useCases } from "@/lib/hooks";
import { CodeEditor } from "./CodeEditor";
import type { CaseDraft, Dependency } from "./types";

export function PreconditionTab({
  draft,
  onChange,
  projectId,
}: {
  draft: CaseDraft;
  onChange: (patch: Partial<CaseDraft>) => void;
  projectId: number;
}) {
  const { data: scripts } = useTestScripts(projectId);
  const { data: allCases } = useCases(projectId);

  // 排除自身，防止自引用死循环
  const refCandidates = (allCases ?? []).filter((c) => c.id !== draft.id);

  /** 引入脚本模板：复制 content 进 pre_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (draft.pre_script.trim() && !confirm(`将覆盖当前前置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ pre_script: content });
  }

  function updateDep(index: number, patch: Partial<Dependency>) {
    onChange({
      pre_dependencies: draft.pre_dependencies.map((d, i) =>
        i === index ? { ...d, ...patch } : d
      ),
    });
  }

  return (
    <div className="flex gap-5">
      {/* 主区 */}
      <div className="flex-1 space-y-4">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">引用用例</span>
            <Select
              className="w-56"
              value={draft.pre_ref_case_id ?? ""}
              onChange={(e) =>
                onChange({
                  pre_ref_case_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">无</option>
              {refCandidates.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </Select>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">语言</span>
            <Select
              className="w-32"
              value={draft.pre_language}
              onChange={(e) => onChange({ pre_language: e.target.value })}
            >
              <option value="python">Python</option>
              <option value="javascript">JavaScript</option>
            </Select>
          </div>
        </div>

        {draft.pre_language !== "python" && (
          <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
            JS 前置脚本可保存，但执行引擎暂不支持，运行时会跳过。
          </p>
        )}

        <CodeEditor
          value={draft.pre_script}
          onChange={(pre_script) => onChange({ pre_script })}
          language={draft.pre_language === "python" ? "python" : "javascript"}
          height="360px"
        />

        <p className="text-small text-faint-foreground">
          可用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code> 写入变量，
          或读写 <code className="font-mono">variables</code> 字典。
        </p>
      </div>

      {/* 右侧栏 */}
      <div className="w-72 shrink-0 space-y-4">
        {/* 脚本列表 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center gap-1.5 text-small font-medium text-foreground">
            <FileCode className="h-4 w-4" /> 脚本列表
          </div>
          {!scripts || scripts.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无脚本模板</p>
          ) : (
            <div className="space-y-1.5">
              {scripts.map((s) => (
                <div
                  key={s.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-border px-2 py-1.5"
                >
                  <span className="truncate text-small text-foreground" title={s.name}>
                    {s.name}
                  </span>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => importScript(s.content, s.name)}
                  >
                    引入
                  </Button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            引入即复制，此后修改不影响原脚本。
          </p>
        </Card>

        {/* 依赖管理 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-small font-medium text-foreground">依赖管理</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                onChange({
                  pre_dependencies: [...draft.pre_dependencies, { name: "", version: "" }],
                })
              }
            >
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>

          {draft.pre_dependencies.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无依赖</p>
          ) : (
            <div className="space-y-1.5">
              {draft.pre_dependencies.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <Input
                    className="flex-1"
                    placeholder="包名"
                    value={d.name}
                    onChange={(e) => updateDep(i, { name: e.target.value })}
                  />
                  <Input
                    className="w-20"
                    placeholder="版本"
                    value={d.version}
                    onChange={(e) => updateDep(i, { version: e.target.value })}
                  />
                  <button
                    onClick={() =>
                      onChange({
                        pre_dependencies: draft.pre_dependencies.filter((_, j) => j !== i),
                      })
                    }
                    className="text-faint-foreground transition-colors hover:text-destructive"
                    aria-label="删除"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            依赖当前仅作记录，执行时不会自动安装。
          </p>
        </Card>
      </div>
    </div>
  );
}
```

⚠️ `useTestScripts(projectId)` 返回的项含 `content` 字段（见 `hooks.ts` 的 `TestScriptItem`），`importScript` 依赖它。

- [ ] **Step 2: 创建 UiStepsTab.tsx**

```tsx
"use client";

import { useEffect, useState } from "react";
import { Trash2, Plus, AlertTriangle } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
import { useElementPages } from "@/lib/hooks";
import api from "@/lib/api";
import { UI_ACTIONS, type UiStep } from "./types";

interface FlatElement {
  id: number;
  name: string;
  pageName: string;
}

export function UiStepsTab({
  value,
  onChange,
  projectId,
}: {
  value: UiStep[];
  onChange: (v: UiStep[]) => void;
  projectId: number;
}) {
  const { data: pages } = useElementPages(projectId);
  const [elements, setElements] = useState<FlatElement[]>([]);

  // 后端无「按项目列全部元素」接口，需按页面逐个拉取后聚合
  useEffect(() => {
    if (!pages || pages.length === 0) {
      setElements([]);
      return;
    }
    let cancelled = false;
    Promise.all(
      pages.map((p) =>
        api
          .get(`/elements?page_id=${p.id}`)
          .then((res) => {
            const list = (res as unknown as { data?: { id: number; name: string }[] }).data ?? [];
            return list.map((e) => ({ id: e.id, name: e.name, pageName: p.name }));
          })
          .catch(() => [] as FlatElement[])
      )
    ).then((groups) => {
      if (!cancelled) setElements(groups.flat());
    });
    return () => {
      cancelled = true;
    };
  }, [pages]);

  function update(index: number, patch: Partial<UiStep>) {
    onChange(value.map((s, i) => (i === index ? { ...s, ...patch } : s)));
  }

  // 按页面分组，供 optgroup 渲染
  const grouped = elements.reduce<Record<string, FlatElement[]>>((acc, e) => {
    (acc[e.pageName] ??= []).push(e);
    return acc;
  }, {});

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
        <p className="text-small text-warning">
          UI 步骤可以保存，但执行引擎（Playwright）尚未接入，保存的步骤暂不会被执行。
        </p>
      </div>

      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          步骤引用元素管理中的定位器，页面改版只需改元素，用例自动生效。
        </p>
        <Button
          variant="default"
          size="sm"
          onClick={() => onChange([...value, { action: "click", element_id: null, value: "" }])}
        >
          <Plus className="h-3.5 w-3.5" /> 添加步骤
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无步骤" />
      ) : (
        <div className="space-y-2">
          {value.map((s, i) => {
            const meta = UI_ACTIONS.find((a) => a.value === s.action);
            return (
              <div key={i} className="flex items-center gap-2">
                <span className="w-6 text-small text-faint-foreground">{i + 1}</span>
                <Select
                  className="w-32"
                  value={s.action}
                  onChange={(e) => update(i, { action: e.target.value })}
                >
                  {UI_ACTIONS.map((a) => (
                    <option key={a.value} value={a.value}>
                      {a.label}
                    </option>
                  ))}
                </Select>

                <Select
                  className="flex-1"
                  value={s.element_id ?? ""}
                  onChange={(e) =>
                    update(i, { element_id: e.target.value ? Number(e.target.value) : null })
                  }
                >
                  <option value="">选择元素</option>
                  {Object.entries(grouped).map(([pageName, list]) => (
                    <optgroup key={pageName} label={pageName}>
                      {list.map((el) => (
                        <option key={el.id} value={el.id}>
                          {el.name}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </Select>

                {meta?.needsValue && (
                  <Input
                    className="w-48"
                    placeholder="值"
                    value={s.value}
                    onChange={(e) => update(i, { value: e.target.value })}
                  />
                )}

                <button
                  onClick={() => onChange(value.filter((_, j) => j !== i))}
                  className="text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
```

⚠️ `/elements` 返回的是 `{code,message,data}` 包装体（该端点手写返回，非 `response_model`）。`lib/api.ts` 的拦截器已取过一层 `response.data`，所以这里再取 `.data` 才是数组——与 `lib/swr.ts` 中 `fetcher` 的解包逻辑一致。

- [ ] **Step 3: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。若 `useTestScripts` 返回类型不含 `content`，去 `hooks.ts` 确认 `TestScriptItem` 定义。

- [ ] **Step 4: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/ && git commit -m "feat(case-editor): 前置条件与 UI 步骤页签"
```

---

