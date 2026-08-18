"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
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
    onChange([...value, { name: "", expr: "", scope: "global" }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-small text-muted-foreground">
          提取的变量可在后续步骤用 <code className="font-mono">${"{名称}"}</code> 引用；需要跨用例共享时选择全局变量。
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
              <Select
                className="w-28"
                value={x.scope ?? "global"}
                onChange={(e) => update(i, { scope: e.target.value as "temp" | "global" })}
              >
                <option value="temp">临时变量</option>
                <option value="global">全局变量</option>
              </Select>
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
