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
