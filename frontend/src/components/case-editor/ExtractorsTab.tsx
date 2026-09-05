"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, Select, EmptyState } from "@/components/ui";
import { EXTRACT_SOURCES, type ExtractSource, type Extractor } from "./types";

const SOURCE_BY_VALUE = new Map(EXTRACT_SOURCES.map((s) => [s.value, s]));

/**
 * 响应提取器编辑器（§5.35）。
 *
 * 只在**接口管理**里出现：提取器挂在接口资产上，用例步骤不再各配一份
 * （2026-08-21 用户定夺「二个地方都有提取标量，系统很难判断去哪个」）。
 */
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
    onChange([...value, { name: "", source: "body", expr: "", scope: "global" }]);
  }

  return (
    <div className="space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <p className="text-small text-muted-foreground">
            本接口每次被用例步骤引用、请求返回后执行提取；提取到的变量可在后续步骤用{" "}
            <code className="font-mono">${"{名称}"}</code> 引用，需要跨用例共享时选择全局变量。
          </p>
          <p className="text-xs text-faint-foreground">
            表达式直接在响应上求值，<span className="text-muted-foreground">不做</span>{" "}
            <code className="font-mono">${"{}"}</code> 替换。没取到会在报告里按行标出来，不会静默当空值。
          </p>
        </div>
        <Button variant="default" size="sm" onClick={add} className="shrink-0">
          <Plus className="h-3.5 w-3.5" /> 添加提取器
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="暂无提取器" />
      ) : (
        <div className="space-y-2">
          {value.map((x, i) => {
            const meta = SOURCE_BY_VALUE.get(x.source ?? "body") ?? EXTRACT_SOURCES[0];
            return (
              <div key={i} className="space-y-1">
                <div className="flex items-center gap-2">
                  <Input
                    className="w-44"
                    placeholder="变量名，如 token"
                    value={x.name}
                    onChange={(e) => update(i, { name: e.target.value })}
                  />
                  <Select
                    className="w-40 shrink-0"
                    value={x.source ?? "body"}
                    onChange={(e) =>
                      update(i, { source: e.target.value as ExtractSource })
                    }
                  >
                    {EXTRACT_SOURCES.map((s) => (
                      <option key={s.value} value={s.value}>
                        {s.label}
                      </option>
                    ))}
                  </Select>
                  <Input
                    className="flex-1 font-mono"
                    placeholder={meta.needsExpr ? meta.placeholder : "该来源不需要表达式"}
                    value={meta.needsExpr ? x.expr : ""}
                    disabled={!meta.needsExpr}
                    onChange={(e) => update(i, { expr: e.target.value })}
                  />
                  <Select
                    className="w-28 shrink-0"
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
                {/* 写法提示跟着来源走：七种来源的表达式各写各的，只给一个通用占位符等于没提示 */}
                <p className="pl-1 text-xs text-faint-foreground">{meta.hint}</p>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
