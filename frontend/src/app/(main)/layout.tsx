"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { SWRProvider } from "@/lib/SWRProvider";
import { useAuth } from "@/lib/auth";

/** 主应用路由组布局：认证守卫 + 侧边栏 + 顶栏。 */
export default function MainLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  // 会话恢复由根布局的 SessionHydrator 统一触发，本布局只读 ready/token 做守卫。
  const { token, ready } = useAuth();

  // 未登录跳转登录页
  useEffect(() => {
    if (ready && !token) {
      // 带上当前路径作为 ?next=：登录后回到想去的页，而非一律 /dashboard。
      const here = window.location.pathname + window.location.search;
      router.replace(`/login?next=${encodeURIComponent(here)}`);
    }
  }, [ready, token, router]);

  if (!ready) {
    return (
      <div className="flex h-screen items-center justify-center text-muted-foreground">
        加载中…
      </div>
    );
  }
  if (!token) return null;

  return (
    <SWRProvider>
      <AppShell>{children}</AppShell>
    </SWRProvider>
  );
}
