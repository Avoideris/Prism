"use client";

import { useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import {
  Play,
  Loader2,
  AlertTriangle,
  Copy,
  ListTree,
  FileText,
  Variable,
  X,
} from "lucide-react";
import { error as toastError } from "@/lib/toast";
import { Button, ContextMenu, Input, Select, useContextMenu } from "@/components/ui";
import type { ContextMenuItem } from "@/components/ui";
import { useEnvironments, useDefaultEnv, debugApi, type ApiDebugResult } from "@/lib/hooks";
import {
  serializeBody,
  serializeKV,
  type BodyModel,
  type KVRow,
} from "@/components/api-editor/model";
import { composeDebugUrl, hasPlaceholder } from "@/components/api-editor/debugUrl";
import { JsonTree, type JsonNodeInfo } from "@/components/api-editor/JsonTree";
import { suggestVarName, type PathSegment } from "@/components/api-editor/jsonpath";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import {
  EXTRACT_SOURCES,
  type ExtractSource,
  type Extractor,
} from "@/components/case-editor/types";
import { cn } from "@/lib/utils";

/** 提取来源的中文名。清单本身来自 case-editor/types，这里只做 value → label。 */
const SOURCE_LABEL = new Map(EXTRACT_SOURCES.map((s) => [s.value as string, s.label]));

/**
 * 右键刚加进「提取变量」的那条（§5.37）。
 *
 * 刻意**不存变量名**：名字的唯一副本在 `extractors` 里，下面那条 strip 靠
 * `(source, expr)` 反查当前下标去读写它。存一份名字在这里就是第二个源——在「提取变量」
 * 页签改了名字，strip 上还显示旧的。
 */
interface AddedMark {
  key: string;
  source: ExtractSource;
  expr: string;
  /** 右键那一刻这个字段的值。它回答"我点中的是这个吗"，不是"提取器验过了" */
  clicked: string;
}

// 来源是固定标识（body/header/raw…），不含空格，所以第一个空格就是分界：一对 (source, expr) 只对一个 key
const markKey = (source: string, expr: string) => `${source} ${expr}`;
/** source 省略时后端按 body 处理（老数据只有 name/expr），比对时要补齐同一口径。 */
const sameRow = (row: Extractor, source: string, expr: string) =>
  (row.source ?? "body") === source && row.expr === expr;

/** 值转文本：字符串原样，其余按 JSON。用于复制与「点中时的值」。 */
function asText(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === undefined) return "";
  return JSON.stringify(value) ?? String(value);
}

