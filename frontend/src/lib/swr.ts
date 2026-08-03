"use client";

import useSWR, { SWRConfiguration } from "swr";
import api from "./api";

/**
 * 统一 SWR fetcher。
 *
 * 后端响应有两种格式：
 *   1. 裸数据：数组或对象（projects、design/apis 等 response_model 返回）
 *   2. 包装体：{ code, message, data }（dashboard 等手写返回）
 * 这里统一解包：若是包装体则取 data，否则原样返回。
 */
export async function fetcher<T = unknown>(url: string): Promise<T> {
  // api 的响应拦截器已返回 response.data
  const raw = (await api.get(url)) as unknown;
  if (
    raw &&
    typeof raw === "object" &&
    "code" in raw &&
    "data" in raw &&
    !Array.isArray(raw)
  ) {
    return (raw as { data: T }).data;
  }
  return raw as T;
}

/** 默认 SWR 配置：聚焦去抖 + 失败重试。 */
export const swrConfig: SWRConfiguration = {
  fetcher,
  revalidateOnFocus: false,
  dedupingInterval: 3000,
  errorRetryCount: 1,
  keepPreviousData: true,
};

/** 便捷 hook：带默认解包的 useSWR。 */
export function useApi<T = unknown>(key: string | null, config?: SWRConfiguration) {
  return useSWR<T>(key, fetcher, config);
}
