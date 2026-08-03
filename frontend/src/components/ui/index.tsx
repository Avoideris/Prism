"use client";

import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";

// 右键菜单原语单独成文件（用到 portal / 视口夹紧 / 键盘导航），此处统一出口
export {
  ContextMenu,
  useContextMenu,
  type ContextMenuItem,
  type ContextMenuState,
} from "./ContextMenu";

/* ============================================================
   UI 原语 —— Minimal 极简留白 / token 驱动
   原则：发丝分层取代厚边框阴影；主色隐身；数字即视觉。
   ============================================================ */

/** 页面标题栏：eyebrow 章节编号 + display/title 级标题 + 描述 + 右侧操作区。入口段更大气口。 */
export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
  size = "title",
}: {
  title: string;
  description?: string;
  actions?: React.ReactNode;
  eyebrow?: string;
  size?: "title" | "display";
}) {
  return (
    <div className="mb-10 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div className="space-y-2">
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h1
          className={cn(
            "tracking-tight text-foreground",
            size === "display" ? "text-display" : "text-title"
          )}
        >
          {title}
        </h1>
        {description && (
          <p className="text-small text-muted-foreground">{description}</p>
        )}
      </div>
      {/* 换行发生在按钮之间，而不是按钮内部（长描述挤压时不再把「新增接口」折成两行） */}
      {actions && (
        <div className="flex flex-wrap items-center gap-2.5 sm:justify-end">{actions}</div>
      )}
    </div>
  );
}

/** 通用按钮 —— 墨色主按钮 / 描边次按钮 / 幽灵按钮。默认主按钮。 */
export function Button({
  children,
  variant = "primary",
  size = "md",
  className,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "default" | "danger" | "ghost";
  size?: "sm" | "md";
}) {
  const variants = {
    primary: "bg-primary text-primary-foreground hover:bg-primary/90",
    default: "border border-border bg-transparent text-foreground hover:bg-muted",
    danger: "bg-destructive text-destructive-foreground hover:bg-destructive/90",
    ghost: "text-muted-foreground hover:bg-muted hover:text-foreground",
  };
  const sizes = {
    sm: "h-7 px-2.5 text-small gap-1",
    md: "h-9 px-3.5 text-body gap-1.5",
  };
  // 按钮文案不参与换行：窄容器下整体收缩，不把「新增接口」折成两行

  return (
    <button
      className={cn(
        "inline-flex shrink-0 items-center justify-center whitespace-nowrap rounded-md font-medium transition-colors disabled:pointer-events-none disabled:opacity-40",
        variants[variant],
        sizes[size],
        className
      )}
      {...props}
    >
      {children}
    </button>
  );
}

/** 数字即视觉 —— 编辑式指标原语：大数字 + caption 标签 + delta。无卡片背景。
 * dominant=true 仅用于全站唯一主指标(dashboard 通过率),value 染朱砂(收敛后仅此处保留朱砂)。
 * delta 一律墨色克制:上升 foreground、下跌 muted-foreground,不再用红/绿默认。 */
export function Stat({
  value,
  label,
  delta,
  hint,
  loading,
  dominant = false,
  size = "display",
}: {
  value: React.ReactNode;
  label: string;
  delta?: number;
  hint?: string;
  loading?: boolean;
  dominant?: boolean;
  size?: "display" | "title";
}) {
  const up = (delta ?? 0) >= 0;
  return (
    <div className="flex flex-col gap-2">
      <span className="text-caption font-medium uppercase tracking-[0.16em] text-muted-foreground">
        {label}
      </span>
      <span
        data-stat
        className={cn(
          "tnum text-foreground font-semibold",
          size === "display" ? "text-display" : "text-title",
          dominant && "text-vermilion"
        )}
      >
        {loading ? <span className="text-foreground/30">—</span> : value}
      </span>
      <span className="flex items-center gap-2 text-small">
        {delta !== undefined && (
          <span
            className={cn(
              "tnum font-medium",
              up ? "text-foreground" : "text-muted-foreground"
            )}
          >
            {up ? "↑" : "↓"} {Math.abs(delta)}%
          </span>
        )}
        {hint && <span className="text-muted-foreground">{hint}</span>}
      </span>
    </div>
  );
}

