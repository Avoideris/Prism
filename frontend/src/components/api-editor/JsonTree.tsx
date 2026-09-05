"use client";

import { useState } from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { jsonPathOf, type PathSegment } from "./jsonpath";

/**
 * 可右键的 JSON 树：调试页响应体的字段落点（§5.37）。
 *
 * 响应体原先是一整块 `<pre>{JSON.stringify(body,null,2)}</pre>`——好读，但**没有一个
 * 能点的东西**。于是「提取变量」里的 `$.data.access_token` 只能照着响应一个字一个字打，
 * 打错的唯一症状是下次发送时「响应体里取不到 …」，而人当时明明看着那个值。
 *
 * 每一行都带 `data-jsonpath`：既是右键菜单的数据源，也让取证脚本能直接读到
 * "界面为这个字段生成的表达式"，不用去猜。表达式由 {@link jsonPathOf} 按后端方言生成。
 *
 * 刻意做成"资源管理器"而不是逐字符还原 JSON（不画收尾的 `}`）：一行 = 一条路径，
 * 右键落点与断言点因此都是一一对应的。要看原文有「原文」视图，那边保留了整段可选中复制。
 */

/** 右键点中的节点。`expr` 为 null = 这个键名在后端方言里表达不了（调用方应置灰）。 */
export interface JsonNodeInfo {
  segments: PathSegment[];
  expr: string | null;
  value: unknown;
  /** 末段键名/下标的显示文本，用于菜单与提示文案 */
  label: string;
}

/** 单个容器一次渲染的子项上限。超出的部分显式写出条数，不静默截断。 */
const CHUNK = 200;
/** 默认展开到第几层：`{code,msg,data:{…}}` 这种一屏就能看见要提的字段。 */
const DEFAULT_OPEN_DEPTH = 2;
/** 标量的显示上限；全文进 title。 */
const VALUE_MAX = 240;

export function JsonTree({
  data,
  onNodeContextMenu,
  className,
}: {
  data: unknown;
  onNodeContextMenu?: (node: JsonNodeInfo, event: React.MouseEvent) => void;
  className?: string;
}) {
  return (
    <div data-json-tree className={cn("py-1 font-mono text-xs leading-5", className)}>
      <JsonNode
        value={data}
        segments={[]}
        label="$"
        depth={0}
        onNodeContextMenu={onNodeContextMenu}
      />
    </div>
  );
}

interface Entry {
  seg: PathSegment;
  label: string;
  value: unknown;
}

function childEntries(value: unknown): Entry[] {
  if (Array.isArray(value)) {
    return value.map((v, i) => ({ seg: i, label: `[${i}]`, value: v }));
  }
  return Object.entries(value as Record<string, unknown>).map(([k, v]) => ({
    seg: k,
    label: k,
    value: v,
  }));
}

function isContainer(value: unknown): boolean {
  return typeof value === "object" && value !== null;
}

function JsonNode({
  value,
  segments,
  label,
  depth,
  onNodeContextMenu,
}: {
  value: unknown;
  segments: PathSegment[];
  label: string;
  depth: number;
  onNodeContextMenu?: (node: JsonNodeInfo, event: React.MouseEvent) => void;
}) {
  const container = isContainer(value);
  const entries = container ? childEntries(value) : [];
  const [open, setOpen] = useState(depth < DEFAULT_OPEN_DEPTH);
  const [shown, setShown] = useState(CHUNK);
  const expr = jsonPathOf(segments);
  const rest = entries.length - shown;

  return (
    <>
      <div
        data-json-row
        data-jsonpath={expr ?? ""}
        title={expr ? `${expr}　右键可提取为变量` : "这个键名无法用 JSONPath 表达"}
        onContextMenu={(event) => onNodeContextMenu?.({ segments, expr, value, label }, event)}
        className="flex items-start gap-1.5 rounded px-2 hover:bg-muted/60"
        style={{ paddingLeft: 8 + depth * 14 }}
      >
        {container && entries.length > 0 ? (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-label={open ? "折叠" : "展开"}
            className="mt-0.5 shrink-0 text-faint-foreground hover:text-foreground"
          >
            <ChevronRight
              className={cn("h-3 w-3 transition-transform", open && "rotate-90")}
            />
          </button>
        ) : (
          <span className="w-3 shrink-0" />
        )}
        <span className="shrink-0 break-all text-muted-foreground">{label}</span>
        {container ? (
          <span className="shrink-0 text-faint-foreground">
            {Array.isArray(value)
              ? entries.length === 0
                ? "[]"
                : `[${entries.length}]`
              : entries.length === 0
                ? "{}"
                : `{${entries.length}}`}
          </span>
        ) : (
          <>
            <span className="shrink-0 text-faint-foreground">:</span>
            <Scalar value={value} />
          </>
        )}
      </div>

      {container &&
        open &&
        entries.slice(0, shown).map((entry) => (
          <JsonNode
            key={entry.label}
            value={entry.value}
            segments={[...segments, entry.seg]}
            label={entry.label}
            depth={depth + 1}
            onNodeContextMenu={onNodeContextMenu}
          />
        ))}

      {container && open && rest > 0 && (
        // 条数写出来：静默截断会让人以为"响应就这么多"，然后去查被测系统为什么少返回了
        <button
          type="button"
          onClick={() => setShown((n) => n + CHUNK)}
          className="text-caption text-primary hover:underline"
          style={{ paddingLeft: 8 + (depth + 1) * 14 + 18 }}
        >
          还有 {rest} 项 · 点此再显示 {Math.min(rest, CHUNK)} 条
        </button>
      )}
    </>
  );
}

/** 标量值。字符串带引号显示——`"7"` 和 `7` 提出来是两种东西。 */
function Scalar({ value }: { value: unknown }) {
  if (typeof value === "string") {
    const cut = value.length > VALUE_MAX;
    return (
      <span className="min-w-0 break-all text-foreground" title={cut ? value : undefined}>
        &quot;{cut ? `${value.slice(0, VALUE_MAX)}…` : value}&quot;
      </span>
    );
  }
  if (value === null || value === undefined) {
    return <span className="text-faint-foreground">null</span>;
  }
  return <span className="break-all text-primary">{String(value)}</span>;
}
