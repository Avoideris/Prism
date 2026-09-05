"use client";

import { useState } from "react";
import { Trash2, Plus, Code2, Table2, Wand2 } from "lucide-react";
import { Button, Input } from "@/components/ui";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import type { KVRow } from "./model";

export { parseKV, serializeKV } from "./model";
export type { KVRow } from "./model";

/** 按用途给 key/value 列的 placeholder —— 本组件被 Headers / Params / 表单字段共用，
 *  写死成某一种会给另外两种误导性示例。 */
const PLACEHOLDERS: Record<string, { key: string; value: string }> = {
  Headers: { key: "Content-Type", value: "application/json" },
  Params: { key: "page", value: "1" },
  表单字段: { key: "username", value: "admin" },
};
const FALLBACK_PLACEHOLDER = { key: "名称", value: "值" };

/** 键值对编辑器：表格视图与 JSON 视图双切换，含 key/value/注释 三列。 */
export function ApiParamsEditor({
  label,
  value,
  onChange,
}: {
  label: string;
  value: KVRow[];
  onChange: (v: KVRow[]) => void;
}) {
  const ph = PLACEHOLDERS[label] ?? FALLBACK_PLACEHOLDER;

  function add() {
    onChange([...value, { key: "", value: "", comment: "" }]);
  }
  function update(idx: number, patch: Partial<KVRow>) {
    onChange(value.map((r, i) => (i === idx ? { ...r, ...patch } : r)));
  }
  function remove(idx: number) {
    onChange(value.filter((_, i) => i !== idx));
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-end">
        <Button variant="ghost" size="sm" onClick={add}>
          <Plus className="h-3.5 w-3.5" /> 添加{label}
        </Button>
      </div>
      {value.length === 0 ? (
        <button
          onClick={add}
          className="w-full rounded-md border border-dashed border-border py-4 text-small text-faint-foreground transition-colors hover:border-foreground/30 hover:text-muted-foreground"
        >
          暂无{label}，点击添加第一行
        </button>
      ) : (
        <div className="overflow-x-auto">
          <div className="min-w-[560px] space-y-1.5">
            <div className="grid grid-cols-[minmax(120px,1.2fr)_minmax(160px,2fr)_minmax(120px,1.5fr)_32px] gap-2 px-1 text-caption font-medium text-muted-foreground">
              <span>Key</span>
              <span>Value</span>
              <span>注释 / 说明</span>
              <span />
            </div>
            {value.map((r, i) => (
              <div
                key={i}
                className="grid grid-cols-[minmax(120px,1.2fr)_minmax(160px,2fr)_minmax(120px,1.5fr)_32px] items-center gap-2"
              >
                <Input
                  className="w-full min-w-0 font-mono text-small"
                  placeholder={ph.key}
                  value={r.key}
                  onChange={(e) => update(i, { key: e.target.value })}
                />
                <Input
                  className="w-full min-w-0 font-mono text-small"
                  placeholder={ph.value}
                  value={r.value}
                  onChange={(e) => update(i, { value: e.target.value })}
                />
                <Input
                  className="w-full min-w-0 text-small"
                  placeholder="可选，帮助理解用途"
                  value={r.comment}
                  onChange={(e) => update(i, { comment: e.target.value })}
                />
                <button
                  onClick={() => remove(i)}
                  className="flex h-6 w-6 shrink-0 items-center justify-center text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/** 双视图切换包装：表格视图（ApiParamsEditor）与 JSON 视图（textarea）切换。
 *  表格模型为 KVRow[]，JSON 视图直接编辑行数组的 JSON 文本。 */
export function ApiParamsDual({
  label,
  rows,
  onChange,
  projectId,
}: {
  label: string;
  rows: KVRow[];
  onChange: (v: KVRow[]) => void;
  projectId?: number | null;
}) {
  return <DualView label={label} rows={rows} onChange={onChange} projectId={projectId} />;
}

/** 双视图通用壳：表格 ↔ JSON，含格式化。 */
export function DualView({
  label,
  rows,
  onChange,
  projectId,
}: {
  label: string;
  rows: KVRow[];
  onChange: (v: KVRow[]) => void;
  /** 给得出来就在工具条上挂 fx 清单按钮（Headers / Params / 表单字段共用这一处） */
  projectId?: number | null;
}) {
  const [view, setView] = useState<"table" | "json">("table");
  const [jsonText, setJsonText] = useState("");

  // 切到 JSON 视图时同步一份格式化的行数组文本
  function switchToJson() {
    setJsonText(JSON.stringify(rows, null, 2));
    setView("json");
  }
  function switchToTable() {
    // 把 JSON 文本解析回行数组（容错：解析失败保留原表格，提示）
    try {
      const data = JSON.parse(jsonText || "[]");
      if (Array.isArray(data)) {
        onChange(
          data
            .filter((x) => x && typeof x === "object")
            .map((x) => ({
              key: String(x.key ?? ""),
              value: String(x.value ?? ""),
              comment: String(x.comment ?? ""),
            }))
        );
      }
    } catch {
      // 解析失败不丢数据：保持现有 rows 不变
    }
    setView("table");
  }
  function formatJson() {
    try {
      setJsonText(JSON.stringify(JSON.parse(jsonText), null, 2));
    } catch {
      // 格式化失败静默（用户正在编辑未完结的 JSON）
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-small font-medium text-foreground">{label}</span>
        <div className="flex items-center gap-1">
          {projectId !== undefined && <BuiltinsButton projectId={projectId} label="变量/函数" />}
          {view === "json" && (
            <Button variant="ghost" size="sm" onClick={formatJson} title="格式化 JSON">
              <Wand2 className="h-3.5 w-3.5" /> 格式化
            </Button>
          )}
          <div className="flex overflow-hidden rounded-md border border-border">
            <button
              onClick={() => view !== "table" && switchToTable()}
              className={`flex items-center gap-1 px-2.5 py-1 text-caption transition-colors ${
                view === "table"
                  ? "bg-muted text-foreground"
                  : "text-muted-foreground hover:bg-muted/60"
              }`}
            >
              <Table2 className="h-3.5 w-3.5" /> 表格
            </button>
            <button
              onClick={() => view !== "json" && switchToJson()}
              className={`flex items-center gap-1 px-2.5 py-1 text-caption transition-colors ${
                view === "json"
                  ? "bg-muted text-foreground"
                  : "text-muted-foreground hover:bg-muted/60"
              }`}
            >
              <Code2 className="h-3.5 w-3.5" /> JSON
            </button>
          </div>
        </div>
      </div>
      {view === "table" ? (
        <ApiParamsEditor label={label} value={rows} onChange={onChange} />
      ) : (
        <textarea
          className="h-40 w-full rounded-md border border-input bg-card p-2 font-mono text-small text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20"
          value={jsonText}
          onChange={(e) => setJsonText(e.target.value)}
          spellCheck={false}
          placeholder='[{"key":"Content-Type","value":"application/json","comment":"JSON 请求体"}]'
        />
      )}
    </div>
  );
}
