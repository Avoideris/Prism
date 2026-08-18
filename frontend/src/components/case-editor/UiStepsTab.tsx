"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronUp, Copy, Plus, Trash2 } from "lucide-react";
import { Button, Card, EmptyState, Input, Select } from "@/components/ui";
import { useElementPages } from "@/lib/hooks";
import api from "@/lib/api";
import { UI_ACTIONS, type UiStep } from "./types";

interface FlatElement {
  id: number;
  name: string;
  pageId: number;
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
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  // 页面列表独立请求，Promise.all 避免逐页串行加载；元素只读缓存到当前编辑器会话。
  useEffect(() => {
    if (!pages || pages.length === 0) {
      setElements([]);
      return;
    }
    let cancelled = false;
    Promise.all(
      pages.map((page) =>
        api
          .get(`/elements?page_id=${page.id}`)
          .then((response) => {
            const payload = response as unknown;
            const list = Array.isArray(payload)
              ? (payload as { id: number; name: string }[])
              : ((payload as { data?: { id: number; name: string }[] })?.data ?? []);
            return list.map((element) => ({
              id: element.id,
              name: element.name,
              pageId: page.id,
              pageName: page.name,
            }));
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

  const elementById = useMemo(
    () => new Map(elements.map((element) => [element.id, element])),
    [elements]
  );

  function update(index: number, patch: Partial<UiStep>) {
    onChange(value.map((step, current) => (current === index ? { ...step, ...patch } : step)));
  }

  function add() {
    const nextIndex = value.length;
    onChange([
      ...value,
      { title: "", action: "click", page_id: null, element_id: null, value: "" },
    ]);
    setExpanded((current) => ({ ...current, [nextIndex]: true }));
  }

  function move(index: number, direction: -1 | 1) {
    const target = index + direction;
    if (target < 0 || target >= value.length) return;
    const next = [...value];
    [next[index], next[target]] = [next[target], next[index]];
    onChange(next);
  }

  function duplicate(index: number) {
    const next = [...value];
    next.splice(index + 1, 0, structuredClone(value[index]));
    onChange(next);
  }

  function remove(index: number) {
    onChange(value.filter((_, current) => current !== index));
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-h3 text-foreground">UI 步骤</h2>
          <p className="mt-1 text-small text-muted-foreground">
            操作与 Playwright expect 断言统一按步骤编排；元素步骤直接引用元素管理定位器。
          </p>
        </div>
        <Button onClick={add}>
          <Plus className="h-4 w-4" /> 添加步骤
        </Button>
      </div>

      {value.length === 0 ? (
        <EmptyState title="还没有 UI 步骤" action={<Button onClick={add}>添加第一个步骤</Button>} />
      ) : (
        <div className="space-y-2.5">
          {value.map((step, index) => {
            const meta = UI_ACTIONS.find((action) => action.value === step.action) ?? UI_ACTIONS[0];
            const element = step.element_id ? elementById.get(step.element_id) : undefined;
            const selectedPageId = step.page_id ?? element?.pageId ?? null;
            const pageElements = elements.filter((item) => item.pageId === selectedPageId);
            const isExpanded = expanded[index] ?? true;
            return (
              <Card key={index} className="overflow-hidden">
                <div className="flex items-center gap-2 px-3 py-2.5">
                  <button
                    type="button"
                    onClick={() => setExpanded((current) => ({ ...current, [index]: !isExpanded }))}
                    className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                    aria-label={isExpanded ? "收起步骤" : "展开步骤"}
                  >
                    {isExpanded ? <ChevronDown className="h-4 w-4" /> : <ChevronUp className="h-4 w-4" />}
                  </button>
                  <span className="tnum w-6 text-center text-caption text-faint-foreground">{index + 1}</span>
                  <span className="shrink-0 rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
                    {meta.label}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-body font-medium text-foreground">
                    {step.title || element?.name || (meta.needsElement ? "未选择元素" : meta.label)}
                  </span>
                  <div className="flex shrink-0 items-center gap-0.5">
                    <button type="button" onClick={() => move(index, -1)} disabled={index === 0} className="rounded p-1.5 text-muted-foreground hover:bg-muted disabled:opacity-30" aria-label="上移步骤">
                      <ChevronUp className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => move(index, 1)} disabled={index === value.length - 1} className="rounded p-1.5 text-muted-foreground hover:bg-muted disabled:opacity-30" aria-label="下移步骤">
                      <ChevronDown className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => duplicate(index)} className="rounded p-1.5 text-muted-foreground hover:bg-muted" aria-label="复制步骤">
                      <Copy className="h-4 w-4" />
                    </button>
                    <button type="button" onClick={() => remove(index)} className="rounded p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive" aria-label="删除步骤">
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>

                {isExpanded ? (
                  <div className="grid gap-3 border-t border-border px-4 py-4 md:grid-cols-2">
                    <div>
                      <label className="mb-1.5 block text-small text-muted-foreground">步骤名称</label>
                      <Input
                        className="w-full"
                        value={step.title ?? ""}
                        onChange={(event) => update(index, { title: event.target.value })}
                        placeholder={`步骤 ${index + 1}`}
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-small text-muted-foreground">动作</label>
                      <Select
                        className="w-full"
                        value={step.action}
                        onChange={(event) => {
                          const nextMeta = UI_ACTIONS.find((action) => action.value === event.target.value);
                          update(index, {
                            action: event.target.value,
                            ...(nextMeta?.needsElement ? {} : { page_id: null, element_id: null }),
                          });
                        }}
                      >
                        {UI_ACTIONS.map((action) => (
                          <option key={action.value} value={action.value}>{action.label}</option>
                        ))}
                      </Select>
                    </div>

                    {meta.needsElement ? (
                      <>
                        <div>
                          <label className="mb-1.5 block text-small text-muted-foreground">元素页面</label>
                          <Select
                            className="w-full"
                            value={selectedPageId ?? ""}
                            onChange={(event) =>
                              update(index, {
                                page_id: event.target.value ? Number(event.target.value) : null,
                                element_id: null,
                              })
                            }
                          >
                            <option value="">选择页面</option>
                            {(pages ?? []).map((page) => (
                              <option key={page.id} value={page.id}>{page.name}</option>
                            ))}
                          </Select>
                        </div>
                        <div>
                          <label className="mb-1.5 block text-small text-muted-foreground">元素</label>
                          <Select
                            className="w-full"
                            value={step.element_id ?? ""}
                            onChange={(event) =>
                              update(index, {
                                element_id: event.target.value ? Number(event.target.value) : null,
                                page_id: selectedPageId,
                              })
                            }
                          >
                            <option value="">选择元素</option>
                            {pageElements.map((item) => (
                              <option key={item.id} value={item.id}>{item.name}</option>
                            ))}
                          </Select>
                        </div>
                      </>
                    ) : null}

                    {meta.needsValue ? (
                      <div className={meta.needsElement ? "md:col-span-2" : ""}>
                        <label className="mb-1.5 block text-small text-muted-foreground">
                          {step.action === "wait" ? "等待时长（毫秒）" : step.action === "goto" ? "页面地址" : "输入/期望值"}
                        </label>
                        <Input
                          className="w-full"
                          value={step.value ?? ""}
                          onChange={(event) => update(index, { value: event.target.value })}
                          placeholder={step.action === "wait" ? "例如：1000" : "填写值或期望文本"}
                        />
                      </div>
                    ) : null}

                    <label className="flex items-center gap-2 text-small text-muted-foreground md:col-span-2">
                      <input
                        type="checkbox"
                        checked={!!step.continue_on_failure}
                        onChange={(event) => update(index, { continue_on_failure: event.target.checked })}
                        className="h-4 w-4 accent-primary"
                      />
                      当前步骤失败后继续执行
                    </label>
                  </div>
                ) : null}
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
