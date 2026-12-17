"use client";

import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronUp, Copy, Loader2, Plus, Trash2, Wand2 } from "lucide-react";
import { Button, Card, EmptyState, Input, Select } from "@/components/ui";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import { useElementPages } from "@/lib/hooks";
import api from "@/lib/api";
import { UI_ACTIONS, type UiStep } from "./types";

/**
 * 步骤内联选择器的类型。顺序即下拉顺序，xpath 在首位（手写选择器多数用它）。
 * 必须与后端 ui_runner._build_locator 的分支同步：多列它不认的类型会落进 css 兜底，「选了却恒不命中」。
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
  /** 元素种类：element=普通定位器；api=抓取接口。capture_api 步骤只能选 api。 */
  kind: string;
  /** 接口元素会提取出的变量名，用于步骤下方 ${var} 提示。 */
  apiVars: string[];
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
              ? (payload as {
                  id: number;
                  name: string;
                  element_kind?: string;
                  api_extractors?: { name: string }[] | null;
                }[])
              : ((payload as {
                  data?: {
                    id: number;
                    name: string;
                    element_kind?: string;
                    api_extractors?: { name: string }[] | null;
                  }[];
                })?.data ?? []);
            return list.map((element) => ({
              id: element.id,
              name: element.name,
              pageId: page.id,
              pageName: page.name,
              kind: element.element_kind ?? "element",
              apiVars: (element.api_extractors ?? []).map((x) => x.name).filter(Boolean),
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
            // capture_api 只列接口元素，其余动作只列普通元素，避免互相误选。
            const wantApi = !!meta.apiElement;
            const pageElements = elements.filter(
              (item) => item.pageId === selectedPageId && (item.kind === "api") === wantApi
            );
            const isExpanded = expanded[index] ?? true;
            const updateSlider = (patch: Partial<NonNullable<UiStep["slider"]>>) =>
              update(index, { slider: {
                track_selector: step.slider?.track_selector ?? "",
                success_selector: step.slider?.success_selector ?? "",
                success_state: step.slider?.success_state ?? "hidden",
                ...step.slider,
                ...patch,
              } });
            return (
              <Card key={index} className="overflow-hidden">
                <div className="flex items-center gap-2 px-3 py-2.5">
                  <button data-ui-control="button"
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
                    <button data-ui-control="button" type="button" onClick={() => move(index, -1)} disabled={index === 0} className="rounded p-1.5 text-muted-foreground hover:bg-muted disabled:opacity-30" aria-label="上移步骤">
                      <ChevronUp className="h-4 w-4" />
                    </button>
                    <button data-ui-control="button" type="button" onClick={() => move(index, 1)} disabled={index === value.length - 1} className="rounded p-1.5 text-muted-foreground hover:bg-muted disabled:opacity-30" aria-label="下移步骤">
                      <ChevronDown className="h-4 w-4" />
                    </button>
                    <button data-ui-control="button" type="button" onClick={() => duplicate(index)} className="rounded p-1.5 text-muted-foreground hover:bg-muted" aria-label="复制步骤">
                      <Copy className="h-4 w-4" />
                    </button>
                    <button data-ui-control="button" type="button" onClick={() => remove(index)} className="rounded p-1.5 text-muted-foreground hover:bg-destructive/10 hover:text-destructive" aria-label="删除步骤">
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
                          {meta.apiElement ? (
                            <p className="mt-1.5 text-caption text-faint-foreground">
                              选一个「接口」类型元素（它只定义抓哪个接口）；下面配要抽哪些返回字段。
                            </p>
                          ) : null}
                        </div>
                        {meta.apiElement ? (
                          <div className="md:col-span-2">
                            <div className="mb-1.5 flex items-center justify-between">
                              <label className="text-small text-muted-foreground">
                                提取规则（返回字段 → 变量，供后续步骤 {"${变量名}"} 用）
                              </label>
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  update(index, {
                                    extractors: [...(step.extractors ?? []), { name: "", jsonpath: "" }],
                                  })
                                }
                              >
                                <Plus className="h-3.5 w-3.5" /> 添加
                              </Button>
                            </div>
                            {(step.extractors ?? []).length === 0 ? (
                              <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-caption text-faint-foreground">
                                还没有提取规则。点「添加」配置：变量名 + JSONPath（如 $.data.list[0].id）。
                              </p>
                            ) : (
                              <div className="space-y-2">
                                {(step.extractors ?? []).map((ex, exIdx) => (
                                  <div key={exIdx} className="flex items-center gap-2">
                                    <Input
                                      className="w-40"
                                      value={ex.name}
                                      onChange={(event) => {
                                        const next = [...(step.extractors ?? [])];
                                        next[exIdx] = { ...next[exIdx], name: event.target.value };
                                        update(index, { extractors: next });
                                      }}
                                      placeholder="变量名 如 firstId"
                                    />
                                    <Input
                                      className="flex-1 font-mono text-small"
                                      value={ex.jsonpath}
                                      onChange={(event) => {
                                        const next = [...(step.extractors ?? [])];
                                        next[exIdx] = { ...next[exIdx], jsonpath: event.target.value };
                                        update(index, { extractors: next });
                                      }}
                                      placeholder="$.data.list[0].id"
                                    />
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      onClick={() =>
                                        update(index, {
                                          extractors: (step.extractors ?? []).filter((_, i) => i !== exIdx),
                                        })
                                      }
                                    >
                                      <Trash2 className="h-3.5 w-3.5 text-destructive" />
                                    </Button>
                                  </div>
                                ))}
                              </div>
                            )}
                            <p className="mt-1.5 text-caption text-faint-foreground">
                              JSONPath 支持 $.a.b、$.a[0].b、$.a[-1]（与接口断言同一套引擎）。
                            </p>
                          </div>
                        ) : null}
                        {/* 内联选择器：没选元素才出现。两者同时可见会让人以为能叠加，
                            而后端是元素优先、内联直接被忽略 —— 那就成了“改了不生效”的坑。 */}
                        {!step.element_id && !meta.apiElement ? (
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

                    {(step.action === "slide_drag" || step.action === "slide_gap") && <div className="grid gap-3 border-t border-border pt-3 md:col-span-2 md:grid-cols-2">
                      <p className="text-small text-muted-foreground md:col-span-2">拖动手柄使用上方的元素或内联选择器。</p>
                      <div><label className="mb-1.5 block text-small text-muted-foreground">滑动轨道选择器</label><Input className="w-full" value={step.slider?.track_selector ?? ""} onChange={(event) => updateSlider({ track_selector: event.target.value })} placeholder=".verify-bar-area" /></div>
                      <div><label className="mb-1.5 block text-small text-muted-foreground">验证结果选择器</label><Input className="w-full" value={step.slider?.success_selector ?? ""} onChange={(event) => updateSlider({ success_selector: event.target.value })} placeholder=".verifybox" /></div>
                      {step.action === "slide_gap" && <>
                        <div><label className="mb-1.5 block text-small text-muted-foreground">缺口背景图选择器</label><Input className="w-full" value={step.slider?.background_selector ?? ""} onChange={(event) => updateSlider({ background_selector: event.target.value })} placeholder=".verify-img-panel img" /></div>
                        <div><label className="mb-1.5 block text-small text-muted-foreground">拼图块选择器</label><Input className="w-full" value={step.slider?.piece_selector ?? ""} onChange={(event) => updateSlider({ piece_selector: event.target.value })} placeholder=".verify-sub-block img" /></div>
                      </>}
                      <div><label className="mb-1.5 block text-small text-muted-foreground">验证成功状态</label><Select className="w-full" value={step.slider?.success_state ?? "hidden"} onChange={(event) => updateSlider({ success_state: event.target.value as "hidden" | "visible" })}><option value="hidden">选择器消失</option><option value="visible">选择器出现</option></Select></div>
                      <div><label className="mb-1.5 block text-small text-muted-foreground">校准偏移（CSS px）</label><Input type="number" min={-80} max={80} className="w-full" value={step.slider?.offset_px ?? 0} onChange={(event) => updateSlider({ offset_px: Number(event.target.value) })} /></div>
                      {step.action === "slide_gap" && <div><label className="mb-1.5 block text-small text-muted-foreground">最低匹配置信度</label><Input type="number" min={0} max={1} step={0.05} className="w-full" value={step.slider?.min_confidence ?? 0.6} onChange={(event) => updateSlider({ min_confidence: Number(event.target.value) })} /></div>}
                      {step.action === "slide_gap" && <>
                        <div><label className="mb-1.5 block text-small text-muted-foreground">验证码刷新按钮选择器</label><Input className="w-full" value={step.slider?.refresh_selector ?? ""} onChange={(event) => updateSlider({ refresh_selector: event.target.value })} placeholder=".verify-refresh" /></div>
                        <div><label className="mb-1.5 block text-small text-muted-foreground">最多刷新次数</label><Input type="number" min={0} max={2} step={1} className="w-full" value={step.slider?.max_refreshes ?? 0} onChange={(event) => updateSlider({ max_refreshes: Number(event.target.value) })} /></div>
                      </>}
                    </div>}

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
