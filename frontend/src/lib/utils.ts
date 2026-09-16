import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** 合并 Tailwind 类名。 */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/**
 * 解析后端返回的时间戳，得到毫秒数（解析不出来给 null）。
 *
 * 后端的 datetime 字段是**朴素 UTC**（`2026-08-19T02:37:39.172325`，不带 `Z`），
 * 而 `new Date(str)` 对不带时区的字符串按**本地时区**解释——东八区下直接差 8 小时。
 * 拿它算"已经跑了多少秒"就会出现「处理中 · 28802s」这种数（本轮实测到过）。
 * 所以没带时区信息时补个 `Z` 再解析。
 */
export function parseServerTime(value: string | null | undefined): number | null {
  if (!value) return null;
  const hasZone = /(?:Z|z|[+-]\d{2}:?\d{2})$/.test(value);
  const ms = Date.parse(hasZone ? value : `${value}Z`);
  return Number.isNaN(ms) ? null : ms;
}

/**
 * 展示用：把服务端时间戳渲染成**本机时区**的「2026/08/19 10:37:39」。
 *
 * 所有列表里的「创建时间 / 生成时间」都走这里，不要各自 `new Date(x).toLocaleString()`
 * ——那样就把上面那条 8 小时时差的坑按页面份数复制。解析不出来给 `fallback`。
 */
export function formatDateTime(value: string | null | undefined, fallback = "—"): string {
  const ms = parseServerTime(value);
  if (ms === null) return fallback;
  return new Date(ms).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

/** 展示用：只到天的「2026/08/19」（本机时区）。 */
export function formatDate(value: string | null | undefined, fallback = "—"): string {
  const ms = parseServerTime(value);
  if (ms === null) return fallback;
  return new Date(ms).toLocaleDateString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

/**
 * 展示用：相对时间「刚刚 / 3 分钟前 / 5 小时前 / 昨天 / 08-17」。
 *
 * 给通知列表这类"只关心新旧、不关心具体时刻"的场景用。同样建在
 * {@link parseServerTime} 上——直接 `new Date(str)` 会把上面那条 8 小时时差
 * 的坑复制一份，而相对时间里差 8 小时会离谱到「8 小时前」写在刚发生的事上。
 *
 * `now` 显式可传是为了单测确定性（默认取当下）。未来的时间戳（两端时钟不同步）
 * 一律按"刚刚"处理，不显示「-3 分钟前」。
 */
export function formatRelativeTime(
  value: string | null | undefined,
  now: number = Date.now(),
  fallback = "—"
): string {
  const ms = parseServerTime(value);
  if (ms === null) return fallback;
  const diff = now - ms;
  if (diff < 60_000) return "刚刚"; // 含未来时间（diff 为负）
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  if (hours < 48) return "昨天";
  // 超过两天就给日期：再往上数「N 天前」不如直接看几号
  return new Date(ms).toLocaleDateString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
  });
}

/**
 * 触发方式枚举 → 中文。键是后端 `execution_records.triggered_by` 存的原值
 * （`manual` / `ci` / `schedule`，见 `backend/app/models/execution.py`）。
 *
 * 后端存英文枚举是对的（入库口径要稳），但**没有任何一处该把它直接渲染出去**——
 * 执行记录列表与仪表盘的「触发」列此前都是裸渲染，于是一列 `manual` 夹在中文表里。
 *
 * 后端 `app/services/notify.py` 的通知文案里另有一份同口径译法：跨语言没法共用同一份
 * 常量，两处字面量必须一起改（那边也标了这句）。
 */
export const TRIGGER_LABEL: Record<string, string> = {
  manual: "手动",
  ci: "CI",
  schedule: "定时",
};

/**
 * 展示用：触发方式。所有「触发」列都走这里，别在页面里各写一份三元表达式。
 *
 * 认不出的值**原样透出**而不是显示成「—」：以后加了新枚举值（比如 `api`），
 * 界面上露出个 `api` 能让人立刻发现该来补一行；显示成「—」就把它藏没了。
 */
export function triggerLabel(value: string | null | undefined, fallback = "—"): string {
  if (!value) return fallback;
  return TRIGGER_LABEL[value] ?? value;
}

/** 字节数 → 人话（B/KB/MB）。产物列表与预览头部共用。 */
export function humanSize(bytes: number) {
  if (!bytes) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

/** 毫秒 → 人话耗时（ms/秒/分秒）。 */
export function humanDuration(durationMs: number | null | undefined) {
  if (durationMs == null) return "—";
  if (durationMs < 1000) return `${durationMs} ms`;
  if (durationMs < 60_000) return `${(durationMs / 1000).toFixed(1)} 秒`;
  const minutes = Math.floor(durationMs / 60_000);
  const seconds = Math.round((durationMs % 60_000) / 1000);
  return `${minutes} 分 ${seconds} 秒`;
}
