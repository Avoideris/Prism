"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useAuth } from "@/lib/auth";

/**
 * 根路由 —— 按登录态分流。
 *
 * 原来是无条件 `push("/dashboard")`：未登录的人访问 `/` 会先闪一下 dashboard 骨架，
 * 等 401 拦截器把 token 清掉才被踢回 `/login`，白跳一趟。现在先恢复会话再决定去哪。
 *
 * 用 `replace` 而非 `push`：`/` 只是个分流点，留在历史里会让浏览器后退键在
 * `/` 与目标页之间来回弹。
 */
export default function Home() {
  const router = useRouter();
  const { ready, token, hydrate } = useAuth();

  useEffect(() => {
    hydrate();
  }, [hydrate]);

  useEffect(() => {
    if (!ready) return;
    router.replace(token ? "/dashboard" : "/login");
  }, [ready, token, router]);

  return null;
}
