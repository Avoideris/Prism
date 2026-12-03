"use client";

import { useState, useRef, useEffect } from "react";
import { usePathname } from "next/navigation";
import { LogOut, ChevronDown, ChevronRight, UserCircle, Menu, Sun, Moon, Palette, KeyRound } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { type MenuNode } from "@/lib/hooks";
import { useTheme } from "@/lib/useTheme";
import { cn } from "@/lib/utils";
import { ICON_BTN, OVERLAY_PANEL } from "./shellUi";
import { NotificationBell } from "./NotificationBell";
import { ChangePasswordModal } from "./ChangePasswordModal";
import { ThemeStudio } from "./ThemeStudio";

/** 在菜单树里找 path===pathname 的叶子，返回 [组标题, 叶标题] 或 [叶标题] 或兜底。 */
function findCrumbs(
  tree: MenuNode[] | undefined,
  pathname: string
): string[] | null {
  if (!tree) return null;
  for (const item of tree) {
    if (item.path === pathname) return [item.title];
    if (item.children?.length) {
      const child = item.children.find((c) => c.path === pathname);
      if (child) return [item.title, child.title];
    }
  }
  return null;
}

/** 根据当前路径推导面包屑标题。 */
function useBreadcrumb(tree: MenuNode[]) {
  const pathname = usePathname();
  return findCrumbs(tree, pathname) ?? ["平台"];
}

/**
 * 顶部栏：面包屑 + 全局搜索 + 主题工坊 + 明暗切换 + 通知 + 用户菜单。响应式。
 *
 * 形状跟门面页（`/login`）那套语言（§5.38）：图标钮与用户菜单是胶囊、弹层 16px 圆角、
 * 文字 13px `font-medium`、过渡 200ms；颜色仍全部走 token，跟着配色变。
 * 共用的形状在 `./shellUi`（铃铛在另一个文件里，用的是同两个常量）。
 */
export function Topbar({
  onOpenNav,
  tree,
}: {
  onOpenNav?: () => void;
  tree: MenuNode[];
}) {
  const crumbs = useBreadcrumb(tree);
  const { user, logout } = useAuth();
  const { toggle, isDark } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  const [studioOpen, setStudioOpen] = useState(false);
  const [pwdOpen, setPwdOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    }
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const displayName = user?.nickname || user?.username || "用户";
  const initial = displayName.slice(0, 1).toUpperCase();

  return (
    <header
      data-surface="shell"
      data-ui-frame="topbar"
      className="relative z-50 flex h-14 shrink-0 items-center gap-2 bg-transparent px-4 sm:gap-3 sm:px-6"
    >
      {/* 移动端菜单按钮 */}
      <button
        aria-label="打开导航"
        onClick={onOpenNav}
        className={cn(ICON_BTN, "md:hidden")}
      >
        <Menu className="h-5 w-5" />
      </button>

      <div data-ui-frame="topbar-chip" className="hidden h-10 items-center gap-2 rounded-full border border-border bg-card px-4 text-small md:flex">
        {crumbs.map((c, i) => (
          <span key={i} className="flex items-center gap-2">
            {i > 0 && <ChevronRight className="h-3.5 w-3.5 text-faint-foreground" />}
            <span
              className={
                i === crumbs.length - 1
                  ? "font-medium text-foreground"
                  : "text-muted-foreground"
              }
            >
              {c}
            </span>
          </span>
        ))}
      </div>

      {/* 右侧工具胶囊：主题工坊 + 明暗 + 通知 + 用户 */}
      <div
        data-ui-frame="topbar-chip"
        className="ml-auto flex h-10 shrink-0 items-center gap-1 rounded-full border border-border bg-card px-1.5"
      >
        {/* 主题工坊入口 */}
        <button
          aria-label="打开主题工坊"
          onClick={() => setStudioOpen(true)}
          className={ICON_BTN}
        >
          <Palette className="h-[18px] w-[18px]" />
        </button>

        {/* 明暗切换 */}
        <button
          aria-label="切换明暗"
          onClick={toggle}
          className={ICON_BTN}
        >
          {isDark ? <Sun className="h-[18px] w-[18px]" /> : <Moon className="h-[18px] w-[18px]" />}
        </button>

        {/* 通知 —— 真收件箱，角标读未读数（此前是写死永远亮的红点） */}
        <NotificationBell />

        {/* 用户菜单 */}
        <div className="relative shrink-0" ref={menuRef}>
          <button
            onClick={() => setMenuOpen((v) => !v)}
            className="flex items-center gap-2 rounded-full p-1 pr-3 transition-colors duration-200 hover:bg-muted"
          >
            <div className="flex h-7 w-7 items-center justify-center rounded-full bg-primary text-small font-medium text-primary-foreground">
              {initial}
            </div>
            <span className="hidden text-small font-medium text-foreground sm:inline">{displayName}</span>
            <ChevronDown className="h-4 w-4 text-muted-foreground" />
          </button>

          {menuOpen && (
            <div
              data-surface="overlay"
              className={cn(OVERLAY_PANEL, "w-52 py-1")}
            >
              <div className="border-b border-border px-4 py-3">
                <div className="text-body font-medium text-foreground">{displayName}</div>
                <div className="text-caption text-muted-foreground">{user?.email}</div>
              </div>
              <button className="flex w-full items-center gap-2.5 px-4 py-2.5 text-small text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
                <UserCircle className="h-4 w-4" />
                个人中心
              </button>
              <button
                onClick={() => {
                  setMenuOpen(false);
                  setPwdOpen(true);
                }}
                className="flex w-full items-center gap-2.5 px-4 py-2.5 text-small text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <KeyRound className="h-4 w-4" />
                修改密码
              </button>
              <button
                onClick={logout}
                className="flex w-full items-center gap-2.5 px-4 py-2.5 text-small text-destructive transition-colors hover:bg-destructive/10"
              >
                <LogOut className="h-4 w-4" />
                退出登录
              </button>
            </div>
          )}
        </div>
      </div>

      {/* 修改密码 —— Modal 内部 portal 到 body，挂在 header 里不影响布局 */}
      <ChangePasswordModal open={pwdOpen} onClose={() => setPwdOpen(false)} />

      {/* 主题工坊 —— 右侧抽屉 */}
      <ThemeStudio open={studioOpen} onClose={() => setStudioOpen(false)} />
    </header>
  );
}
