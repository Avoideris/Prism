"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronUp, Copy, Loader2, Plus, Trash2, Wand2 } from "lucide-react";
import { Button, Card, EmptyState, Input, Select } from "@/components/ui";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import { useElementPages } from "@/lib/hooks";
import api from "@/lib/api";
import { UI_ACTIONS, type UiStep } from "./types";

/**
 * 步骤内联选择器的类型。顺序就是下拉顺序，xpath 在首位因为手写选择器的场景里它占绝大多数。
 *
 * 必须与后端 ui_runner._build_locator 的分支同步：这里多列一个它不认的类型，会默默
 * 落进 css 兜底分支，症状是「选了却恒不命中」——placeholder 就真踩过这个坑。
 */
const STEP_SELECTOR_TYPES = [
  "xpath",
  "css",
  "id",
  "name",
  "text",
  "placeholder",
  "role",
  "label",
  "test_id",
  "title",
  "alt",
  "playwright",
];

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
  refreshToken = 0,
  recorder,
}: {
  value: UiStep[];
  onChange: (v: UiStep[]) => void;
  projectId: number;
  /** 变化即重拉元素列表：重新解析录制脚本会新增元素，不重拉的话元素下拉是空的。 */
  refreshToken?: number;
  /** 该用例带录制脚本时提供，用于「按脚本重新生成步骤」。 */
  recorder?: { onReparse: () => void; busy: boolean; disabledReason?: string };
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
  }, [pages, refreshToken]);

  const elementById = useMemo(
    () => new Map(elements.map((element) => [element.id, element])),
    [elements]
  );

  function update(index: number, patch: Partial<UiStep>) {
    onChange(value.map((step, current) => (current === index ? { ...step, ...patch } : step)));
  }

  /**
   * 各步骤值输入框最后一次失焦时的选区，按步骤下标存。
   *
   * 为什么是 onBlur 而不是 ref：`components/ui` 的 `Input` 不是 forwardRef（React 18.3
   * 下 ref 传不进去），而且弹窗一开就把焦点抢走，那时再读 `selectionStart` 已经是 null。
   * 点 fx 会先触发输入框的 blur，时序正好——这里存下来的就是用户离开时的光标位置。
   */
  const [caret, setCaret] = useState<Record<number, [number, number]>>({});

  /** 把写法插到该步骤值的光标处（没记录过光标就追加到末尾）。 */
  function insertAt(index: number, usage: string) {
    const current = value[index]?.value ?? "";
    const [start, end] = caret[index] ?? [current.length, current.length];
    update(index, { value: current.slice(0, start) + usage + current.slice(end) });
    // 插完把光标记到写法之后：连点两次 fx 才会一个接一个插，而不是第二个把第一个盖掉。
    const next = start + usage.length;
    setCaret((prev) => ({ ...prev, [index]: [next, next] }));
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

  // 「按脚本重新生成」在页签顶部和空状态各出现一次：用户发现「步骤是空的」正是在空状态上，
  // 那里给不出入口就只能重录一遍。
  const reparseButton = recorder ? (
    <Button
      variant="default"
      onClick={recorder.onReparse}
      disabled={recorder.busy || !!recorder.disabledReason}
      title={recorder.disabledReason || "用「录制脚本」页签里的脚本重新生成步骤（覆盖现有步骤）"}
    >
      {recorder.busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wand2 className="h-4 w-4" />}
      按录制脚本生成步骤
    </Button>
  ) : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-h3 text-foreground">UI 步骤</h2>
          <p className="mt-1 text-small text-muted-foreground">
            操作与 Playwright expect 断言统一按步骤编排；元素步骤直接引用元素管理定位器。
          </p>
        </div>
        <div className="flex items-center gap-2">
          {reparseButton}
          <Button onClick={add}>
            <Plus className="h-4 w-4" /> 添加步骤
          </Button>
        </div>
      </div>

      {recorder?.disabledReason ? (
        <p className="text-small text-warning">{recorder.disabledReason}</p>
      ) : null}

      {value.length === 0 ? (
        <EmptyState
          title={recorder ? "还没有 UI 步骤 —— 该用例有录制脚本，可直接按脚本生成" : "还没有 UI 步骤"}
          action={
            <div className="flex items-center gap-2">
              {reparseButton}
              <Button onClick={add}>添加第一个步骤</Button>
            </div>
          }
        />
      ) : (
        <div className="space-y-2.5">
          {value.map((step, index) => {
            const meta = UI_ACTIONS.find((action) => action.value === step.action) ?? UI_ACTIONS[0];
            const showElement = meta.needsElement || !!meta.optionalElement;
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
                          const nextKeepsElement =
                            !!nextMeta?.needsElement || !!nextMeta?.optionalElement;
                          update(index, {
                            action: event.target.value,
                            // 换到用不上元素的动作时清掉引用，免得留下看不见却仍会保存的脏值
                            ...(nextKeepsElement ? {} : { page_id: null, element_id: null }),
                            // 目标状态是下拉（勾选/取消勾选），沿用上一个动作的自由文本会落在两个选项之外
                            ...(nextMeta?.valueOptions && !nextMeta.valueOptions.some((o) => o.value === step.value)
                              ? { value: nextMeta.valueOptions[0].value }
                              : {}),
                          });
                        }}
                      >
                        {UI_ACTIONS.map((action) => (
                          <option key={action.value} value={action.value}>{action.label}</option>
                        ))}
                      </Select>
                    </div>

                    {showElement ? (
                      <>
                        <div>
                          <label className="mb-1.5 block text-small text-muted-foreground">
                            元素页面{meta.optionalElement ? "（可选）" : ""}
                          </label>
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
                          <label className="mb-1.5 block text-small text-muted-foreground">
                            元素{meta.optionalElement ? "（留空则作用于整个页面）" : ""}
                          </label>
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
                        {/* 内联选择器：没选元素才出现。两者同时可见会让人以为能叠加，
                            而后端是元素优先、内联直接被忽略 —— 那就成了“改了不生效”的坑。 */}
                        {!step.element_id ? (
                          <div className="md:col-span-2">
                            <label className="mb-1.5 block text-small text-muted-foreground">
                              或直接写选择器（不必先去元素管理建元素）
                            </label>
                            <div className="flex gap-2">
                              <Select
                                className="w-32 shrink-0"
                                value={step.selector_type ?? "xpath"}
                                onChange={(event) => update(index, { selector_type: event.target.value })}
                              >
                                {STEP_SELECTOR_TYPES.map((t) => (
                                  <option key={t} value={t}>{t}</option>
                                ))}
                              </Select>
                              <Input
                                className="flex-1"
                                value={step.selector ?? ""}
                                onChange={(event) => update(index, { selector: event.target.value })}
                                placeholder={
                                  (step.selector_type ?? "xpath") === "xpath"
                                    ? '//input[@id="username"]（支持 ${变量}）'
                                    : "选择器值（支持 ${变量}）"
                                }
                              />
                            </div>
                          </div>
                        ) : null}
                      </>
                    ) : null}

                    {meta.needsValue ? (
                      <div className={showElement ? "md:col-span-2" : ""}>
                        <label className="mb-1.5 block text-small text-muted-foreground">
                          {meta.valueLabel ?? "输入/期望值"}
                        </label>
                        {meta.valueOptions ? (
                          <Select
                            className="w-full"
                            value={step.value ?? ""}
                            onChange={(event) => update(index, { value: event.target.value })}
                          >
                            {meta.valueOptions.map((option) => (
                              <option key={option.value} value={option.value}>{option.label}</option>
                            ))}
                          </Select>
                        ) : (
                          /* 只有自由文本值挂 fx：valueOptions 那支是枚举下拉（勾选框状态、
                             断言算子），插变量进去只会得到一个非法值。后端本来就对
                             step.value 做变量替换（ui_runner 里那一句 render_vars），
                             缺的只是界面上的入口——varsub 的报错文案还一直指着
                             「参数编辑器上的『变量/函数』」，而这张表单里没有。 */
                          <div className="flex items-center gap-1.5">
                            <Input
                              className="w-full"
                              value={step.value ?? ""}
                              onChange={(event) => update(index, { value: event.target.value })}
                              onBlur={(event) =>
                                setCaret((prev) => ({
                                  ...prev,
                                  [index]: [
                                    event.target.selectionStart ?? (step.value ?? "").length,
                                    event.target.selectionEnd ?? (step.value ?? "").length,
                                  ],
                                }))
                              }
                              placeholder={meta.valuePlaceholder ?? "填写值或期望文本"}
                            />
                            <BuiltinsButton
                              projectId={projectId}
                              label="变量/函数"
                              onPick={(usage) => insertAt(index, usage)}
                            />
                          </div>
                        )}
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
