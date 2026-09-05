"use client";

import { useState, useRef, useEffect } from "react";
import { usePathname } from "next/navigation";
import { Search, LogOut, ChevronDown, ChevronRight, UserCircle, Menu, Sun, Moon, Palette, Check, Sparkles } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { type MenuNode } from "@/lib/hooks";
import { useTheme } from "@/lib/useTheme";
import { cn } from "@/lib/utils";
import { ICON_BTN, OVERLAY_PANEL } from "./shell-ui";
import { NotificationBell } from "./NotificationBell";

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
 * 顶部栏：面包屑 + 全局搜索 + 主题切换 + 通知 + 用户菜单。响应式。
 *
 * 形状跟门面页（`/login`）那套语言（§5.38）：图标钮与用户菜单是胶囊、弹层 16px 圆角、
 * 文字 13px `font-medium`、过渡 200ms；颜色仍全部走 token，跟着 8 套配色变。
 * 共用的形状在 `./shell-ui`（铃铛在另一个文件里，用的是同两个常量）。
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
  const { scheme, toggle, setScheme, setMaterial, schemes, isDark, isGlass } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const paletteRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
      if (paletteRef.current && !paletteRef.current.contains(e.target as Node)) {
        setPaletteOpen(false);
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
      className="relative z-50 flex h-16 shrink-0 items-center gap-2 border-b border-border bg-card px-4 sm:gap-3 sm:px-6"
    >
      {/* 移动端菜单按钮 */}
      <button
        aria-label="打开导航"
        onClick={onOpenNav}
        className={cn(ICON_BTN, "lg:hidden")}
      >
        <Menu className="h-5 w-5" />
      </button>

      <div className="hidden items-center gap-2 text-small md:flex">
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

      {/* 搜索 —— md 及以上展开胶囊搜索框（§6.2 UI-09 胶囊）,窄屏折叠为图标 */}
      <div className="relative ml-auto hidden max-w-xs flex-1 md:block">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
        <input
          type="text"
          placeholder="搜索..."
          className="h-8 w-full rounded-full border border-input bg-card pl-9 pr-3 text-small text-foreground outline-none transition-[border-color,box-shadow] duration-200 placeholder:text-faint-foreground focus:border-ring focus:ring-1 focus:ring-ring/40"
        />
      </div>

      {/* 色相方案选择器 —— 运行时换色，无需重编译 */}
      {/* ml-auto 必须留在这儿：搜索框 md 以下是 hidden，靠它才能把右侧图标簇顶到右边 */}
      <div className="relative ml-auto shrink-0" ref={paletteRef}>
        <button
          aria-label="选择配色方案"
          onClick={() => setPaletteOpen((v) => !v)}
          className={ICON_BTN}
        >
          <Palette className="h-[18px] w-[18px]" />
        </button>
        {paletteOpen && (
          <div
            data-surface="overlay"
            className={cn(OVERLAY_PANEL, "w-56 py-1.5")}
          >
            <div className="px-3 py-1.5 text-caption font-medium uppercase tracking-wide text-muted-foreground">
              配色方案
            </div>
            {schemes.map((s) => {
              const active = s.key === scheme;
              return (
                <button
                  key={s.key}
                  onClick={() => {
                    setScheme(s.key);
                    setPaletteOpen(false);
                  }}
                  className={cn(
                    "flex w-full items-center gap-3 px-3 py-2 text-small transition-colors hover:bg-muted",
                    active ? "text-foreground" : "text-muted-foreground",
                  )}
                >
                  <span
                    className="relative h-5 w-5 shrink-0 overflow-hidden rounded-full border border-black/10"
                    style={{
                      background: `linear-gradient(135deg, hsl(${isDark ? s.swatch.dark : s.swatch.light}), hsl(${isDark ? s.swatch.dark : s.swatch.light}) 50%, hsl(${isDark ? s.tokens.dark.background : s.tokens.light.background}))`,
                    }}
                  >
                    {/* 玻璃方案：叠一层半透明白，暗示材质 */}
                    {s.defaultMaterial === "glass" && (
                      <span className="absolute inset-x-0 bottom-0 top-1/2 bg-white/55 backdrop-blur-[1px]" />
                    )}
                  </span>
                  <span className="flex-1 text-left">{s.name}</span>
                  {active && <Check className="h-4 w-4 text-primary" />}
                </button>
              );
            })}
            <div className="my-1.5 h-px bg-border" />
            <button
              onClick={() => setMaterial(isGlass ? "solid" : "glass")}
              className={cn(
                "flex w-full items-center gap-3 px-3 py-2 text-small transition-colors hover:bg-muted",
                isGlass ? "text-foreground" : "text-muted-foreground",
              )}
            >
              <Sparkles className="h-5 w-5 shrink-0" />
              <span className="flex-1 text-left">磨砂玻璃</span>
              {isGlass && <Check className="h-4 w-4 text-primary" />}
            </button>
          </div>
        )}
      </div>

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
              onClick={logout}
              className="flex w-full items-center gap-2.5 px-4 py-2.5 text-small text-destructive transition-colors hover:bg-destructive/10"
            >
              <LogOut className="h-4 w-4" />
              退出登录
            </button>
          </div>
        )}
      </div>
    </header>
  );
}
