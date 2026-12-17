/**
 * 页面组件注册表 —— 把 page_key 映射到已存在的 page 组件。
 *
 * 仅用于：菜单管理编辑器的 page_key 下拉、以及可选的 in-editor 预览。
 * 不参与运行时路由分发 —— 实际页面渲染仍走 src/app/(main)/<route>/page.tsx。
 *
 * key 解耦 path：管理员可重命名 path 而 page_key 不变，仍绑同一组件。
 */
import type { ComponentType } from "react";

export interface PageRegistryEntry {
  /** 组件键，如 "project.list"。约定 = path 去前导斜杠并把 / 换成 . */
  key: string;
  /** 显示名，用于编辑器下拉文案。 */
  label: string;
  /** 懒加载该页面的默认导出组件。 */
  load: () => Promise<{ default: ComponentType }>;
}

export const PAGE_REGISTRY: PageRegistryEntry[] = [
  { key: "dashboard", label: "数据总览", load: () => import("@/app/(main)/dashboard/page") },
  { key: "project.list", label: "项目管理", load: () => import("@/app/(main)/project/list/page") },
  { key: "project.environments", label: "环境管理", load: () => import("@/app/(main)/project/environments/page") },
  { key: "project.data", label: "数据管理", load: () => import("@/app/(main)/project/data/page") },
  { key: "project.databases", label: "数据库连接", load: () => import("@/app/(main)/project/databases/page") },
  { key: "project.sql-analysis", label: "SQL 分析", load: () => import("@/app/(main)/project/sql-analysis/page") },
  { key: "design.apis", label: "接口管理", load: () => import("@/app/(main)/design/apis/page") },
  { key: "design.elements", label: "元素管理", load: () => import("@/app/(main)/design/elements/page") },
  { key: "design.cases", label: "用例管理", load: () => import("@/app/(main)/design/cases/page") },
  { key: "design.ai-case-generator", label: "AI 用例生成", load: () => import("@/app/(main)/design/ai-case-generator/page") },
  { key: "design.suites", label: "用例套件", load: () => import("@/app/(main)/design/suites/page") },
  { key: "ai.chat", label: "AI 对话", load: () => import("@/app/(main)/ai/chat/page") },
  { key: "ai.projects", label: "协同项目", load: () => import("@/app/(main)/ai/projects/page") },
  { key: "ai.export", label: "导出产物", load: () => import("@/app/(main)/ai/export/page") },
  { key: "ai.knowledge", label: "知识库管理", load: () => import("@/app/(main)/ai/knowledge/page") },
  { key: "ai.skills-market", label: "Skills 市场", load: () => import("@/app/(main)/ai/skills-market/page") },
  { key: "ai.skills-artifacts", label: "Skills 产物库", load: () => import("@/app/(main)/ai/skills-artifacts/page") },
  { key: "ai.usage", label: "用量计量", load: () => import("@/app/(main)/ai/usage/page") },
  { key: "execution.records", label: "执行记录", load: () => import("@/app/(main)/execution/records/page") },
  { key: "execution.performance", label: "性能测试", load: () => import("@/app/(main)/execution/performance/page") },
  { key: "execution.performance.agents", label: "压测机群", load: () => import("@/app/(main)/execution/performance/agents/page") },
  { key: "execution.reports", label: "报告管理", load: () => import("@/app/(main)/execution/reports/page") },
  { key: "execution.ci", label: "CI 触发", load: () => import("@/app/(main)/execution/ci/page") },
  { key: "execution.schedules", label: "定时任务", load: () => import("@/app/(main)/execution/schedules/page") },
  { key: "execution.notifications", label: "通知配置", load: () => import("@/app/(main)/execution/notifications/page") },
  { key: "system.users", label: "用户管理", load: () => import("@/app/(main)/system/users/page") },
  { key: "system.departments", label: "部门管理", load: () => import("@/app/(main)/system/departments/page") },
  { key: "system.roles", label: "角色管理", load: () => import("@/app/(main)/system/roles/page") },
  { key: "system.menus", label: "菜单管理", load: () => import("@/app/(main)/system/menus/page") },
  { key: "system.audit", label: "操作审计", load: () => import("@/app/(main)/system/audit/page") },
];

export const PAGE_BY_KEY: Record<string, PageRegistryEntry> = Object.fromEntries(
  PAGE_REGISTRY.map((e) => [e.key, e])
);

/** 由 path 派生 page_key（去前导斜杠、/ 换 .），命中注册表则返回 key，否则 null。 */
export function derivePageKey(path?: string | null): string | null {
  if (!path) return null;
  const key = path.replace(/^\//, "").replace(/\//g, ".");
  return PAGE_BY_KEY[key] ? key : null;
}
