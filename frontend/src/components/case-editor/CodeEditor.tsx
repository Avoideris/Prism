"use client";

import dynamic from "next/dynamic";
import { useTheme } from "@/lib/useTheme";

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
  const { isDark } = useTheme();
  return (
    <div className="overflow-hidden rounded-md border border-input" style={{ height }}>
      <MonacoEditor
        height="100%"
        theme={isDark ? "vs-dark" : "light"}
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
