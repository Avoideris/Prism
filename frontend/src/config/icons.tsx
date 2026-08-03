"use client";

import {
  LayoutDashboard,
  Bot,
  FolderKanban,
  FlaskConical,
  PlayCircle,
  Settings,
  Shield,
  Bell,
  Search,
  FileText,
  Database,
  GitBranch,
  MessageSquare,
  Book,
  Users,
  Boxes,
  Gauge,
  Send,
  Crown,
  Puzzle,
  Server,
  Activity,
  ListTree,
  Layers,
  Terminal,
  Cpu,
  type LucideIcon,
} from "lucide-react";

/**
 * Lucide 图标精选清单 —— DB 存图标「名字符串」（如 "LayoutDashboard"），
 * 前端通过 IconByName 解析。限定此清单以保证 bundle 可预测、视觉风格统一。
 */
export const LUCIDE_ICONS: { name: string; label: string; Icon: LucideIcon }[] = [
  { name: "LayoutDashboard", label: "仪表盘", Icon: LayoutDashboard },
  { name: "FolderKanban", label: "项目", Icon: FolderKanban },
  { name: "FlaskConical", label: "实验瓶", Icon: FlaskConical },
  { name: "Bot", label: "机器人", Icon: Bot },
  { name: "PlayCircle", label: "播放", Icon: PlayCircle },
  { name: "Settings", label: "齿轮", Icon: Settings },
  { name: "Shield", label: "盾牌", Icon: Shield },
  { name: "Users", label: "用户", Icon: Users },
  { name: "ListTree", label: "菜单树", Icon: ListTree },
  { name: "Bell", label: "铃铛", Icon: Bell },
  { name: "Search", label: "搜索", Icon: Search },
  { name: "FileText", label: "文件", Icon: FileText },
  { name: "Database", label: "数据库", Icon: Database },
  { name: "GitBranch", label: "分支", Icon: GitBranch },
  { name: "MessageSquare", label: "对话", Icon: MessageSquare },
  { name: "Book", label: "书籍", Icon: Book },
  { name: "Boxes", label: "套件", Icon: Boxes },
  { name: "Gauge", label: "仪表", Icon: Gauge },
  { name: "Send", label: "发送", Icon: Send },
  { name: "Crown", label: "角色", Icon: Crown },
  { name: "Puzzle", label: "拼图", Icon: Puzzle },
  { name: "Server", label: "服务", Icon: Server },
  { name: "Activity", label: "活动", Icon: Activity },
  { name: "Layers", label: "层级", Icon: Layers },
  { name: "Terminal", label: "终端", Icon: Terminal },
  { name: "Cpu", label: "芯片", Icon: Cpu },
];

const BY_NAME: Record<string, LucideIcon> = Object.fromEntries(
  LUCIDE_ICONS.map((i) => [i.name, i.Icon])
);

/** 图标名字符串 → Lucide 组件；不在清单内时回退到 Settings。 */
export function IconByName({
  name,
  className,
}: {
  name?: string | null;
  className?: string;
}) {
  if (!name) return null;
  const Icon = BY_NAME[name] ?? Settings;
  return <Icon className={className} />;
}

export const LUCIDE_ICON_NAMES = LUCIDE_ICONS.map((i) => i.name);