/** 接口调试 Tab：发一次真实请求（不落库、不做断言），查看请求与响应。 */
export function ApiDebugTab({
  method,
  path,
  headerRows,
  paramRows,
  bodyModel,
  projectId,
  extractors,
  setExtractors,
  preScript,
  preLanguage,
}: {
  method: string;
  path: string;
  headerRows: KVRow[];
  paramRows: KVRow[];
  bodyModel: BodyModel;
  projectId: number | null;
  /** 「提取变量」页签里配的那些；调试时一并验证（只验不写，不落库、不进变量表）。 */
  extractors?: Extractor[];
  /** 给了才能右键提取：写的是同一份 state，不是副本（§5.37）。 */
  setExtractors?: Dispatch<SetStateAction<Extractor[]>>;
  /** 「前置条件」页签里**当下**的脚本（不是库里的）。带上就先跑它再发请求，
      跑的是执行期同一个沙箱，它 set_var 的变量参与渲染——否则 `${captcha_code}`
      这类“跑起来才有”的变量在调试里永远未命中。仍不往变量表写值。 */
  preScript?: string | null;
  preLanguage?: string | null;
}) {
  const { data: envs } = useEnvironments(projectId);
  // 默认选第一个环境：不指定时没有 base_url，相对路径拼不出完整地址（口径同执行侧）。
  const [envId, setEnvId] = useDefaultEnv(projectId, envs);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<ApiDebugResult | null>(null);
  const [bodyView, setBodyView] = useState<"tree" | "raw">("tree");
  /** 本次编辑里右键加过的提取器；不含在「提取变量」页签手配的那些 */
  const [added, setAdded] = useState<AddedMark[]>([]);
  const [flash, setFlash] = useState<string | null>(null);
  /** 每次发送 +1：拿它做 JsonTree 的 key，换了响应就重置展开/折叠状态 */
  const [sendSeq, setSendSeq] = useState(0);
  const menu = useContextMenu();

  const list = extractors ?? [];
  const env = (envs ?? []).find((e) => e.id === envId);
  // 发送前的预览：占位符原样显示。渲染只发生在服务端，这里自己替换就等于多一份实现。
  const preview = composeDebugUrl(path, env?.base_url ?? "", paramRows);
  const willRender = hasPlaceholder(
    path,
    ...paramRows.map((r) => r.value),
    ...headerRows.map((r) => r.value),
    serializeBody(bodyModel)
  );

  async function handleRun() {
    if (!path.trim()) {
      toastError("请填写接口路径");
      return;
    }
    setRunning(true);
    setResult(null);
    try {
      const res = await debugApi({
        method,
        path,
        headers: serializeKV(headerRows),
        params: serializeKV(paramRows),
        body: serializeBody(bodyModel),
        env_id: envId,
        // 带上项目才能替换 ${字段名}（后端据此加载项目变量）
        project_id: projectId,
        // 提取器一并送去当场验：调试与执行共用后端同一份实现，取到没取到在这里就能定
        extractors: list.length ? JSON.stringify(list) : null,
        // 前置脚本也送去：后端先跑它再发请求，否则它 set_var 的变量在调试里
        // 永远未命中，“调试通了”也就证明不了“执行能通”。
        pre_script: preScript && preScript.trim() ? preScript : null,
        pre_language: preLanguage ?? null,
      });
      setResult(res);
      setSendSeq((n) => n + 1);
    } catch (e) {
      setResult({
        ok: false,
        status: null,
        headers: {},
        body: null,
        elapsed_ms: 0,
        error: e instanceof Error ? e.message : "未知错误",
      });
    } finally {
      setRunning(false);
    }
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // 非 HTTPS 且非 localhost 时 clipboard 不可用；值本身在界面上可读，手抄即可
    }
  }

  /**
   * 右键加一条提取器。
   *
   * 同 `(source, expr)` 已经有了就**不加第二条**，只把已存在那条闪一下：同一个字段连点
   * 两次会得到两条同名提取器，而变量表是 dict，后一条静默盖掉前一条——界面上两行都像配好了。
   */
  function addExtractor(
    source: ExtractSource,
    expr: string,
    segments: PathSegment[],
    value: unknown
  ) {
    const key = markKey(source, expr);
    setAdded((rows) =>
      rows.some((r) => r.key === key)
        ? rows
        : [...rows, { key, source, expr, clicked: asText(value).slice(0, 500) }]
    );
    setFlash(key);
    window.setTimeout(() => setFlash((cur) => (cur === key ? null : cur)), 1600);
    setExtractors?.((rows) => {
      if (rows.some((r) => sameRow(r, source, expr))) return rows;
      const name = suggestVarName(
        segments,
        rows.map((r) => r.name).filter(Boolean)
      );
      return [...rows, { name, source, expr, scope: "global" }];
    });
  }

  /** 响应体某个节点的右键菜单。 */
  function bodyMenu(node: JsonNodeInfo): ContextMenuItem[] {
    const items: ContextMenuItem[] = [];
    if (node.expr === null) {
      // 键名里单双引号都有：后端方言表达不了。说清楚，别给一条恒失败的表达式
      items.push({
        label: `键名「${node.label}」无法用 JSONPath 表达`,
        onSelect: () => undefined,
        disabled: true,
      });
    } else {
      const expr = node.expr;
      const exists = list.some((r) => sameRow(r, "body", expr));
      items.push({
        label: `${exists ? "已提取" : "提取为变量"} ${expr}`,
        icon: <Variable className="h-3.5 w-3.5" />,
        onSelect: () => addExtractor("body", expr, node.segments, node.value),
      });
      items.push({
        label: "复制 JSONPath",
        icon: <Copy className="h-3.5 w-3.5" />,
        onSelect: () => copy(expr),
      });
    }
    items.push({
      label: "复制值",
      icon: <Copy className="h-3.5 w-3.5" />,
      separatorBefore: true,
      onSelect: () => copy(asText(node.value)),
    });
    return items;
  }

  function renameAt(index: number, name: string) {
    setExtractors?.((rows) => rows.map((r, i) => (i === index ? { ...r, name } : r)));
  }

  function removeMark(mark: AddedMark) {
    setExtractors?.((rows) => rows.filter((r) => !sameRow(r, mark.source, mark.expr)));
    setAdded((rows) => rows.filter((r) => r.key !== mark.key));
  }

  const echo = result?.request;
  // 非空 = 后端拒发了这次请求（占位符未命中）。这时候"请求失败"是错的说法：一个字节都没发出去。
  const refused = (result?.unresolved ?? []).length > 0;
  const extractions = result?.extractions ?? [];
  const hitCount = extractions.filter((row) => row.ok).length;

  // strip 每次渲染都按 (source, expr) 反查当前下标：在「提取变量」页签里删了行，
  // 这里就跟着少一行，不会指着一个已经不存在的下标改名字
  const addedRows: Array<{ mark: AddedMark; index: number; row: Extractor }> = [];
  for (const mark of added) {
    const index = list.findIndex((r) => sameRow(r, mark.source, mark.expr));
    if (index >= 0) addedRows.push({ mark, index, row: list[index] });
  }

  const structured = result?.body !== null && typeof result?.body === "object";
  const rawBody = rawText(result?.body);
  const showTree = structured && bodyView === "tree";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex items-center gap-2">
          <span className="shrink-0 text-small text-muted-foreground">环境</span>
          <Select
            className="w-48"
            value={envId ?? ""}
            onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">无（需完整 URL）</option>
            {(envs ?? []).map((env) => (
              <option key={env.id} value={env.id}>
                {env.name}
              </option>
            ))}
          </Select>
        </div>
        <Button onClick={handleRun} disabled={running || !path.trim()}>
          {running ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              发送中
            </>
          ) : (
            <>
              <Play className="h-4 w-4" />
              发送
            </>
          )}
        </Button>
        <BuiltinsButton projectId={projectId} label="变量/函数" />
      </div>

      {/* 请求地址（发送前）：写的是什么就显示什么 */}
      <div>
        <div className="mb-1.5 flex items-center gap-2 text-small font-medium text-muted-foreground">
          请求地址
          {willRender && (
            <span className="rounded-sm bg-primary/10 px-1.5 py-0.5 text-xs font-normal text-primary">
              含 {"${}"} 占位符，发送时由服务端替换；名字写错会拒发
            </span>
          )}
        </div>
        <div className="flex items-start gap-2 rounded-md border border-border bg-muted/30 px-3 py-2">
          <span className="shrink-0 font-mono text-xs font-medium text-primary">
            {method.toUpperCase()}
          </span>
          <span className="min-w-0 flex-1 break-all font-mono text-xs text-foreground">
            {preview.url || <span className="text-faint-foreground">尚未填写路径</span>}
          </span>
        </div>
        {preview.warning && (
          <div className="mt-1.5 flex items-center gap-1.5 text-xs text-warning">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            {preview.warning}
          </div>
        )}
      </div>

      {result && (
        <div className="space-y-3">
          <div className="flex items-center gap-4 text-small">
            <span
              className={`font-medium ${
                result.ok && result.status && result.status < 400
                  ? "text-success"
                  : "text-destructive"
              }`}
            >
              {result.ok
                ? `状态码: ${result.status}`
                : refused
                  ? "未发送"
                  : "请求失败"}
            </span>
            {!refused && (
              <span className="text-muted-foreground">耗时: {result.elapsed_ms} ms</span>
            )}
          </div>

          {result.error && (
            <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
              {result.error}
            </div>
          )}

          {/* 未命中的占位符单独列出来。报文里已经写了一遍，但那是一整句话；
              照着改的时候要的是"就这几个名字"，所以再给一份可扫读的清单。 */}
          {refused && (
            <div>
              <div className="mb-1.5 text-small font-medium text-muted-foreground">
                未命中的占位符
              </div>
              <div className="flex flex-wrap gap-1.5">
                {result.unresolved!.map((token) => (
                  <code
                    key={token}
                    className="rounded border border-destructive/30 bg-destructive/10 px-1.5 py-0.5 font-mono text-xs text-destructive"
                  >
                    {token}
                  </code>
                ))}
              </div>
            </div>
          )}

          {/* 实际发送（发送后）：服务端渲染后的真实请求。三个分支都给：超时、连不上的时候
              "到底发去哪了"最需要看；拒发的时候它是"本来打算发什么"，替换到哪一步断的一目了然。
              这一块是唯一能证明 ${} 换成了什么的地方。 */}
          {echo && (
            <div>
              <div className="mb-1.5 text-small font-medium text-muted-foreground">
                {refused ? "本来要发送的内容" : "实际发送"}
                <span className="ml-2 text-xs font-normal text-faint-foreground">
                  {refused
                    ? "已拒发；未命中的占位符原样留在下面，其余已替换"
                    : `服务端替换 ${"${}"} 与内置函数之后的真实请求`}
                </span>
              </div>
              <div className="space-y-2 rounded-md border border-border bg-muted/30 p-3">
                <div className="flex items-start gap-2">
                  <span className="shrink-0 font-mono text-xs font-medium text-primary">
                    {echo.method}
                  </span>
                  <span className="min-w-0 flex-1 break-all font-mono text-xs text-foreground">
                    {echo.url}
                  </span>
                </div>
                <EchoTable title="请求参数" rows={echo.params} />
                <EchoTable title="请求头" rows={echo.headers} />
                {echo.body_kind !== "none" && (
                  <div>
                    <div className="mb-0.5 text-xs text-muted-foreground">
                      请求体
                      <span className="ml-1 text-faint-foreground">
                        {BODY_KIND_LABEL[echo.body_kind] ?? echo.body_kind}
                      </span>
                    </div>
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded border border-border bg-card p-2 font-mono text-xs text-foreground">
                      {typeof echo.body === "string"
                        ? echo.body
                        : JSON.stringify(echo.body, null, 2)}
                    </pre>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* 前置脚本回执：调试也跑前置（执行期同一个沙箱），否则它 set_var 的变量在调试里
              永远未命中。「已产出变量」就是 body 里该引的名字——脚本内部的局部变量名**不出
              沙箱**，写 ${u} / ${code} 一定拒发，这块就是回答"到底能引哪些名字"。 */}
          {result.pre && (
            <div data-pre-panel>
              <div className="mb-1.5 text-small font-medium text-muted-foreground">
                前置脚本
                <span className="ml-2 text-xs font-normal text-faint-foreground">
                  {result.pre.skipped ? "已跳过" : result.pre.ok ? "跑通" : "失败"} ·{" "}
                  {result.pre.elapsed_ms}ms
                </span>
              </div>
              <div className="space-y-2 rounded-md border border-border bg-card p-2">
                {result.pre.error && (
                  <div className="text-xs text-destructive">{result.pre.error}</div>
                )}
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-xs text-faint-foreground">已产出变量</span>
                  {result.pre.set_vars.length === 0 ? (
                    <span className="text-xs text-muted-foreground">（这段脚本没有 set_var）</span>
                  ) : (
                    result.pre.set_vars.map((name) => (
                      <code
                        key={name}
                        data-pre-var={name}
                        className="rounded border border-border px-1.5 py-0.5 font-mono text-xs text-foreground"
                      >
                        {"${" + name + "}"}
                      </code>
                    ))
                  )}
                </div>
                {result.pre.output && (
                  <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-words rounded border border-border p-2 font-mono text-xs text-foreground">
                    {result.pre.output}
                  </pre>
                )}
              </div>
            </div>
          )}

          {/* 提取结果：调试**只验不写**——不落库、不进变量表，只回答"这条表达式取到了什么"。
              后端用的是执行器同一份实现（ApiCaseRunner._extract），所以这里取到了就代表
              执行时也取得到；各写一份的话"调试能过"根本证明不了"执行能过"。 */}
          {extractions.length > 0 && (
            <div>
              <div className="mb-1.5 text-small font-medium text-muted-foreground">
                提取结果
                <span className="ml-2 text-xs font-normal text-faint-foreground">
                  {hitCount}/{extractions.length} 命中 · 仅验证，不写入变量
                </span>
              </div>
              <div className="overflow-hidden rounded-md border border-border bg-card">
                {extractions.map((row, i) => (
                  <div
                    key={`${row.name}-${i}`}
                    data-extraction-row
                    data-name={row.name}
                    data-ok={row.ok ? "1" : "0"}
                    className="flex items-start gap-2 border-b border-border px-2 py-1.5 text-xs last:border-b-0"
                  >
                    <span className="w-32 shrink-0 break-all font-mono text-foreground">
                      {row.name || <span className="text-faint-foreground">未填变量名</span>}
                    </span>
                    <span className="w-24 shrink-0 text-muted-foreground">
                      {SOURCE_LABEL.get(row.source) ?? row.source}
                    </span>
                    <span className="w-40 shrink-0 break-all font-mono text-muted-foreground">
                      {row.expr || "—"}
                    </span>
                    <span
                      className={`min-w-0 flex-1 break-all font-mono ${
                        row.ok ? "text-success" : "text-destructive"
                      }`}
                    >
                      {row.ok
                        ? typeof row.value === "string"
                          ? row.value
                          : JSON.stringify(row.value)
                        : row.error}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 右键刚加的那几条：就地改名/撤销。**保存接口后才生效**——提取器落库在
              「保存」按钮上，不写这句会有人以为右键即持久化。 */}
          {addedRows.length > 0 && (
            <div data-extract-strip>
              <div className="mb-1.5 text-small font-medium text-muted-foreground">
                已加入「提取变量」
                <span className="ml-2 text-xs font-normal text-faint-foreground">
                  保存接口后生效 · 名字可改，撤销点 ×
                </span>
              </div>
              <div className="overflow-hidden rounded-md border border-primary/30 bg-primary/5">
                {addedRows.map(({ mark, index, row }) => (
                  <div
                    key={mark.key}
                    data-extract-row
                    data-expr={mark.expr}
                    data-source={mark.source}
                    className={cn(
                      "flex flex-wrap items-center gap-2 border-b border-border px-2 py-1.5 text-xs last:border-b-0 transition-colors",
                      flash === mark.key && "bg-primary/15"
                    )}
                  >
                    <Input
                      data-extract-name
                      className="h-7 w-36 font-mono text-xs"
                      value={row.name}
                      onChange={(e) => renameAt(index, e.target.value)}
                      placeholder="变量名"
                      aria-label="变量名"
                    />
                    <span className="shrink-0 text-faint-foreground">←</span>
                    <span className="shrink-0 text-muted-foreground">
                      {SOURCE_LABEL.get(mark.source) ?? mark.source}
                    </span>
                    <code className="min-w-0 break-all font-mono text-primary">
                      {mark.expr || "整段"}
                    </code>
                    <span className="min-w-0 flex-1 truncate font-mono text-faint-foreground">
                      点中时的值 {mark.clicked || "（空）"}
                    </span>
                    <button
                      type="button"
                      data-extract-remove
                      onClick={() => removeMark(mark)}
                      title="撤销这一条"
                      aria-label={`撤销 ${row.name || mark.expr}`}
                      className="shrink-0 rounded p-0.5 text-faint-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
                    >
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {result.ok && (
            <>
              <div>
                <div className="mb-1.5 flex items-center gap-2 text-small font-medium text-muted-foreground">
                  响应头
                  {setExtractors && (
                    <span className="text-xs font-normal text-faint-foreground">
                      右键某一行可提取为变量
                    </span>
                  )}
                </div>
                <div className="max-h-32 overflow-auto rounded-md border border-border bg-muted/30 p-2 font-mono text-xs">
                  {Object.keys(result.headers).length === 0 ? (
                    <span className="text-faint-foreground">无</span>
                  ) : (
                    Object.entries(result.headers).map(([k, v]) => (
                      <div
                        key={k}
                        data-header-row
                        data-header={k.toLowerCase()}
                        className="rounded px-1 text-foreground hover:bg-muted/60"
                        onContextMenu={menu.open([
                          {
                            label: `提取为变量（响应头 ${k}）`,
                            icon: <Variable className="h-3.5 w-3.5" />,
                            onSelect: () => addExtractor("header", k, [k], v),
                          },
                          {
                            label: "复制值",
                            icon: <Copy className="h-3.5 w-3.5" />,
                            onSelect: () => copy(v),
                          },
                        ])}
                      >
                        <span className="text-muted-foreground">{k}:</span> {v}
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div>
                <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-small font-medium text-muted-foreground">
                    响应体
                    {setExtractors && (
                      <span className="text-xs font-normal text-faint-foreground">
                        {showTree
                          ? "右键字段可提取为变量（表达式按后端方言生成，不用手打）"
                          : "右键可整段提取为变量"}
                      </span>
                    )}
                  </div>
                  {/* 原文视图保留：换成树会顺手拿掉"选中一段文字复制"的能力，那算回退。
                      响应不是 JSON 时没有树可给，这排按钮也就不出现。 */}
                  {structured && (
                    <div className="flex overflow-hidden rounded-md border border-border">
                      <button
                        type="button"
                        data-body-view="tree"
                        onClick={() => setBodyView("tree")}
                        className={cn(
                          "flex items-center gap-1 px-2.5 py-1 text-caption transition-colors",
                          bodyView === "tree"
                            ? "bg-muted text-foreground"
                            : "text-muted-foreground hover:bg-muted/60"
                        )}
                      >
                        <ListTree className="h-3.5 w-3.5" /> 树
                      </button>
                      <button
                        type="button"
                        data-body-view="raw"
                        onClick={() => setBodyView("raw")}
                        className={cn(
                          "flex items-center gap-1 px-2.5 py-1 text-caption transition-colors",
                          bodyView === "raw"
                            ? "bg-muted text-foreground"
                            : "text-muted-foreground hover:bg-muted/60"
                        )}
                      >
                        <FileText className="h-3.5 w-3.5" /> 原文
                      </button>
                    </div>
                  )}
                </div>
                <div className="max-h-80 overflow-auto rounded-md border border-border bg-muted/30 p-3 font-mono text-xs">
                  {showTree ? (
                    <JsonTree
                      key={sendSeq}
                      data={result.body}
                      onNodeContextMenu={
                        setExtractors
                          ? (node, event) => menu.open(bodyMenu(node))(event)
                          : undefined
                      }
                    />
                  ) : (
                    <pre
                      data-response-raw
                      className="whitespace-pre-wrap break-words text-foreground"
                      onContextMenu={
                        setExtractors
                          ? menu.open([
                              {
                                label: "提取整段原文为变量",
                                icon: <Variable className="h-3.5 w-3.5" />,
                                onSelect: () =>
                                  addExtractor("raw", "", ["raw_body"], rawBody),
                              },
                              {
                                label: "复制原文",
                                icon: <Copy className="h-3.5 w-3.5" />,
                                onSelect: () => copy(rawBody),
                              },
                            ])
                          : undefined
                      }
                    >
                      {rawBody}
                    </pre>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      )}

      <ContextMenu state={menu.state} onClose={menu.close} />
    </div>
  );
}

const BODY_KIND_LABEL: Record<string, string> = {
  json: "JSON",
  data: "表单",
  content: "原始文本",
};

/** 响应体的原文形态：对象按缩进 JSON，其余按字符串。 */
function rawText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}

/** 回声里的 KV 表。空集合显示「无」而不是整块消失——"到底带没带参数"本身就是要看的信息。 */
function EchoTable({ title, rows }: { title: string; rows: Record<string, string> }) {
  const entries = Object.entries(rows ?? {});
  return (
    <div>
      <div className="mb-0.5 text-xs text-muted-foreground">{title}</div>
      {entries.length === 0 ? (
        <div className="font-mono text-xs text-faint-foreground">无</div>
      ) : (
        <div className="overflow-hidden rounded border border-border bg-card">
          {entries.map(([k, v]) => (
            <div
              key={k}
              className="flex items-start gap-2 border-b border-border px-2 py-1 font-mono text-xs last:border-b-0"
            >
              <span className="w-40 shrink-0 break-all text-muted-foreground">{k}</span>
              <span className="min-w-0 flex-1 break-all text-foreground">{v}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
