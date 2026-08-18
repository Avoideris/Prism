"use client";

import { useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import {
  Button,
  Card,
  EmptyState,
  Input,
  MethodBadge,
  Modal,
  Select,
} from "@/components/ui";
import { useApiModules, useApis } from "@/lib/hooks";
import type { ApiStep, RequestPayload } from "./types";
import { AssertionsTab } from "./AssertionsTab";
import { ExtractorsTab } from "./ExtractorsTab";
import { RequestTab } from "./RequestTab";

export function ApiStepsTab({
  value,
  onChange,
  projectId,
}: {
  value: ApiStep[];
  onChange: (v: ApiStep[]) => void;
  projectId: number;
}) {
  const { data: apis } = useApis(projectId);
  const { data: modules } = useApiModules(projectId);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [pickerOpen, setPickerOpen] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const [keyword, setKeyword] = useState("");
  const [moduleId, setModuleId] = useState("");

  const apiById = useMemo(
    () => new Map((apis ?? []).map((api) => [api.id, api])),
    [apis]
  );
  const filteredApis = useMemo(() => {
    const normalizedKeyword = keyword.trim().toLowerCase();
    return (apis ?? []).filter((api) => {
      if (moduleId && api.module_id !== Number(moduleId)) return false;
      if (!normalizedKeyword) return true;
      return `${api.name} ${api.method} ${api.path}`
        .toLowerCase()
        .includes(normalizedKeyword);
    });
  }, [apis, keyword, moduleId]);

  function update(index: number, patch: Partial<ApiStep>) {
    onChange(value.map((step, current) => (current === index ? { ...step, ...patch } : step)));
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

  function openPicker() {
    setSelectedIds(new Set());
    setKeyword("");
    setModuleId("");
    setPickerOpen(true);
  }

  function toggleSelected(apiId: number) {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(apiId)) next.delete(apiId);
      else next.add(apiId);
      return next;
    });
  }

  function addSelectedApis() {
    const selectedApis = (apis ?? []).filter((api) => selectedIds.has(api.id));
    if (selectedApis.length === 0) return;
    const start = value.length;
    onChange([
      ...value,
      ...selectedApis.map((api) => ({
        title: api.name,
        api_id: api.id,
        assertions: [],
        extractors: [],
      })),
    ]);
    setExpanded((current) => ({ ...current, [start]: true }));
    setPickerOpen(false);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-h3 text-foreground">接口步骤</h2>
          <p className="mt-1 text-small text-muted-foreground">
            批量选择接口后，一个接口生成一个有序步骤；前一步提取的变量可在后续步骤中引用。
          </p>
        </div>
        <Button onClick={openPicker} disabled={!apis || apis.length === 0}>
          <Plus className="h-4 w-4" /> 选择接口
        </Button>
      </div>

      {!apis || apis.length === 0 ? (
        <EmptyState title="当前项目还没有接口，请先到接口管理新增或导入接口" />
      ) : value.length === 0 ? (
        <EmptyState
          title="还没有接口步骤"
          action={
            <Button onClick={openPicker}>
              <Plus className="h-4 w-4" /> 选择接口并生成步骤
            </Button>
          }
        />
      ) : (
        <div className="space-y-2.5">
          {value.map((step, index) => {
            const api = step.api_id ? apiById.get(step.api_id) : undefined;
            const isExpanded = !!expanded[index];
            const request: RequestPayload = {
              headers: step.request?.headers ?? {},
              params: step.request?.params ?? {},
              body: step.request?.body ?? "",
            };
            return (
              <Card key={`${step.api_id ?? "empty"}-${index}`} className="overflow-hidden">
                <div className="flex items-center gap-2 px-3 py-2.5">
                  <button
                    type="button"
                    onClick={() =>
                      setExpanded((current) => ({ ...current, [index]: !isExpanded }))
                    }
                    className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                    aria-label={isExpanded ? "收起步骤" : "展开步骤"}
                  >
                    {isExpanded ? (
                      <ChevronDown className="h-4 w-4" />
                    ) : (
                      <ChevronRight className="h-4 w-4" />
                    )}
                  </button>
                  <span className="tnum w-6 text-center text-caption text-faint-foreground">
                    {index + 1}
                  </span>
                  {api ? <MethodBadge method={api.method} /> : null}
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-body font-medium text-foreground">
                      {step.title || api?.name || "未选择接口"}
                    </div>
                    <div className="truncate font-mono text-caption text-muted-foreground">
                      {api?.path ?? "请展开并选择接口"}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-0.5">
                    <button
                      type="button"
                      onClick={() => move(index, -1)}
                      disabled={index === 0}
                      className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                      aria-label="上移步骤"
                    >
                      <ChevronUp className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => move(index, 1)}
                      disabled={index === value.length - 1}
                      className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                      aria-label="下移步骤"
                    >
                      <ChevronDown className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => duplicate(index)}
                      className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                      aria-label="复制步骤"
                    >
                      <Copy className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => remove(index)}
                      className="rounded p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                      aria-label="删除步骤"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>

                {isExpanded ? (
                  <div className="space-y-5 border-t border-border px-4 py-4">
                    <div className="grid gap-3 md:grid-cols-[1fr_1.4fr]">
                      <div>
                        <label className="mb-1.5 block text-small text-muted-foreground">
                          步骤名称
                        </label>
                        <Input
                          className="w-full"
                          value={step.title ?? ""}
                          onChange={(event) => update(index, { title: event.target.value })}
                          placeholder={api?.name ?? `步骤 ${index + 1}`}
                        />
                      </div>
                      <div>
                        <label className="mb-1.5 block text-small text-muted-foreground">
                          引用接口
                        </label>
                        <Select
                          className="w-full"
                          value={step.api_id ?? ""}
                          onChange={(event) =>
                            update(index, {
                              api_id: event.target.value ? Number(event.target.value) : null,
                            })
                          }
                        >
                          <option value="">选择接口</option>
                          {(apis ?? []).map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.method} · {item.name} · {item.path}
                            </option>
                          ))}
                        </Select>
                      </div>
                    </div>

                    <details className="rounded-lg border border-border p-3">
                      <summary className="cursor-pointer text-small font-medium text-foreground">
                        请求覆盖（可选，留空则继承接口定义）
                      </summary>
                      <div className="mt-4 space-y-4">
                        <div className="grid gap-3 sm:grid-cols-[120px_1fr]">
                          <Select
                            value={step.request?.method ?? ""}
                            onChange={(event) =>
                              update(index, {
                                request: { ...step.request, method: event.target.value || undefined },
                              })
                            }
                          >
                            <option value="">继承方法</option>
                            {['GET', 'POST', 'PUT', 'DELETE', 'PATCH'].map((method) => (
                              <option key={method} value={method}>{method}</option>
                            ))}
                          </Select>
                          <Input
                            className="w-full font-mono"
                            value={step.request?.url ?? ""}
                            onChange={(event) =>
                              update(index, {
                                request: { ...step.request, url: event.target.value || undefined },
                              })
                            }
                            placeholder={api?.path ?? "继承接口路径"}
                          />
                        </div>
                        <RequestTab
                          value={request}
                          onChange={(nextRequest) =>
                            update(index, {
                              request: {
                                ...step.request,
                                headers: nextRequest.headers,
                                params: nextRequest.params,
                                body: nextRequest.body,
                              },
                            })
                          }
                        />
                      </div>
                    </details>

                    <div>
                      <div className="mb-2 text-small font-medium text-foreground">本步骤断言</div>
                      <AssertionsTab
                        value={step.assertions ?? []}
                        onChange={(assertions) => update(index, { assertions })}
                      />
                    </div>
                    <div>
                      <div className="mb-2 text-small font-medium text-foreground">响应提取</div>
                      <ExtractorsTab
                        value={step.extractors ?? []}
                        onChange={(extractors) => update(index, { extractors })}
                      />
                    </div>
                  </div>
                ) : null}
              </Card>
            );
          })}
        </div>
      )}

      <Modal
        open={pickerOpen}
        onClose={() => setPickerOpen(false)}
        title="选择接口"
        width="max-w-3xl"
        footer={
          <>
            <Button variant="default" onClick={() => setPickerOpen(false)}>
              取消
            </Button>
            <Button onClick={addSelectedApis} disabled={selectedIds.size === 0}>
              添加 {selectedIds.size} 个步骤
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid gap-2 sm:grid-cols-[220px_1fr]">
            <Select value={moduleId} onChange={(event) => setModuleId(event.target.value)}>
              <option value="">全部模块</option>
              {(modules ?? []).map((module) => (
                <option key={module.id} value={module.id}>{module.name}</option>
              ))}
            </Select>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
              <Input
                className="w-full pl-9"
                value={keyword}
                onChange={(event) => setKeyword(event.target.value)}
                placeholder="搜索接口名称、方法或路径"
              />
            </div>
          </div>
          <div className="max-h-[420px] overflow-y-auto rounded-lg border border-border">
            {filteredApis.length === 0 ? (
              <div className="px-4 py-12 text-center text-small text-muted-foreground">
                没有匹配的接口
              </div>
            ) : (
              filteredApis.map((api) => (
                <label
                  key={api.id}
                  className="flex cursor-pointer items-center gap-3 border-b border-border/60 px-4 py-3 last:border-0 hover:bg-muted/40"
                >
                  <input
                    type="checkbox"
                    checked={selectedIds.has(api.id)}
                    onChange={() => toggleSelected(api.id)}
                    className="h-4 w-4 accent-primary"
                  />
                  <MethodBadge method={api.method} />
                  <span className="min-w-0 flex-1 truncate text-body font-medium text-foreground">
                    {api.name}
                  </span>
                  <code className="max-w-[45%] truncate text-caption text-muted-foreground">
                    {api.path}
                  </code>
                </label>
              ))
            )}
          </div>
        </div>
      </Modal>
    </div>
  );
}
