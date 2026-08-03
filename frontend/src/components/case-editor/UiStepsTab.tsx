"use client";

import { useEffect, useState } from "react";
import { Trash2, Plus } from "lucide-react";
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
