"use client";

import { Trash2, Plus } from "lucide-react";
import { Button, Input, Select, Textarea, EmptyState } from "@/components/ui";
import { ASSERTION_TYPES, DB_ASSERT_OPS, type Assertion } from "./types";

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
            const isDb = a.type === "db";
            return (
              <div key={i} className="space-y-2">
                <div className="flex items-center gap-2">
                  <Select
                    className="w-40"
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

                  {isDb && (
                    <Select
                      className="w-24"
                      value={a.op ?? "eq"}
                      onChange={(e) => update(i, { op: e.target.value })}
                    >
                      {DB_ASSERT_OPS.map((o) => (
                        <option key={o.value} value={o.value}>
                          {o.label}
                        </option>
                      ))}
                    </Select>
                  )}

                  <Input
                    className={meta?.needsExpr ? "w-48" : isDb ? "w-48" : "flex-1"}
                    placeholder={isDb ? "期望值" : "期望值"}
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

                {isDb && (
                  <Textarea
                    className="min-h-28 w-full resize-y font-mono text-small"
                    rows={3}
                    placeholder="SELECT count(*) FROM users WHERE register_date = CURDATE()  -- 取首行首列标量值"
                    value={a.sql ?? ""}
                    onChange={(e) => update(i, { sql: e.target.value })}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}

      <p className="text-small text-faint-foreground">
        JSONPath 支持 <code className="font-mono">$.a.b.c</code> 逐层取值；数据库断言取 SQL
        首行首列标量值比对（需在用例顶部绑定目标数据库）。
      </p>
    </div>
  );
}
