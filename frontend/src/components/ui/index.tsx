"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Search as SearchIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { BulkCheckbox, type useBulkSelection } from "./BulkActions";

// 右键菜单原语见 ./ContextMenu，此处统一出口
export {
  ContextMenu,
  useContextMenu,
  type ContextMenuItem,
  type ContextMenuState,
} from "./ContextMenu";

/* UI 原语 —— token 驱动的极简控件。 */

/** 页面标题栏：AntD Pro 页头 —— 标题 + 描述 + 右侧操作区。间距收敛。 */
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
    <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="space-y-1">
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h1
          className={cn(
            "text-foreground",
            size === "display" ? "text-display" : "text-headline"
          )}
        >
          {title}
        </h1>
        {description && (
          <p className="text-body text-muted-foreground">{description}</p>
        )}
      </div>
      {/* 换行发生在按钮之间，不折断按钮内文案 */}
      {actions && (
        <div className="flex flex-wrap items-center gap-2 sm:justify-end">{actions}</div>
      )}
    </div>
  );
}

/** 通用按钮 —— AntD 主按钮(实心蓝) / 默认描边 / 危险 / 文字按钮。默认主按钮。 */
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
    primary:
      "bg-primary text-primary-foreground shadow-e1 hover:bg-primary/85 active:bg-primary",
    default: "border border-input bg-card text-foreground hover:border-primary hover:text-primary",
    danger: "bg-destructive text-destructive-foreground hover:bg-destructive/85",
    ghost: "text-primary hover:bg-primary/8",
  };
  const sizes = {
    sm: "h-7 px-2.5 text-small gap-1 rounded-md",
    md: "h-8 px-4 text-body gap-1.5 rounded-sm",
  };

  return (
    <button
      data-ui-control="button"
      className={cn(
        "inline-flex shrink-0 items-center justify-center whitespace-nowrap font-normal transition-[color,background-color,border-color,box-shadow] disabled:pointer-events-none disabled:opacity-40",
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

/** 连体按钮 —— 首尾外圆角、中间直角、段间 1px 分隔线。 */
export function ButtonGroup<T extends string | number>({
  options,
  value,
  onChange,
  size = "md",
  className,
}: {
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
  size?: "sm" | "md";
  className?: string;
}) {
  const h = size === "sm" ? "h-7" : "h-8";
  const pad = size === "sm" ? "px-2.5 text-small" : "px-3.5 text-body";
  return (
    <div className={cn("inline-flex", className)}>
      {options.map((o, i) => {
        const first = i === 0;
        const last = i === options.length - 1;
        const active = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            onClick={() => onChange(o.value)}
            aria-pressed={active}
            className={cn(
              "border border-input bg-card font-normal whitespace-nowrap transition-[color,background-color,border-color]",
              h,
              pad,
              active
                ? "border-primary bg-primary text-primary-foreground hover:bg-primary/90"
                : "text-muted-foreground hover:border-primary hover:text-primary",
              first ? "rounded-l-md" : "-ml-px",
              last ? "rounded-r-md" : "rounded-none"
            )}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

/** 章节标 —— 发丝开段 + 可选编号 + h2 + 右侧 action。 */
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
    <div className="border-b border-border pb-3">
      <div className="flex items-center justify-between gap-4">
        <div className="flex items-baseline gap-2.5">
          {index && <span className="eyebrow shrink-0">{index}</span>}
          <h2 className="text-h3 text-foreground">{title}</h2>
        </div>
        {action && <div className="flex shrink-0 items-center gap-2">{action}</div>}
      </div>
    </div>
  );
}

/** 卡片容器 —— 8px 圆角 + 1px 边框。lift：hover 抬到 e3，只动阴影不动 transform。 */
export function Card({
  children,
  className,
  lift = false,
  ...props
}: React.HTMLAttributes<HTMLDivElement> & { lift?: boolean }) {
  return (
    <div
      data-surface="panel"
      data-lift={lift ? "" : undefined}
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

/** 状态 → 中文，全站唯一来源。`?? status` 把未知值原样透出，便于补键。 */
export const STATUS_LABELS: Record<string, string> = {
  passed: "通过",
  installed: "已安装",
  completed: "已完成",
  failed: "失败",
  // 执行状态枚举：pending/queued/running/passed/failed/error（后端 core/exec_vocab.py）
  error: "错误",
  running: "运行中",
  processing: "处理中",
  queued: "排队中",
  pending: "待完成",
  idle: "未启用",
  // 施压机状态（perf_agents.status）：三态讲的是「这台还能不能干活」，与执行状态同表不同轴。
  online: "在线",
  busy: "在跑",
  offline: "掉线",
};

/** 取状态中文文案；各处一律走这个。 */
export function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

/** 状态徽章 —— 药丸 + 状态色圆点；running 圆点脉冲，其余静止。 */
export function StatusBadge({ status }: { status: string }) {
  const map: Record<string, string> = {
    passed: "bg-success/8 text-success",
    通过: "bg-success/8 text-success",
    installed: "bg-success/8 text-success",
    已安装: "bg-success/8 text-success",
    completed: "bg-success/8 text-success",
    已完成: "bg-success/8 text-success",
    failed: "bg-destructive/8 text-destructive",
    失败: "bg-destructive/8 text-destructive",
    // error = 跑挂了（非断言失败），与 failed 分色
    error: "bg-warning/8 text-warning",
    错误: "bg-warning/8 text-warning",
    running: "bg-vermilion/8 text-vermilion",
    运行中: "bg-vermilion/8 text-vermilion",
    processing: "bg-vermilion/8 text-vermilion",
    处理中: "bg-vermilion/8 text-vermilion",
    // queued=已入队待认领；pending=建了行但没进队列。用 accent 区分两种"没跑"。
    queued: "bg-accent/8 text-foreground",
    排队中: "bg-accent/8 text-foreground",
    pending: "bg-muted text-muted-foreground",
    待执行: "bg-muted text-muted-foreground",
    待完成: "bg-muted text-muted-foreground",
    idle: "bg-muted text-muted-foreground",
    // 在线=健康、可被派活（绿）；在跑=正在施压（朱红，与 running 同档）；掉线=失联（红）。
    online: "bg-success/8 text-success",
    busy: "bg-vermilion/8 text-vermilion",
    offline: "bg-destructive/8 text-destructive",
    未启用: "bg-muted text-muted-foreground",
  };
  const dot: Record<string, string> = {
    passed: "bg-success",
    通过: "bg-success",
    installed: "bg-success",
    已安装: "bg-success",
    completed: "bg-success",
    已完成: "bg-success",
    failed: "bg-destructive",
    失败: "bg-destructive",
    error: "bg-warning",
    错误: "bg-warning",
    running: "bg-vermilion",
    运行中: "bg-vermilion",
    processing: "bg-vermilion",
    处理中: "bg-vermilion",
    queued: "bg-accent",
    排队中: "bg-accent",
    pending: "bg-muted-foreground/50",
    待执行: "bg-muted-foreground/50",
    待完成: "bg-muted-foreground/50",
    idle: "bg-muted-foreground/50",
    online: "bg-success",
    busy: "bg-vermilion",
    offline: "bg-destructive",
    未启用: "bg-muted-foreground/50",
  };
  // queued 不进 live：脉冲表示"正在动"，排队中是"等着被认领"，两者要能分辨。
  // busy（施压机正在打流）也属于「正在动」，所以一并进 live。
  const live = status === "running" || status === "运行中" || status === "processing" || status === "处理中" || status === "busy";
  return (
    <span
      className={cn(
        // whitespace-nowrap 必须有：否则窄列里标签会逐字竖排
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2.5 py-0.5 text-small font-medium",
        map[status] ?? "bg-muted text-muted-foreground"
      )}
    >
      <span
        className={cn(
          "h-1.5 w-1.5 shrink-0 rounded-full",
          dot[status] ?? "bg-muted-foreground/50",
          live && "animate-pulse"
        )}
      />
      {STATUS_LABELS[status] ?? status}
    </span>
  );
}

/** HTTP 方法徽章。 */
export function MethodBadge({ method }: { method: string }) {
  const map: Record<string, string> = {
    GET: "text-success",
    POST: "text-foreground",
    PUT: "text-warning",
    DELETE: "text-destructive",
    PATCH: "text-foreground",
  };
  return (
    <span
      data-ui-control="badge"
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

/**
 * 表单字段容器：标签 + 必填星号 + 子控件 + 错误提示。
 * error 传字符串显示该文案；传 true 显示默认「该项为必填项」。
 */
export function Field({
  label,
  required = false,
  error,
  children,
  className,
  htmlFor,
}: {
  label: string;
  required?: boolean;
  /** string = 显示该提示；true = 显示默认提示；falsy = 无错误 */
  error?: string | boolean;
  children: React.ReactNode;
  className?: string;
  htmlFor?: string;
}) {
  const message = error === true ? "该项为必填项" : error || "";
  return (
    <div className={className}>
      <label
        htmlFor={htmlFor}
        className="mb-1.5 flex items-center gap-1 text-small text-muted-foreground"
      >
        {label}
        {required && <span className="text-destructive">*</span>}
      </label>
      {children}
      {message && (
        <p role="alert" className="mt-1 text-caption text-destructive">
          {message}
        </p>
      )}
    </div>
  );
}

/** 错误态红边——Input/Textarea/Select 共用。 */
export function errorBorder(hasError: boolean | undefined): string {
  return hasError ? "border-destructive focus:border-destructive focus:ring-destructive/15" : "";
}

export function Input({
  className,
  error,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement> & { error?: boolean }) {
  return (
    <input
      data-ui-control="field"
      className={cn(
        "h-8 rounded-md border border-input bg-card px-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/15",
        errorBorder(error),
        className
      )}
      {...props}
    />
  );
}

export function Textarea({
  className,
  error,
  ...props
}: React.TextareaHTMLAttributes<HTMLTextAreaElement> & { error?: boolean }) {
  return (
    <textarea
      data-ui-control="field"
      className={cn(
        "rounded-md border border-input bg-card px-3 py-2 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/15",
        errorBorder(error),
        className
      )}
      {...props}
    />
  );
}

export function Select({
  className,
  error,
  children,
  ...props
}: React.SelectHTMLAttributes<HTMLSelectElement> & { error?: boolean }) {
  return (
    <select
      data-ui-control="field"
      className={cn(
        "h-8 rounded-md border border-input bg-card px-2.5 text-body text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/15",
        errorBorder(error),
        className
      )}
      {...props}
    >
      {children}
    </select>
  );
}

/** 搜索输入框（带图标）—— AntD 直角小圆角，聚焦时向右生长一档。 */
export function SearchInput({
  placeholder = "搜索",
  className,
  grow = false,
  ...props
}: React.InputHTMLAttributes<HTMLInputElement> & { grow?: boolean }) {
  return (
    <div
      className={cn(
        // 盒子尺寸挂在外层：className 传给这个 div，尺寸类写这里才生效。
        "relative h-8",
        // grow：占满容器，与聚焦展宽互斥（全宽下展宽反而会缩小）。
        grow ? "w-full" : "w-64 transition-[width] duration-200 focus-within:w-72",
        className,
      )}
    >
      <SearchIcon className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
      <input
        type="text"
        placeholder={placeholder}
        className="h-full w-full rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors duration-200 placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/15"
        {...props}
      />
    </div>
  );
}

/** 分段控件 —— 方角滑块，2~4 个互斥项首选。滑块用 left/width 动画避开 transform。 */
export function Segmented<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
}) {
  const index = Math.max(
    0,
    options.findIndex((o) => o.value === value)
  );
  const pct = 100 / options.length;
  return (
    <div
      role="tablist"
      data-ui-control="segmented"
      className={cn(
        "relative inline-flex h-8 items-center rounded-md border border-input bg-muted p-0.5",
        className
      )}
    >
      <span
        aria-hidden
        className="pointer-events-none absolute inset-y-0.5 rounded-sm bg-card shadow-e1 transition-[left] duration-200 ease-out"
        style={{ left: `calc(${index * pct}% + 2px)`, width: `calc(${pct}% - 4px)` }}
      />
      {options.map((o) => (
        <button
          key={o.value}
          role="tab"
          type="button"
          aria-selected={value === o.value}
          onClick={() => onChange(o.value)}
          className={cn(
            "relative z-10 flex-1 whitespace-nowrap rounded-sm px-3 text-small transition-colors",
            value === o.value
              ? "text-foreground"
              : "text-muted-foreground hover:text-foreground"
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** 开关 C2 —— macOS Switch。44×26（原生 51×31 在 36px 行高的密集后台里过大）。
 *  仅用于「立即生效的单一布尔开关」；多选列表仍用 checkbox。 */
export function Switch({
  checked,
  onChange,
  disabled,
  label,
  className,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  /** 无可见文字标签时必填，供读屏器 */
  label?: string;
  className?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative inline-flex h-[26px] w-11 shrink-0 items-center rounded-full border border-transparent transition-colors disabled:pointer-events-none disabled:opacity-40",
        checked ? "bg-primary" : "bg-muted-foreground/30",
        className
      )}
    >
      <span
        className={cn(
          "absolute top-0.5 h-[22px] w-[22px] rounded-full bg-white shadow-e1 transition-[left] duration-200 ease-out",
          checked ? "left-[calc(100%-24px)]" : "left-0.5"
        )}
      />
    </button>
  );
}


/** Slider — track 4px, thumb 20px。track 不用 transform。 */
export function Slider({
  value,
  onChange,
  min = 0,
  max = 100,
  step = 1,
  disabled,
  label,
  showValue = true,
  suffix = "",
  className,
}: {
  value: number;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
  disabled?: boolean;
  /** accessible name; also shown as caption when provided */
  label?: string;
  showValue?: boolean;
  suffix?: string;
  className?: string;
}) {
  const safeMax = max <= min ? min + 1 : max;
  const clamped = Math.min(safeMax, Math.max(min, Number.isFinite(value) ? value : min));
  const pct = ((clamped - min) / (safeMax - min)) * 100;

  return (
    <div className={cn("w-full", className)}>
      {(label || showValue) && (
        <div className="mb-1.5 flex items-center justify-between gap-2">
          {label ? (
            <span className="text-small text-muted-foreground">{label}</span>
          ) : (
            <span />
          )}
          {showValue && (
            <span className="tnum text-small font-medium text-foreground">
              {clamped}
              {suffix}
            </span>
          )}
        </div>
      )}
      <div className="relative flex h-5 items-center">
        <div
          aria-hidden
          className="pointer-events-none absolute inset-x-0 h-1 rounded-full bg-muted"
        />
        <div
          aria-hidden
          className="pointer-events-none absolute left-0 h-1 rounded-full bg-primary"
          style={{ width: `${pct}%` }}
        />
        <input
          type="range"
          min={min}
          max={safeMax}
          step={step}
          value={clamped}
          disabled={disabled}
          aria-label={label}
          onChange={(e) => onChange(Number(e.target.value))}
          className={cn(
            "slider-input relative z-[1] h-5 w-full cursor-pointer appearance-none bg-transparent disabled:cursor-not-allowed disabled:opacity-40",
          )}
        />
      </div>
    </div>
  );
}

/* —— 表格 —— */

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
  selection,
}: {
  selection?: ReturnType<typeof useBulkSelection<T>>;
  columns: Column<T>[];
  data: T[];
  empty?: string;
  /** 行右键：配合 useContextMenu 做就地增删改 */
  onRowContextMenu?: (row: T, e: React.MouseEvent) => void;
}) {
  return (
    <div data-surface="data" className="scrollbar-hover overflow-x-auto rounded-lg border border-border bg-card">
      <table className="w-full text-body">
        <thead>
          <tr className="border-b border-border bg-muted/60 text-left text-body font-medium text-foreground">
            {selection && <th className="w-12 px-4 py-3"><BulkCheckbox checked={selection.all} partial={selection.partial} onChange={selection.toggleAll} label="选择当前页全部" disabled={selection.busy}/></th>}
            {columns.map((c) => (
              <th key={c.key} className="px-4 py-3" style={{ width: c.width }}>
                {c.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.length === 0 ? (
            <tr>
              <td colSpan={columns.length + (selection ? 1 : 0)} className="px-4 py-16 text-center text-body text-muted-foreground">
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
                className="border-b border-border transition-colors last:border-0 hover:bg-muted/40"
              >
                {selection && <td className="px-4 py-3"><BulkCheckbox checked={selection.selected.has(row.id)} onChange={()=>selection.toggle(row.id)} label={`选择记录 ${row.id}`} disabled={selection.busy || !selection.canSelect(row.id)}/></td>}
                {columns.map((c) => (
                  <td key={c.key} className="px-4 py-3 text-foreground">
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

/* —— 模态框 Sheet —— 20px 圆角；遮罩不带 blur（避免双层模糊使文字发虚）。 */

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  width = "max-w-lg",
  fill = false,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  width?: string;
  /**
   * 正文改成纵向 flex，让带滚动区的子面板跟弹窗一起变矮（靠 flex-shrink 收到实际高度）。
   * 默认关：固定高度内容（如 Monaco）在 flex 下会被压扁而非溢出滚动。
   */
  fill?: boolean;
}) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  const panelRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // 弹窗套弹窗时只关最上层：取文档顺序里最后一个面板（同 z-50 时即视觉最上层）。
      const panels = document.querySelectorAll("[data-modal-panel]");
      if (panels.length && panels[panels.length - 1] !== panelRef.current) return;
      onClose();
    };
    document.addEventListener("keydown", onEsc);
    return () => document.removeEventListener("keydown", onEsc);
  }, [open, onClose]);

  if (!open || !mounted) return null;
  // portal 到 body：避免祖先 overflow:hidden 或 backdrop-filter 裁剪/错位。主题选择器挂在 html 上，不影响取色。
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4">
      <div
        className="absolute inset-0 bg-foreground/25 transition-opacity"
        onClick={onClose}
      />
      <div
        ref={panelRef}
        data-modal-panel
        data-surface="overlay"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cn(
          "relative z-10 flex max-h-[calc(100dvh-1rem)] w-full flex-col overflow-hidden rounded-t-xl border border-border bg-popover p-0 text-popover-foreground sm:max-h-[calc(100dvh-2rem)] sm:rounded-xl",
          width
        )}
      >
        <div className="flex shrink-0 items-center justify-between border-b border-border px-6 py-4">
          <h3 className="text-h3">{title}</h3>
          <button
            onClick={onClose}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="关闭"
          >
            ✕
          </button>
        </div>
        <div
          className={cn(
            "min-h-0 flex-1 overflow-y-auto overscroll-contain px-6 py-5",
            fill && "flex flex-col"
          )}
        >
          {children}
        </div>
        {footer && (
          <div className="flex shrink-0 justify-end gap-2 border-t border-border bg-popover px-6 py-4">
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body
  );
}

/** 标签页 —— AntD Tabs：激活项主色 + 主色下划线。 */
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
              ? "text-primary"
              : "text-muted-foreground hover:text-foreground"
          )}
        >
          {t.label}
          {active === t.key && (
            <span className="absolute inset-x-0 -bottom-px h-0.5 bg-primary" />
          )}
        </button>
      ))}
    </div>
  );
}

/* —— 浮层原语 Popover / Tooltip —— 禁用 transform（会破坏玻璃）：居中用 mx-auto，箭头用 clip-path。 */

/** 浮层箭头：8px 三角，用 clip-path 切（不用旋转方块，避免 transform）。 */
function PopoverArrow({ side }: { side: "top" | "bottom" | "left" | "right" }) {
  /* 定位禁用 transform，避免祖先合成层被带偏。 */
  const base =
    "absolute h-2 w-2 bg-popover [data-material=glass]:bg-[var(--glass-bg-strong)]";
  const clip = {
    top: "clip-path: polygon(0 0, 100% 0, 50% 100%);",
    bottom: "clip-path: polygon(0 100%, 100% 100%, 50% 0);",
    left: "clip-path: polygon(0 0, 0 100%, 100% 50%);",
    right: "clip-path: polygon(100% 0, 100% 100%, 0 50%);",
  }[side];
  /* left-0 right-0 + mx-auto 居中，不碰 translate */
  const pos = {
    top: "left-0 right-0 mx-auto top-full -mt-0.5",
    bottom: "left-0 right-0 mx-auto bottom-full -mb-0.5",
    left: "top-0 bottom-0 my-auto left-full -ml-0.5",
    right: "top-0 bottom-0 my-auto right-full -mr-0.5",
  }[side];
  return <span aria-hidden className={cn(base, pos)} style={{ ...cssVar(clip) }} />;
}

/** 把 CSS 声明串塞进 style 对象的小桥。 */
function cssVar(decl: string): React.CSSProperties {
  const m = decl.match(/([\w-]+)\s*:\s*([^;]+)/);
  return m
    ? ({ [m[1].replace(/[A-Z]/g, (c) => "-" + c.toLowerCase())]: m[2].trim() } as React.CSSProperties)
    : {};
}

/** Popover —— 玻璃浮层 + clip-path 箭头；surface 禁 transform。 */
export function Popover({
  open,
  onOpenChange,
  trigger,
  children,
  side = "top",
  align = "center",
  width = "w-56",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  trigger: React.ReactNode;
  children: React.ReactNode;
  side?: "top" | "bottom" | "left" | "right";
  align?: "start" | "center" | "end";
  width?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onOpenChange(false);
    };
    const onEsc = (e: KeyboardEvent) => e.key === "Escape" && onOpenChange(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onEsc);
    };
  }, [open, onOpenChange]);

  const wrapSide = {
    top: "bottom-full mb-2",
    bottom: "top-full mt-2",
    left: "right-full mr-2",
    right: "left-full ml-2",
  }[side];

  const wrapAlign =
    side === "top" || side === "bottom"
      ? {
          start: "left-0 flex justify-start",
          center: "left-0 right-0 flex justify-center",
          end: "right-0 flex justify-end",
        }[align]
      : {
          start: "top-0 flex items-start",
          center: "top-0 bottom-0 flex items-center",
          end: "bottom-0 flex items-end",
        }[align];

  return (
    <div ref={ref} className="relative inline-flex">
      <button
        type="button"
        onClick={() => onOpenChange(!open)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className="inline-flex"
      >
        {trigger}
      </button>
      {open && (
        <div className={cn("absolute z-50", wrapSide, wrapAlign)}>
          <div
            role="dialog"
            data-surface="overlay"
            className={cn(
              "relative rounded-lg border border-border bg-popover p-0 text-popover-foreground",
              width
            )}
          >
            <PopoverArrow side={side} />
            <div className="px-3.5 py-2.5">{children}</div>
          </div>
        </div>
      )}
    </div>
  );
}

/** Tooltip —— 小玻璃片，延迟 400ms。 */
export function Tooltip({
  content,
  children,
  side = "top",
  delay = 400,
}: {
  content: React.ReactNode;
  children: React.ReactNode;
  side?: "top" | "bottom";
  delay?: number;
}) {
  const [show, setShow] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const arm = () => {
    timer.current = setTimeout(() => setShow(true), delay);
  };
  const disarm = () => {
    if (timer.current) clearTimeout(timer.current);
    setShow(false);
  };
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    []
  );

  return (
    <span
      className="relative inline-flex"
      onMouseEnter={arm}
      onMouseLeave={disarm}
      onFocus={arm}
      onBlur={disarm}
    >
      {children}
      {show && (
        <span
          className={cn(
            "pointer-events-none absolute z-50 left-0 right-0 flex justify-center",
            side === "top" ? "bottom-full mb-2" : "top-full mt-2"
          )}
        >
          <span
            role="tooltip"
            data-surface="overlay"
            className="whitespace-nowrap rounded-sm border border-border bg-popover px-2.5 py-1 text-small text-popover-foreground"
          >
            {content}
          </span>
        </span>
      )}
    </span>
  );
}

/** 迷你面积 sparkline —— 主色描边 + 12% 填充；无数据不渲染路径。 */
export function Sparkline({
  data,
  className,
}: {
  data: number[];
  className?: string;
}) {
  if (data.length < 2) {
    return <div className={cn("h-10 w-full", className)} aria-hidden />;
  }
  const min = Math.min(...data);
  const max = Math.max(...data);
  const range = max - min || 1;
  const w = 100;
  const h = 40;
  const pts = data.map((v, i) => {
    const x = (i / (data.length - 1)) * w;
    const y = h - ((v - min) / range) * (h - 4) - 2;
    return `${x.toFixed(2)},${y.toFixed(2)}`;
  });
  const line = pts.join(" ");
  const area = `0,${h} ${line} ${w},${h}`;
  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      className={cn("h-10 w-full text-primary", className)}
      preserveAspectRatio="none"
      aria-hidden
    >
      <polygon points={area} fill="currentColor" opacity="0.12" />
      <polyline
        points={line}
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
        strokeLinecap="round"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

/** 总览指标卡 —— eyebrow + 32px/600 tnum + 同比 + sparkline；Card lift 纵深。 */
export function MetricCard({
  label,
  value,
  delta,
  sparkline,
  loading,
  className,
}: {
  label: string;
  value: React.ReactNode;
  delta?: number;
  sparkline?: number[];
  loading?: boolean;
  className?: string;
}) {
  const up = (delta ?? 0) >= 0;
  return (
    <Card lift className={cn("flex flex-col gap-2 p-5", className)}>
      <span className="text-body text-muted-foreground">
        {label}
      </span>
      <div className="flex items-end justify-between gap-3">
        <span className="tnum text-[28px] font-semibold leading-none text-foreground">
          {loading ? <span className="text-foreground/30">—</span> : value}
        </span>
        {delta !== undefined && !loading && (
          <span
            className={cn(
              "tnum mb-0.5 text-small font-medium",
              up ? "text-success" : "text-destructive"
            )}
          >
            {up ? "↑" : "↓"} {Math.abs(delta)}%
          </span>
        )}
      </div>
      <Sparkline data={sparkline ?? []} />
    </Card>
  );
}

/** 错误/警告横幅：全站统一提示条。tone destructive（默认）失败 / warning 中断降级。 */
export function ErrorBanner({
  children,
  tone = "destructive",
  className,
}: {
  children: React.ReactNode;
  tone?: "destructive" | "warning";
  className?: string;
}) {
  const toneClass =
    tone === "warning"
      ? "border-warning/30 bg-warning/5 text-warning"
      : "border-destructive/30 bg-destructive/5 text-destructive";
  return (
    <div role="alert" className={cn("rounded-md px-3 py-2 text-small", toneClass, className)}>
      {children}
    </div>
  );
}

/* —— 分页条 —— */

/** 每页条数选项，上限与后端 core/pagination.MAX_PAGE_SIZE 对齐（超出会被截断）。 */
export const PAGE_SIZE_OPTIONS = [20, 50, 100, 200] as const;

/**
 * 列表页脚 —— 全站唯一的分页控件。
 * `total`/`pages` 由后端 core/pagination.page_payload 算好，这里只显示、不做除法。
 * `pages === 0`（total 为 0）时不渲染页码，只留「共 0 条」。
 */
export function Pagination({
  page,
  pageSize,
  total,
  pages,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = PAGE_SIZE_OPTIONS,
  disabled = false,
  className,
}: {
  /** 当前页码，1 起（与后端 `PageParams.page` 同口径）。 */
  page: number;
  pageSize: number;
  /** 全量条数（**不是本页条数**）。 */
  total: number;
  /** 总页数，由后端算好。`total === 0` 时为 0。 */
  pages: number;
  onPageChange: (page: number) => void;
  /** 不传则不显示"每页条数"选择器。 */
  onPageSizeChange?: (size: number) => void;
  pageSizeOptions?: readonly number[];
  disabled?: boolean;
  className?: string;
}) {
  const hasPrev = page > 1;
  const hasNext = pages > 0 && page < pages;

  return (
    <div
      className={cn(
        "flex flex-wrap items-center justify-between gap-3 px-1 pt-3 text-small text-muted-foreground",
        className
      )}
    >
      <div className="flex items-center gap-3">
        <span className="tnum">共 {total} 条</span>
        {/* pages === 0 时不显示页码：见组件注释 */}
        {pages > 0 && (
          <span className="tnum">
            第 {page} / {pages} 页
          </span>
        )}
      </div>

      <div className="flex items-center gap-2">
        {onPageSizeChange && (
          <label className="flex items-center gap-1.5">
            <span>每页</span>
            <Select
              value={pageSize}
              disabled={disabled}
              aria-label="每页条数"
              onChange={(e) => onPageSizeChange(Number(e.target.value))}
            >
              {pageSizeOptions.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
            <span>条</span>
          </label>
        )}
        <Button
          variant="default"
          size="sm"
          disabled={disabled || !hasPrev}
          onClick={() => onPageChange(page - 1)}
        >
          上一页
        </Button>
        <Button
          variant="default"
          size="sm"
          disabled={disabled || !hasNext}
          onClick={() => onPageChange(page + 1)}
        >
          下一页
        </Button>
      </div>
    </div>
  );
}
