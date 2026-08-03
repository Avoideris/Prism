## Task 6: 请求 / 断言 / 提取器 三个页签

**Files:**
- Create: `frontend/src/components/case-editor/RequestTab.tsx`
- Create: `frontend/src/components/case-editor/AssertionsTab.tsx`
- Create: `frontend/src/components/case-editor/ExtractorsTab.tsx`

**Interfaces:**
- Consumes: Task 3 的 `RequestPayload`/`Assertion`/`Extractor`/`ASSERTION_TYPES`；Task 4 的 `CodeEditor`
- Produces（Task 8 装配时使用）：
  - `<RequestTab value={RequestPayload} onChange={(v: RequestPayload) => void} />`
  - `<AssertionsTab value={Assertion[]} onChange={(v: Assertion[]) => void} />`
  - `<ExtractorsTab value={Extractor[]} onChange={(v: Extractor[]) => void} />`

三者都是**受控组件**：不持有自身状态，改动即 `onChange` 上抛。

**样式提醒：** 用 token（`text-muted-foreground` / `border-border` / `bg-card` 等），**不要用 `slate-*`**。

- [ ] **Step 1: 创建 RequestTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input } from "@/components/ui";
import { CodeEditor } from "./CodeEditor";
import type { RequestPayload } from "./types";

/** 键值对编辑器（headers / params 共用）。 */
function KeyValueEditor({
  label,
  value,
  onChange,
}: {
  label: string;
  value: Record<string, string>;
  onChange: (v: Record<string, string>) => void;
}) {
  const entries = Object.entries(value);

  function updateKey(oldKey: string, newKey: string) {
    const next: Record<string, string> = {};
    for (const [k, v] of entries) next[k === oldKey ? newKey : k] = v;
    onChange(next);
  }

  function updateValue(key: string, v: string) {
    onChange({ ...value, [key]: v });
  }

  function remove(key: string) {
    const next = { ...value };
    delete next[key];
    onChange(next);
  }

  function add() {
    if ("" in value) return; // 已有空行，避免重复添加
    onChange({ ...value, "": "" });
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-small font-medium text-foreground">{label}</span>
        <Button variant="ghost" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加
        </Button>
      </div>
      {entries.length === 0 ? (
        <p className="text-small text-faint-foreground">暂无{label}</p>
      ) : (
        <div className="space-y-1.5">
          {entries.map(([k, v], i) => (
            <div key={i} className="flex items-center gap-2">
              <Input
                className="flex-1"
                placeholder="名称"
                value={k}
                onChange={(e) => updateKey(k, e.target.value)}
              />
              <Input
                className="flex-1"
                placeholder="值"
                value={v}
                onChange={(e) => updateValue(k, e.target.value)}
              />
              <button
                onClick={() => remove(k)}
                className="text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function RequestTab({
  value,
  onChange,
}: {
  value: RequestPayload;
  onChange: (v: RequestPayload) => void;
}) {
  return (
    <div className="space-y-6">
      <KeyValueEditor
        label="请求头"
        value={value.headers}
        onChange={(headers) => onChange({ ...value, headers })}
      />
      <KeyValueEditor
        label="查询参数"
        value={value.params}
        onChange={(params) => onChange({ ...value, params })}
      />
      <div className="space-y-2">
        <span className="text-small font-medium text-foreground">请求体（JSON）</span>
        <CodeEditor
          value={value.body}
          onChange={(body) => onChange({ ...value, body })}
          language="json"
          height="240px"
        />
      </div>
    </div>
  );
}
```

⚠️ `updateKey` 用 `Object.entries` 重建而非直接改键，是为了保留顺序。空键 `""` 作为"新行"的占位是有意为之——`add()` 里有防重入判断。

- [ ] **Step 2: 创建 AssertionsTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
import { ASSERTION_TYPES, type Assertion } from "./types";

export function AssertionsTab({
  value,
  onChange,
}: {
  value: Assertion[];
  onChange: (v: Assertion[]) => void;
}) {
  function update(index: number, patch: Partial<Assertion>) {
    onChange(value.map((a, i) => (i === index ? { ...a, ...patch } : a)));
  }

  function remove(index: number) {
    onChange(value.filter((_, i) => i !== index));
  }

  function add() {
    onChange([...value, { type: "status_code", expected: 200 }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          所有断言全部通过，用例才判定为通过。
        </p>
        <Button variant="default" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加断言
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无断言" />
      ) : (
        <div className="space-y-2">
          {value.map((a, i) => {
            const meta = ASSERTION_TYPES.find((t) => t.value === a.type);
            return (
              <div key={i} className="flex items-center gap-2">
                <Select
                  className="w-44"
                  value={a.type}
                  onChange={(e) => update(i, { type: e.target.value })}
                >
                  {ASSERTION_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>

                {meta?.needsExpr && (
                  <Input
                    className="flex-1 font-mono"
                    placeholder="$.data.token"
                    value={a.expr ?? ""}
                    onChange={(e) => update(i, { expr: e.target.value })}
                  />
                )}

                <Input
                  className={meta?.needsExpr ? "w-48" : "flex-1"}
                  placeholder="期望值"
                  value={String(a.expected ?? "")}
                  onChange={(e) => update(i, { expected: e.target.value })}
                />

                <button
                  onClick={() => remove(i)}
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

      <p className="text-small text-faint-foreground">
        JSONPath 目前支持 <code className="font-mono">$.a.b.c</code> 形式的逐层取值。
      </p>
    </div>
  );
}
```

⚠️ `expected` 统一以字符串上抛。后端 `_compare_num` 用 `float()` 转换、`status_code` 用 `==` 比较——**注意 `status_code` 的 `expected` 若是字符串 `"200"`，与 `int` 200 比较会失败**。这是已知取舍：Task 8 的保存逻辑会把纯数字字符串转回 number，见 Task 8 Step 3。

- [ ] **Step 3: 创建 ExtractorsTab.tsx**

```tsx
"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, EmptyState } from "@/components/ui";
import type { Extractor } from "./types";

export function ExtractorsTab({
  value,
  onChange,
}: {
  value: Extractor[];
  onChange: (v: Extractor[]) => void;
}) {
  function update(index: number, patch: Partial<Extractor>) {
    onChange(value.map((x, i) => (i === index ? { ...x, ...patch } : x)));
  }

  function remove(index: number) {
    onChange(value.filter((_, i) => i !== index));
  }

  function add() {
    onChange([...value, { name: "", expr: "" }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          提取的变量可在后续用例中用 <code className="font-mono">${"{名称}"}</code> 引用。
        </p>
        <Button variant="default" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加提取器
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无提取器" />
      ) : (
        <div className="space-y-2">
          {value.map((x, i) => (
            <div key={i} className="flex items-center gap-2">
              <Input
                className="w-56"
                placeholder="变量名，如 token"
                value={x.name}
                onChange={(e) => update(i, { name: e.target.value })}
              />
              <Input
                className="flex-1 font-mono"
                placeholder="$.data.token"
                value={x.expr}
                onChange={(e) => update(i, { expr: e.target.value })}
              />
              <button
                onClick={() => remove(i)}
                className="text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 4: 类型检查**

```bash
cd "F:/new_ai/frontend" && npm run type-check
```

预期：无错误。

- [ ] **Step 5: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/ && git commit -m "feat(case-editor): 请求/断言/提取器三个页签"
```

---