/** 章节标 —— 发丝开段 + 可选朱砂编号 + h2 + 右侧 action。结构即信息:多数 Card 包裹可被取代。 */
export function SectionLabel({
  index,
  title,
  action,
}: {
  index?: string;
  title: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="border-t border-border pt-4">
      <div className="flex items-baseline justify-between gap-4">
        <div className="flex items-baseline gap-3">
          {index && <span className="eyebrow shrink-0">{index}</span>}
          <h2 className="text-h2 tracking-tight text-foreground">{title}</h2>
        </div>
        {action && <div className="flex shrink-0 items-center gap-2.5">{action}</div>}
      </div>
    </div>
  );
}

/** 卡片容器 —— 发丝边框、无阴影、token 底色。 */
export function Card({
  children,
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-surface="panel"
      className={cn(
        "rounded-lg border border-border bg-card text-card-foreground",
        className
      )}
      {...props}
    >
      {children}
    </div>
  );
}

/** 区块分隔 —— 无背景、仅上下发丝线，用于 Minimal 的 section 切分。 */
export function DividerBlock({ children }: { children: React.ReactNode }) {
  return (
    <div className="border-y border-border">
      <div className="py-6">{children}</div>
    </div>
  );
}

/** 状态徽章 —— 运行中走朱砂生命色(live 点保留),失败走 destructive 语义红,通过走 success,待执行 muted。底色降至极淡 tint。 */
export function StatusBadge({ status }: { status: string }) {
  const map: Record<string, string> = {
    passed: "bg-success/10 text-success",
    通过: "bg-success/10 text-success",
    failed: "bg-destructive/10 text-destructive",
    失败: "bg-destructive/10 text-destructive",
    running: "bg-vermilion/10 text-vermilion",
    运行中: "bg-vermilion/10 text-vermilion",
    pending: "bg-muted text-muted-foreground",
    待执行: "bg-muted text-muted-foreground",
  };
  const live = status === "running" || status === "运行中";
  return (
    <span
      className={cn(
        "inline-flex items-center rounded px-1.5 py-0.5 text-small font-medium",
        map[status] ?? "bg-muted text-muted-foreground"
      )}
    >
      {live && (
        <span className="mr-1 h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-vermilion" />
      )}
      {status}
    </span>
  );
}

/** HTTP 方法徽章。 */
export function MethodBadge({ method }: { method: string }) {
  const map: Record<string, string> = {
    GET: "text-success",
    POST: "text-accent",
    PUT: "text-warning",
    DELETE: "text-destructive",
    PATCH: "text-foreground",
  };
  return (
    <span
      className={cn(
        "inline-flex min-w-[52px] justify-center rounded border border-border px-1.5 py-0.5 text-small font-semibold tracking-wide",
        map[method.toUpperCase()] ?? "text-muted-foreground"
      )}
    >
      {method.toUpperCase()}
    </span>
  );
}

/** 空状态 —— 给方向不卖惨。 */
export function EmptyState({
  title = "暂无数据",
  action,
}: {
  title?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-border/70 py-20 text-center">
      <p className="mb-4 text-small text-muted-foreground">{title}</p>
      {action}
    </div>
  );
}

/* —— 表单控件 —— */

export function Input({
  className,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        "h-9 rounded-md border border-input bg-card px-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20",
        className
      )}
      {...props}
    />
  );
}

export function Textarea({
  className,
  ...props
}: React.TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={cn(
        "rounded-md border border-input bg-card px-3 py-2 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20",
        className
      )}
      {...props}
    />
  );
}

