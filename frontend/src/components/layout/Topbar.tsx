"use client";

import { useState, useRef, useEffect } from "react";
import { usePathname } from "next/navigation";
import { Bell, Search, LogOut, ChevronDown, ChevronRight, UserCircle, Menu, Sun, Moon, Palette, Check, Sparkles, Cpu, Loader2 } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { useLLMConfigs, setDefaultLLMConfig, type MenuNode } from "@/lib/hooks";
import { useTheme } from "@/lib/useTheme";
import { cn } from "@/lib/utils";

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

/** 顶部栏：面包屑 + 全局搜索 + 主题切换 + 通知 + 用户菜单。响应式。 */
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
  const [modelOpen, setModelOpen] = useState(false);
  const [switchingModel, setSwitchingModel] = useState<number | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const paletteRef = useRef<HTMLDivElement>(null);
  const modelRef = useRef<HTMLDivElement>(null);

  // 快速切换用的模型清单：后端已按 priority 升序返回，序号即故障转移顺序
  const { data: llmConfigs } = useLLMConfigs();
  const enabledModels = (llmConfigs ?? []).filter((c) => c.enabled);
  const activeModel = enabledModels.find((c) => c.is_default) ?? null;

  async function handleSwitchModel(id: number) {
    setSwitchingModel(id);
    try {
      const res = await setDefaultLLMConfig(id);
      setModelOpen(false);
      if (res.message) {
        // 轻量反馈：切换是全局副作用，静默会让人不确定到底生效没有
        console.info(res.message);
      }
    } catch (e) {
      alert("切换失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSwitchingModel(null);
    }
  }

  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
      if (paletteRef.current && !paletteRef.current.contains(e.target as Node)) {
        setPaletteOpen(false);
      }
      if (modelRef.current && !modelRef.current.contains(e.target as Node)) {
        setModelOpen(false);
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
        className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground lg:hidden"
      >
        <Menu className="h-5 w-5" />
      </button>

      <div className="hidden items-center gap-2 text-body md:flex">
        {crumbs.map((c, i) => (
          <span key={i} className="flex items-center gap-2">
            {i > 0 && <ChevronRight className="h-3.5 w-3.5 text-faint-foreground" />}
            <span
              className={
                i === crumbs.length - 1
                  ? "text-foreground"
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
          className="h-8 w-full rounded-full border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-[border-color,box-shadow] duration-200 placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/15"
        />
      </div>

      {/* 当前模型快速切换（cc-switch 形态）—— 一键改默认模型，不必进配置页 */}
      <div className="relative ml-auto shrink-0" ref={modelRef}>
        <button
          aria-label="切换默认大模型"
          title={
            activeModel
              ? `当前默认：${activeModel.name} · ${activeModel.model}`
              : "尚未设置默认大模型"
          }
          onClick={() => setModelOpen((v) => !v)}
          className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <Cpu className="h-[18px] w-[18px]" />
          <span className="hidden max-w-28 truncate text-caption xl:inline">
            {activeModel?.name ?? "未设默认"}
          </span>
          <ChevronDown className="hidden h-3 w-3 xl:inline" />
        </button>
        {modelOpen && (
          <div
            data-surface="overlay"
            className="absolute right-0 top-full z-50 mt-2 w-72 overflow-hidden rounded-md border border-border bg-popover py-1.5"
          >
            <div className="px-3 py-1.5 text-caption font-medium uppercase tracking-wide text-muted-foreground">
              默认大模型
            </div>
            {enabledModels.length === 0 ? (
              <div className="px-3 py-3 text-small text-muted-foreground">
                还没有启用的模型配置，先去「Skills 市场 → 大模型配置」新增。
              </div>
            ) : (
              enabledModels.map((m, index) => {
                const active = m.is_default;
                return (
                  <button
                    key={m.id}
                    disabled={switchingModel !== null}
                    onClick={() => void handleSwitchModel(m.id)}
                    className={cn(
                      "flex w-full items-center gap-2.5 px-3 py-2 text-small transition-colors hover:bg-muted disabled:opacity-50",
                      active ? "text-foreground" : "text-muted-foreground",
                    )}
                  >
                    {/* 序号即故障转移顺序，与配置页表格一致 */}
                    <span className="w-4 shrink-0 text-caption tabular-nums text-faint-foreground">
                      {index + 1}
                    </span>
                    <span className="min-w-0 flex-1 text-left">
                      <span className="block truncate">{m.name}</span>
                      <span className="block truncate text-caption text-faint-foreground">
                        {m.provider} · {m.model}
                      </span>
                    </span>
                    {switchingModel === m.id ? (
                      <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
                    ) : active ? (
                      <Check className="h-4 w-4 shrink-0 text-primary" />
                    ) : null}
                  </button>
                );
              })
            )}
            <div className="my-1.5 h-px bg-border" />
            <p className="px-3 pb-1 text-caption text-faint-foreground">
              顺序即故障转移的尝试次序，可在 Skills 市场 → 大模型配置里调整。
            </p>
          </div>
        )}
      </div>

      {/* 色相方案选择器 —— 运行时换色，无需重编译 */}
      <div className="relative shrink-0" ref={paletteRef}>
        <button
          aria-label="选择配色方案"
          onClick={() => setPaletteOpen((v) => !v)}
          className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <Palette className="h-[18px] w-[18px]" />
        </button>
        {paletteOpen && (
          <div
            data-surface="overlay"
            className="absolute right-0 top-full z-50 mt-2 w-56 overflow-hidden rounded-md border border-border bg-popover py-1.5"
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
        className="shrink-0 rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
      >
        {isDark ? <Sun className="h-[18px] w-[18px]" /> : <Moon className="h-[18px] w-[18px]" />}
      </button>

      {/* 通知 */}
      <button
        aria-label="通知"
        className="relative shrink-0 rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
      >
        <Bell className="h-[18px] w-[18px]" />
        <span className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-vermilion" />
      </button>

      {/* 用户菜单 */}
      <div className="relative shrink-0" ref={menuRef}>
        <button
          onClick={() => setMenuOpen((v) => !v)}
          className="flex items-center gap-2 rounded-md p-1 pr-2 transition-colors hover:bg-muted"
        >
          <div className="flex h-7 w-7 items-center justify-center rounded-full bg-primary text-small font-medium text-primary-foreground">
            {initial}
          </div>
          <span className="hidden text-body text-foreground sm:inline">{displayName}</span>
          <ChevronDown className="h-4 w-4 text-muted-foreground" />
        </button>

        {menuOpen && (
          <div
            data-surface="overlay"
            className="absolute right-0 top-full z-50 mt-2 w-52 overflow-hidden rounded-md border border-border bg-popover py-1"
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
