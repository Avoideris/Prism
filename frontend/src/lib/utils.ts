import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

/**
 * 合并 Tailwind 类名。
 * 项目在 tailwind.config.ts 自定义了 text-body / text-small / text-caption 等字号类，
 * 默认 tailwind-merge 会把它们误判成「文字颜色」，从而把 Button/Segmented 上的
 * text-primary-foreground（白）/ text-destructive-foreground 当冲突类删掉，
 * 导致主色/危险按钮文字变深灰、在彩色底上看不清。这里显式声明为字号类。
 */
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [
        { text: ["display", "headline", "title", "h2", "h3", "body", "small", "caption"] },
      ],
    },
  },
});

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/**
 * 解析后端时间戳为毫秒（解析不出给 null）。
 * 后端 datetime 是朴素 UTC（不带 Z），new Date 会按本地时区解释、东八区差 8 小时；
 * 所以没带时区时补 Z 再解析。
 */
export function parseServerTime(value: string | null | undefined): number | null {
  if (!value) return null;
  const hasZone = /(?:Z|z|[+-]\d{2}:?\d{2})$/.test(value);
  const ms = Date.parse(hasZone ? value : `${value}Z`);
  return Number.isNaN(ms) ? null : ms;
}

/**
 * 展示用：把服务端时间戳渲染成本机时区的「2026/08/19 10:37:39」。
 * 所有列表的时间列都走这里，别各自 new Date().toLocaleString()（会复制上面的时差坑）。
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
 * 展示用：相对时间「刚刚 / N 分钟前 / N 小时前 / 昨天 / 08-17」，用于只关心新旧的场景。
 * 建在 parseServerTime 上避开时差坑。now 显式可传供单测；未来时间戳一律按"刚刚"。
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
 * 触发方式枚举 → 中文。键是后端 execution_records.triggered_by 的原值（manual/ci/schedule）。
 * 后端 notify.py 另有同口径译法，跨语言没法共用，两处字面量要一起改。
 */
export const TRIGGER_LABEL: Record<string, string> = {
  manual: "手动",
  ci: "CI",
  schedule: "定时",
};

/**
 * 展示用：触发方式。所有「触发」列都走这里。
 * 认不出的值原样透出（不显示「—」），便于新增枚举时发现该补一行。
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

/** 技能来源的分组键：同一 GitHub 仓库（source_url 去掉协议/.git 尾巴）归一组；本地导入/无 URL 单组。 */
export function skillSourceKey(sourceUrl: string | null | undefined, source?: string | null): string {
  const url = (sourceUrl || "").trim();
  if (!url) return "local";
  try {
    const u = new URL(url);
    const path = u.pathname.replace(/\.git\/?$/, "").replace(/^\/+|\/+$/g, "");
    if (path) return `${u.hostname}/${path}`;
  } catch {
    /* 非 URL 就按原文 */
  }
  return url.replace(/\.git\/?$/, "");
}

/** 技能来源的显示名：github.com/owner/repo → owner/repo；本地导入组 → 本地导入。 */
export function skillSourceName(key: string): string {
  if (key === "local") return "本地导入";
  const githubPrefix = "github.com/";
  if (key.startsWith(githubPrefix)) return key.slice(githubPrefix.length);
  return key;
}

/** 技能来源是不是一个 GitHub 仓库（组头要挂外链、支持组级检查更新）。 */
export function isGithubSourceKey(key: string): boolean {
  return key !== "local" && key.startsWith("github.com/");
}

/** GitHub 分组键 → 仓库 https 地址（组头外链用；非 github 键返回 null）。 */
export function skillSourceUrl(key: string): string | null {
  if (!isGithubSourceKey(key)) return null;
  return `https://${key}`;
}
