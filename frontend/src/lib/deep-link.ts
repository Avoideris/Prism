"use client";

/**
 * 深链参数原语：把 `?record=12` / `?session=7` 这类"从别处点进来，直接打开某一条"
 * 的参数读出来，并在同一页内二次跳转时也能收到通知。
 *
 * **为什么不用 `next/navigation` 的 `useSearchParams`**：Next 14 里静态预渲染的页面
 * 一调它就必须外套 `<Suspense>`，否则 `next build` 直接报
 * `missing-suspense-with-csr-bailout` 失败。为一个查询参数把执行记录页和对话页
 * 各拆成 wrapper + inner 两层，代价远大于这几十行。全仓此前对
 * `useSearchParams` 的使用次数是 0，本文件维持这个状态。
 *
 * **为什么需要自己的订阅通道**：人已经停在目标页时，`router.push` 只换 query
 * **不会重挂组件**，也不触发 `popstate`（那是浏览器前进/后退才发的）。只靠挂载
 * 时读一次的话，铃铛里点第二条通知就毫无反应。所以 {@link pushDeepLink} 推完
 * 地址后显式 {@link emit} 一次，把订阅者的值直接顶上去。
 *
 * **事件必须自带值，不能让订阅者回头去读 `window.location`**：`router.push` 是
 * 异步的，推完那一刻地址还是旧的。早先版本 emit 后让订阅者重读 location，读回来
 * 的是上一条通知的 id → 值没变 → 什么也不发生；等地址真换好时又没人再叫醒它。
 * 症状很刁：**地址栏明明变了，弹窗却不开**，而且只在"已经停在目标页"这一种路径上犯。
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
 * 订阅深链参数变更，返回退订函数。{@link useDeepLinkParam} 内部用它；
 * 导出是为了让"emit 自带值、不回头读 location"这条能在 node 环境的单测里锁住
 * （那里根本没有 `window`，读 location 会直接炸）。
 */
export function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/**
 * 把某个深链参数的新值直接推给本页订阅者。
 *
 * 传值而不是传"去重读一次"，理由见文件头：`router.push` 异步，重读会读到旧地址。
 */
export function emit(key: string, value: string | null): void {
  listeners.forEach((fn) => fn(key, value));
}

/**
 * 订阅某个深链参数的当前值（没有则 `null`）。
 *
 * SSR / 预渲染阶段没有 `window`，初值给 `null`，挂载后的第一个 effect 再读实值——
 * 直接在 `useState` 初始化里摸 `window` 会导致服务端与客户端首帧不一致而 hydration 报错。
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
