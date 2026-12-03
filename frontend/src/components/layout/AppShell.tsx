"use client";

import { useState } from "react";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";
import { useMyMenu, type MenuNode } from "@/lib/hooks";
import { navigation } from "@/config/navigation";

export function resolveMenuTree(remoteTree: MenuNode[] | undefined): MenuNode[] {
  return remoteTree ?? (navigation as unknown as MenuNode[]);
}

/** 应用外壳：AntD Pro 布局 —— 深色侧栏 + 白顶栏 + 浅灰内容底。
 *  xl+ 完整侧栏；lg–xl 图标折叠轨；<lg 抽屉。 */
export function AppShell({ children }: { children: React.ReactNode }) {
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const { data: remoteTree } = useMyMenu();
  const tree = resolveMenuTree(remoteTree);

  return (
    <div data-app-shell data-ui-frame="app-shell" className="flex h-screen overflow-hidden bg-background">
      {/* 桌面侧栏：一棵树通过 CSS 在 768–1199 px / ≥1200 px 两档展示 */}
      <div className="relative z-[1] hidden md:flex">
        <Sidebar tree={tree} responsive />
      </div>

      {/* 移动端侧栏 drawer（<768px）—— 遮罩不带 blur，避免与玻璃面叠双层模糊 */}
      {mobileNavOpen && (
        <div className="fixed inset-0 z-50 md:hidden">
          <div
            className="absolute inset-0 bg-foreground/25"
            onClick={() => setMobileNavOpen(false)}
          />
          <div className="absolute inset-y-0 left-0 w-64 shadow-e4">
            <Sidebar tree={tree} onNavigate={() => setMobileNavOpen(false)} />
          </div>
        </div>
      )}

      <div className="relative z-[1] flex flex-1 flex-col overflow-hidden">
        <Topbar tree={tree} onOpenNav={() => setMobileNavOpen(true)} />
        <main className="scrollbar-hover relative flex-1 overflow-y-auto bg-background">
          <div
            data-content
            className="mx-auto w-full max-w-pro px-3 pb-8 pt-5 sm:px-4 lg:px-6"
          >
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
