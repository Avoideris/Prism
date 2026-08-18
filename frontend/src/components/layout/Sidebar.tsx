"use client";

import { memo, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown } from "lucide-react";
import type { MenuNode } from "@/lib/hooks";
import { IconByName } from "@/config/icons";
import { cn } from "@/lib/utils";

/**
 * 左侧导航栏。
 * responsive 模式只渲染一棵菜单树，在 lg-xl 显示图标轨，xl+ 显示完整文案。
 * 移动端 drawer 使用非 responsive 模式显示完整文案。
 */
const S = {
  logoFg: "sidebar-deep-fg",
  item: "sidebar-deep-muted nav-item hover:bg-transparent hover:text-[hsl(var(--shell-fg))]",
  itemActive: "nav-item-active",
  groupActive: "sidebar-deep-fg",
  footer: "sidebar-deep-faint",
};

function SidebarInner({
  tree,
  onNavigate,
  responsive = false,
}: {
  tree: MenuNode[];
  onNavigate?: () => void;
  responsive?: boolean;
}) {
  const pathname = usePathname();
  const [open, setOpen] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    tree.forEach((item) => {
      if (item.children?.some((child) => child.path && pathname.startsWith(child.path))) {
        initial[item.title] = true;
      }
    });
    return initial;
  });

  useEffect(() => {
    setOpen((prev) => {
      const next = { ...prev };
      tree.forEach((item) => {
        if (item.children?.some((child) => child.path && pathname.startsWith(child.path))) {
          next[item.title] = true;
        }
      });
      return next;
    });
  }, [tree, pathname]);

  const toggle = (title: string) =>
    setOpen((prev) => ({ ...prev, [title]: !prev[title] }));

  return (
    <aside
      data-surface="shell"
      data-shell-deep
      className={cn(
        "flex h-full flex-col border-r border-border",
        responsive ? "w-16 xl:w-[232px]" : "w-[232px]"
      )}
    >
      <div
        className={cn(
          "flex h-16 shrink-0 items-center",
          responsive
            ? "justify-center px-2 xl:justify-start xl:gap-2.5 xl:px-4"
            : "gap-2.5 px-4"
        )}
      >
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-sm font-bold text-primary-foreground">
          A
        </div>
        <div className={cn("truncate leading-tight", responsive && "hidden xl:block")}>
          <div className={cn("text-[15px] font-semibold", S.logoFg)}>
            ATP 测试平台
          </div>
          <div className={cn("text-xs", S.footer)}>AutoTest Platform</div>
        </div>
      </div>

      <nav className="flex-1 overflow-y-auto px-2 py-2">
        {tree.map((item) => (
          <NavGroup
            key={item.title}
            item={item}
            pathname={pathname}
            open={!!open[item.title]}
            onToggle={toggle}
            onNavigate={onNavigate}
            responsive={responsive}
          />
        ))}
      </nav>

      <div
        className={cn(
          "px-4 py-3 text-xs",
          S.footer,
          responsive && "hidden xl:block"
        )}
      >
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
  responsive,
}: {
  item: MenuNode;
  pathname: string;
  open: boolean;
  onToggle: (title: string) => void;
  onNavigate?: () => void;
  responsive: boolean;
}) {
  if (!item.children || item.children.length === 0) {
    const active = item.path ? pathname === item.path : false;
    return (
      <Link
        href={item.path ?? "#"}
        prefetch
        title={responsive ? item.title : undefined}
        onClick={onNavigate}
        className={cn(
          "group mb-0.5 flex items-center text-sm transition-colors",
          responsive
            ? "mx-auto h-10 w-10 justify-center rounded-md xl:mx-0 xl:w-full xl:justify-start xl:gap-2.5 xl:px-3"
            : "h-10 gap-2.5 rounded-md px-3",
          active ? cn("font-medium", S.itemActive) : S.item
        )}
      >
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        {responsive ? <span className="hidden xl:inline">{item.title}</span> : item.title}
      </Link>
    );
  }

  const groupActive = item.children.some(
    (child) => child.path && pathname.startsWith(child.path)
  );
  return (
    <div className="mb-0.5">
      <button
        type="button"
        title={responsive ? item.title : undefined}
        onClick={() => onToggle(item.title)}
        className={cn(
          "flex items-center text-sm transition-colors",
          responsive
            ? "mx-auto h-10 w-10 justify-center rounded-md xl:mx-0 xl:w-full xl:justify-start xl:gap-2.5 xl:px-3"
            : "h-10 w-full gap-2.5 rounded-md px-3",
          groupActive ? S.groupActive : S.item
        )}
      >
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        <span className={cn("flex-1 text-left", responsive && "hidden xl:inline")}>
          {item.title}
        </span>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 transition-transform duration-200",
            responsive && "hidden xl:block",
            open && "rotate-180"
          )}
        />
      </button>
      {open && (
        <div className={cn("mt-0.5 space-y-px", responsive ? "px-0 xl:pl-4" : "pl-4")}>
          {item.children.map((child) => (
            <NavChild
              key={child.title}
              child={child}
              pathname={pathname}
              onNavigate={onNavigate}
              responsive={responsive}
            />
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
  responsive,
}: {
  child: MenuNode;
  pathname: string;
  onNavigate?: () => void;
  responsive: boolean;
}) {
  const active = child.path ? pathname === child.path : false;
  return (
    <Link
      href={child.path ?? "#"}
      prefetch
      title={responsive ? child.title : undefined}
      onClick={onNavigate}
      className={cn(
        responsive
          ? "mx-auto flex h-9 w-9 items-center justify-center rounded-md text-xs font-medium xl:mx-0 xl:w-full xl:justify-start xl:px-3 xl:text-[13px]"
          : "flex h-9 items-center rounded-md px-3 text-[13px]",
        active ? cn("font-medium", S.itemActive) : S.item
      )}
    >
      {responsive ? (
        <>
          <span className="xl:hidden">{child.title.slice(0, 1)}</span>
          <span className="hidden xl:inline">{child.title}</span>
        </>
      ) : (
        child.title
      )}
    </Link>
  );
});

export const Sidebar = memo(SidebarInner);
