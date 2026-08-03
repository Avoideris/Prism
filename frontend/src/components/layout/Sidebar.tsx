"use client";

import { memo, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown } from "lucide-react";
import { useMyMenu, type MenuNode } from "@/lib/hooks";
import { navigation } from "@/config/navigation";
import { IconByName } from "@/config/icons";
import { cn } from "@/lib/utils";

/**
 * 左侧导航栏 —— Minimal：发丝分隔、墨色激活态 + 左侧极细竖条点缀。
 * - 菜单树来自后端 /system/menus/my-menu（已按当前用户权限过滤）；空库回退 navigation。
 * - NavGroup / NavChild 用 memo 避免无关重渲染
 * - 折叠状态本地维护，切换路由不整树重建
 * - onNavigate：移动 drawer 下点击后关闭抽屉
 */
function SidebarInner({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const { data: remoteTree } = useMyMenu();
  // 空库/未 seed 回退静态 navigation
  const tree = remoteTree && remoteTree.length > 0 ? remoteTree : (navigation as unknown as MenuNode[]);

  const [open, setOpen] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    tree.forEach((item) => {
      const children = item.children ?? [];
      if (children.some((c) => c.path && pathname.startsWith(c.path))) {
        initial[item.title] = true;
      }
    });
    return initial;
  });

  const toggle = (title: string) =>
    setOpen((prev) => ({ ...prev, [title]: !prev[title] }));

  return (
    <aside data-surface="shell" className="flex h-full w-64 flex-col border-r border-border bg-card">
      {/* Logo —— 墨色实心方块，无渐变 */}
      <div className="flex h-16 items-center gap-3 border-b border-border px-5">
        <div className="flex h-8 w-8 items-center justify-center rounded-md bg-foreground text-small font-semibold text-background">
          A
        </div>
        <div className="leading-tight">
          <div className="text-body font-semibold text-foreground">ATP 测试平台</div>
          <div className="text-caption text-muted-foreground">AutoTest Platform</div>
        </div>
      </div>

      <nav className="flex-1 overflow-y-auto px-3 py-4">
        {tree.map((item) => (
          <NavGroup
            key={item.title}
            item={item}
            pathname={pathname}
            open={!!open[item.title]}
            onToggle={toggle}
            onNavigate={onNavigate}
          />
        ))}
      </nav>

      <div className="border-t border-border px-5 py-3 text-caption text-muted-foreground">
        v1.0.0 · 自动化测试平台
      </div>
    </aside>
  );
}

const NavGroup = memo(function NavGroup({
  item,
  pathname,
  open,
  onToggle,
  onNavigate,
}: {
  item: MenuNode;
  pathname: string;
  open: boolean;
  onToggle: (title: string) => void;
  onNavigate?: () => void;
}) {
  // 无子菜单：直接链接 —— 激活态 = 墨色左竖条 + muted 面
  if (!item.children || item.children.length === 0) {
    const active = item.path ? pathname === item.path : false;
    return (
      <Link
        href={item.path ?? "#"}
        prefetch
        onClick={onNavigate}
        className={cn(
          "group relative mb-0.5 flex items-center gap-3 rounded-md px-3 py-2 text-body transition-colors",
          active
            ? "bg-muted font-medium text-foreground"
            : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
        )}
      >
        {/* 激活极细竖条 —— 克制点缀 */}
        <span
          className={cn(
            "absolute -left-3 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-full bg-foreground transition-opacity",
            active ? "opacity-100" : "opacity-0"
          )}
        />
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        {item.title}
      </Link>
    );
  }

  // 有子菜单：可折叠
  const groupActive = item.children.some((c) => c.path && pathname.startsWith(c.path));
  return (
    <div className="mb-0.5">
      <button
        onClick={() => onToggle(item.title)}
        className={cn(
          "flex w-full items-center gap-3 rounded-md px-3 py-2 text-body transition-colors",
          groupActive
            ? "text-foreground"
            : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
        )}
      >
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        <span className="flex-1 text-left">{item.title}</span>
        <ChevronDown
          className={cn("h-4 w-4 transition-transform duration-200", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="ml-3.5 mt-0.5 space-y-px border-l border-border pl-2">
          {item.children.map((child) => (
            <NavChild key={child.title} child={child} pathname={pathname} onNavigate={onNavigate} />
          ))}
        </div>
      )}
    </div>
  );
});

const NavChild = memo(function NavChild({
  child,
  pathname,
  onNavigate,
}: {
  child: MenuNode;
  pathname: string;
  onNavigate?: () => void;
}) {
  const active = child.path ? pathname === child.path : false;
  return (
    <Link
      href={child.path ?? "#"}
      prefetch
      onClick={onNavigate}
      className={cn(
        "block rounded-md px-3 py-1.5 text-small transition-colors",
        active
          ? "bg-muted font-medium text-foreground"
          : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
      )}
    >
      {child.title}
    </Link>
  );
});

export const Sidebar = memo(SidebarInner);
