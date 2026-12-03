"use client";

/**
 * AI 用量计量页面入口（路由 /ai/usage，仍可直接访问）。
 *
 * 组件主体在 ./UsagePanel.tsx 的 AiUsagePanel —— 它同时被 Skills 市场「大模型配置」
 * 页签的「用量统计」弹窗复用（embedded 模式隐藏自带标题）。本文件只做默认导出。
 */
import { AiUsagePanel } from "./UsagePanel";

export default function AiUsagePage() {
  return <AiUsagePanel />;
}
