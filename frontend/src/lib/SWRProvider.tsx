"use client";

import { SWRConfig } from "swr";
import { swrConfig } from "./swr";

/**
 * 全局 SWR 配置挂载点。
 *
 * 此前 swr.ts 里的 swrConfig 是死代码（导出但从未挂到 SWRConfig），
 * 全站实际跑的是 SWR 库默认值，导致两个体感问题：
 *   1. keepPreviousData 默认 false —— 切项目/换查询 key 时数据瞬间变 undefined，
 *      页面掉回骨架屏闪一下，看着像"卡住"。
 *   2. revalidateOnFocus 默认 true —— 每次从别的窗口切回浏览器，
 *      当前页所有挂载中的 hook 全量重拉一遍。
 * 挂上后二者按 swrConfig 声明生效。
 */
export function SWRProvider({ children }: { children: React.ReactNode }) {
  return <SWRConfig value={swrConfig}>{children}</SWRConfig>;
}