export function Select({
  className,
  children,
  ...props
}: React.SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cn(
        "h-9 rounded-md border border-input bg-card px-2.5 text-body text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20",
        className
      )}
      {...props}
    >
      {children}
    </select>
  );
}

/** 搜索输入框（带图标）。 */
export function SearchInput({
  placeholder = "搜索",
  className,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div className={cn("relative", className)}>
      <SearchIcon className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
      <input
        type="text"
        placeholder={placeholder}
        className="h-9 w-64 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
        {...props}
      />
    </div>
  );
}

/* —— 表格 —— hairline 行分隔、窄屏横移；表头克制列名(去大写)、行距通透 —— */

export interface Column<T> {
  key: string;
  title: string;
  width?: string;
  render?: (row: T) => React.ReactNode;
}

export function Table<T extends { id: number | string }>({
  columns,
  data,
  empty = "暂无数据",
  onRowContextMenu,
}: {
  columns: Column<T>[];
  data: T[];
  empty?: string;
  /** 行右键：配合 useContextMenu 做就地增删改 */
  onRowContextMenu?: (row: T, e: React.MouseEvent) => void;
}) {
  return (
    <div data-surface="data" className="overflow-x-auto rounded-lg border border-border bg-card">
      <table className="w-full text-body">
        <thead>
          <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
            {columns.map((c) => (
              <th key={c.key} className="px-5 py-3.5" style={{ width: c.width }}>
                {c.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.length === 0 ? (
            <tr>
              <td colSpan={columns.length} className="px-5 py-16 text-center text-small text-muted-foreground">
                {empty}
              </td>
            </tr>
          ) : (
            data.map((row) => (
              <tr
                key={row.id}
                onContextMenu={
                  onRowContextMenu ? (e) => onRowContextMenu(row, e) : undefined
                }
                className="border-b border-border transition-colors last:border-0 hover:bg-muted/50"
              >
                {columns.map((c) => (
                  <td key={c.key} className="px-5 py-3.5 text-foreground">
                    {c.render ? c.render(row) : (row as Record<string, unknown>)[c.key] as React.ReactNode}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

/* —— 模态框 —— */

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  width = "max-w-lg",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  width?: string;
}) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  useEffect(() => {
    if (!open) return;
    const onEsc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onEsc);
    return () => document.removeEventListener("keydown", onEsc);
  }, [open, onClose]);

  if (!open || !mounted) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4">
      <div
        className="absolute inset-0 bg-foreground/30 backdrop-blur-sm"
        onClick={onClose}
      />
      <div
        data-surface="overlay"
        className={cn(
          "relative z-10 w-full rounded-t-lg border border-border bg-popover p-0 text-popover-foreground shadow sm:rounded-lg",
          width
        )}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <h3 className="text-h2 tracking-tight">{title}</h3>
          <button
            onClick={onClose}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="关闭"
          >
            ✕
          </button>
        </div>
        <div className="px-5 py-4">{children}</div>
        {footer && (
          <div className="flex justify-end gap-2.5 border-t border-border px-5 py-4">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

/** 标签页 —— 极细下划线指示。 */
export function Tabs({
  tabs,
  active,
  onChange,
}: {
  tabs: { key: string; label: string }[];
  active: string;
  onChange: (key: string) => void;
}) {
  return (
    <div className="flex gap-6 border-b border-border">
      {tabs.map((t) => (
        <button
          key={t.key}
          onClick={() => onChange(t.key)}
          className={cn(
            "relative py-2.5 text-body transition-colors",
            active === t.key
              ? "text-foreground"
              : "text-muted-foreground hover:text-foreground"
          )}
        >
          {t.label}
          {active === t.key && (
            <span className="absolute inset-x-0 -bottom-px h-px bg-foreground" />
          )}
        </button>
      ))}
    </div>
  );
}

/* —— 内部图标 —— */
function SearchIcon({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="11" cy="11" r="8" />
      <path d="m21 21-4.3-4.3" />
    </svg>
  );
}
