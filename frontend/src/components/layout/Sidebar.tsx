"use client";

import { memo, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown } from "lucide-react";
import type { MenuNode } from "@/lib/hooks";
import { IconByName } from "@/config/icons";
import { Mark } from "@/components/brand/Mark";
import { cn } from "@/lib/utils";
import { SidebarCritters } from "@/components/layout/SidebarCritters";

/**
 * 左侧导航栏。
 * responsive 模式只渲染一棵菜单树，在 lg-xl 显示图标轨，xl+ 显示完整文案。
 * 移动端 drawer 使用非 responsive 模式显示完整文案。
 *
 * ## 形状按门面页（`/login`）那套语言（§5.38）
 * 胶囊（`rounded-full`）+ 13px/12px 的 `font-medium` + 200ms 过渡 + 主色淡染的选中态。
 * **颜色一律走 token**（`--shell-*` / `--primary`），不搬门面那些写死的色号 ——
 * 默认档 art-design 的 `--primary` 本来就是 blue-600，与门面同一个蓝，
 * 而换到另外 7 套配色时侧栏得跟着换，写死就换不动了。
 *
 * 选中/hover 的**底色与圆角都在 `globals.css`**（`.nav-item` / `.nav-item-active`），
 * 这里只管尺寸与字号：上底色和定形状是同一件事，拆到两处写迟早漏一处。
 *
 * 每一行都带 `data-nav-item`（leaf / group / child）与命中时的 `data-nav-item-active`：
 * 门禁按这两个钩子取样（`_verify_shell_landing.mjs`、`_verify_contrast.mjs`），
 * 不再靠 `.nav-item-active` 这个类名当选择器 —— 那是被测的值，改样式就会误报「结构变了」。
 */
const S = {
  logoFg: "sidebar-deep-fg",
  item: "sidebar-deep-muted nav-item",
  itemActive: "nav-item-active",
  groupActive: "sidebar-deep-fg",
  footer: "sidebar-deep-faint",
};

/** 一行导航的共同几何：高度不动（40px，移动抽屉用同一棵树，再压就贴触控下限了）。 */
const ROW = "flex items-center text-small font-medium transition-colors duration-200";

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
      data-ui-frame="sidebar"
      data-shell-deep
      className={cn(
        "flex h-full flex-col border-r border-border min-[1200px]:my-3 min-[1200px]:ml-3 min-[1200px]:h-[calc(100%-24px)] min-[1200px]:rounded-[18px] min-[1200px]:border",
        responsive ? "w-16 min-[1200px]:w-[208px]" : "w-[208px]"
      )}
    >
      <div
        className={cn(
          "flex h-16 shrink-0 items-center",
          responsive
            ? "justify-center px-2 min-[1200px]:justify-start min-[1200px]:gap-2.5 min-[1200px]:px-4"
            : "gap-2.5 px-4"
        )}
      >
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-muted">
          <Mark className="text-[hsl(var(--shell-fg))]" size={16} />
        </div>
        <div className={cn("truncate leading-tight", responsive && "hidden min-[1200px]:block")}>
          <div className={cn("text-small font-medium", S.logoFg)}>
            ATP 测试平台
          </div>
          <div className={cn("text-[11.5px]", S.footer)}>AutoTest Platform</div>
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
          "px-4 py-3 text-[11.5px]",
          S.footer,
          responsive && "hidden min-[1200px]:block"
        )}
      >
        <SidebarCritters />
        <div className="mt-1.5">v1.0.0 · 自动化测试平台</div>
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
        data-nav-item="leaf"
        data-nav-item-active={active ? "" : undefined}
        className={cn(
          "group mb-0.5",
          ROW,
          responsive
            ? "mx-auto h-10 w-10 justify-center min-[1200px]:mx-0 min-[1200px]:w-full min-[1200px]:justify-start min-[1200px]:gap-2.5 min-[1200px]:px-3"
            : "h-10 gap-2.5 px-3",
          active ? S.itemActive : S.item
        )}
      >
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        {responsive ? <span className="hidden min-[1200px]:inline">{item.title}</span> : item.title}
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
        data-nav-item="group"
        data-nav-item-active={groupActive ? "" : undefined}
        className={cn(
          ROW,
          responsive
            ? "mx-auto h-10 w-10 justify-center min-[1200px]:mx-0 min-[1200px]:w-full min-[1200px]:justify-start min-[1200px]:gap-2.5 min-[1200px]:px-3"
            : "h-10 w-full gap-2.5 px-3",
          // 分组行命中时只提亮文字、不上淡染底（底色留给真正落地的那一页），
          // 但 nav-item 要一直挂着：hover 的胶囊淡底两种状态都该有
          "nav-item",
          groupActive ? S.groupActive : "sidebar-deep-muted"
        )}
      >
        <IconByName name={item.icon} className="h-4 w-4 shrink-0" />
        <span className={cn("flex-1 text-left", responsive && "hidden min-[1200px]:inline")}>
          {item.title}
        </span>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 transition-transform duration-200",
            responsive && "hidden min-[1200px]:block",
            open && "rotate-180"
          )}
        />
      </button>
      {open && (
        <div className={cn("mt-0.5 space-y-px", responsive ? "px-0 min-[1200px]:pl-4" : "pl-4")}>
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
      data-nav-item="child"
      data-nav-item-active={active ? "" : undefined}
      className={cn(
        "flex items-center font-medium transition-colors duration-200",
        responsive
          ? "mx-auto h-9 w-9 justify-center text-[11.5px] min-[1200px]:mx-0 min-[1200px]:w-full min-[1200px]:justify-start min-[1200px]:px-3 min-[1200px]:text-caption"
          : "h-9 px-3 text-caption",
        active ? S.itemActive : S.item
      )}
    >
      {responsive ? (
        <>
          <span className="min-[1200px]:hidden">{child.title.slice(0, 1)}</span>
          <span className="hidden min-[1200px]:inline">{child.title}</span>
        </>
      ) : (
        child.title
      )}
    </Link>
  );
});

export const Sidebar = memo(SidebarInner);
