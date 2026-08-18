"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { SWRProvider } from "@/lib/SWRProvider";
import { useAuth } from "@/lib/auth";

/** 主应用路由组布局：认证守卫 + 侧边栏 + 顶栏。 */
export default function MainLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const { token, ready, hydrate } = useAuth();

  // 客户端挂载后恢复会话
  useEffect(() => {
    hydrate();
  }, [hydrate]);

  // 未登录跳转登录页
  useEffect(() => {
    if (ready && !token) router.replace("/login");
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
