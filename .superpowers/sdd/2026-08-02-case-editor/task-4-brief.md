## Task 4: Monaco 代码编辑器包装

**Files:**
- Create: `frontend/src/components/case-editor/CodeEditor.tsx`

**Interfaces:**
- Consumes: 无
- Produces: `<CodeEditor value={string} onChange={(v: string) => void} language={string} height?={string} />` —— Task 5、7 使用

**背景：** `@monaco-editor/react` 在 Next.js App Router 下直接 import 会在构建期报 `window is not defined`（SSR 阶段无 window）。必须用 `next/dynamic` 且 `ssr: false`。本组件把这个坑隔离在一处，后续 AI 对话的代码渲染可直接复用。

- [ ] **Step 1: 创建文件**

```tsx
"use client";

import dynamic from "next/dynamic";

/**
 * Monaco 编辑器包装。
 *
 * 必须 ssr:false —— Monaco 依赖 window，SSR 阶段会报 "window is not defined"。
 * 这里统一隔离该问题，其他组件直接用 <CodeEditor />。
 */
const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
  loading: () => (
    <div className="flex h-full items-center justify-center rounded-md border border-input bg-muted text-small text-muted-foreground">
      编辑器加载中...
    </div>
  ),
});

export function CodeEditor({
  value,
  onChange,
  language = "python",
  height = "320px",
}: {
  value: string;
  onChange: (value: string) => void;
  language?: string;
  height?: string;
}) {
  return (
    <div className="overflow-hidden rounded-md border border-input" style={{ height }}>
      <MonacoEditor
        height="100%"
        language={language}
        value={value}
        onChange={(v) => onChange(v ?? "")}
        options={{
          minimap: { enabled: false },
          fontSize: 13,
          lineNumbers: "on",
          scrollBeyondLastLine: false,
          automaticLayout: true,
          tabSize: 2,
          wordWrap: "on",
        }}
      />
    </div>
  );
}
```

⚠️ `wordWrap` 的值必须是字符串 `"on"`（不是布尔），这是 Monaco 的 API 约定；写成 `true` 会类型报错。

- [ ] **Step 2: 类型检查 + 构建验证 SSR 无碍**

```bash
cd "F:/new_ai/frontend" && npm run type-check && npm run build
```

预期：均通过。构建期**不得**出现 `window is not defined`。

⚠️ 若 build 阶段报 Monaco 相关 SSR 错误，说明 `dynamic` 的 `ssr:false` 没生效——检查是否误写成了顶层 `import Editor from "@monaco-editor/react"`。

- [ ] **Step 3: 提交**

⚠️ 非 git 仓库则跳过：

```bash
cd "F:/new_ai" && git add frontend/src/components/case-editor/CodeEditor.tsx && git commit -m "feat(case-editor): Monaco 编辑器 SSR 安全包装"
```

---

