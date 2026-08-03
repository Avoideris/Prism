"use client";

import { useState } from "react";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";

/** 应用外壳：响应式容器 + 纯色背景 + 移动端侧栏 drawer。 */
export function AppShell({ children }: { children: React.ReactNode }) {
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  return (
    <div data-app-shell className="flex h-screen overflow-hidden bg-background">
      {/* 桌面常驻侧栏（lg 及以上） */}
      <div className="relative z-[1] hidden lg:flex">
        <Sidebar />
      </div>

      {/* 移动端侧栏 drawer（<lg） */}
      {mobileNavOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div
            className="absolute inset-0 bg-foreground/30 backdrop-blur-sm"
            onClick={() => setMobileNavOpen(false)}
          />
          <div className="absolute inset-y-0 left-0 w-64 shadow">
            <Sidebar onNavigate={() => setMobileNavOpen(false)} />
          </div>
        </div>
      )}

      <div className="relative z-[1] flex flex-1 flex-col overflow-hidden">
        <Topbar onOpenNav={() => setMobileNavOpen(true)} />
        <main className="relative flex-1 overflow-y-auto bg-background">
          <div
            data-content
            className="mx-auto w-full max-w-editorial px-5 pb-12 pt-7 sm:px-8 sm:pb-14 sm:pt-9 lg:px-10 lg:pb-16 lg:pt-12 xl:px-16"
          >
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
