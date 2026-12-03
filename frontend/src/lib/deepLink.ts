"use client";

/**
 * 深链参数原语：读 ?record=12 / ?session=7 这类"直接打开某一条"的参数，并在同页内二次跳转时通知订阅者。
 *
 * 不用 next/navigation 的 useSearchParams：Next 14 静态预渲染下它强制外套 <Suspense>，代价太大（全仓用量保持 0）。
 * 需要自己的订阅通道：人已停在目标页时 router.push 只换 query、不重挂组件也不触发 popstate，
 * 所以 pushDeepLink 推完地址后显式 emit 一次。事件自带值、不回头读 location（router.push 异步，重读会读到旧地址）。
 */

import { useEffect, useState } from "react";

/** 从一段 query 串里取参数值。纯函数，可直接单测。 */
export function readParam(search: string, key: string): string | null {
  if (!search) return null;
  // URLSearchParams 自己能吃掉开头的 "?"，但显式去掉更好读
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const value = params.get(key);
  return value === null || value === "" ? null : value;
}

type Listener = (key: string, value: string | null) => void;
const listeners = new Set<Listener>();

/**
 * 订阅深链参数变更，返回退订函数。导出是为了让"emit 自带值"能在无 window 的 node 单测里锁住。
 */
export function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/**
 * 把某个深链参数的新值直接推给本页订阅者。传值而非重读（router.push 异步，重读会读到旧地址）。
 */
export function emit(key: string, value: string | null): void {
  listeners.forEach((fn) => fn(key, value));
}

/**
 * 订阅某个深链参数的当前值（没有则 null）。
 * SSR/预渲染无 window，初值给 null、挂载后再读实值（在 useState 初值里摸 window 会 hydration 报错）。
 */
export function useDeepLinkParam(key: string): string | null {
  const [value, setValue] = useState<string | null>(null);

  useEffect(() => {
    // 从地址读：挂载时（从别的页面跳进来走这条）与浏览器前进/后退时
    const fromUrl = () => setValue(readParam(window.location.search, key));
    fromUrl();
    const unsubscribe = subscribe((k, v) => {
      if (k === key) setValue(v);
    });
    window.addEventListener("popstate", fromUrl);
    return () => {
      unsubscribe();
      window.removeEventListener("popstate", fromUrl);
    };
  }, [key]);

  return value;
}

/** 跳到 `path?key=value` 并叫醒本页订阅者（已在该页时 push 不会重挂组件）。 */
export function pushDeepLink(
  push: (href: string) => void,
  path: string,
  key: string,
  value: string | number
): void {
  push(`${path}?${key}=${encodeURIComponent(String(value))}`);
  // 顺序无所谓：emit 不依赖地址是否已经换好，它自带值
  emit(key, String(value));
}
