"use client";

import { useEffect } from "react";
import { useAuth } from "@/lib/auth";

/**
 * 会话恢复的唯一触发点，挂在根布局。
 *
 * 原来 login / 根路由 / (main) 布局各写一遍 `useEffect(hydrate)`，三份重复、
 * 且顺序随路由挂载而变。收敛到这里后：根布局一挂载就恢复会话，各页只读 `ready`/`token`，
 * 不再各自触发恢复。渲染 null，不占布局。
 */
export function SessionHydrator() {
  const hydrate = useAuth((s) => s.hydrate);
  useEffect(() => {
    hydrate();
  }, [hydrate]);
  return null;
}
