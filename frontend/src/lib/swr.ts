"use client";

import useSWR, { mutate, SWRConfiguration } from "swr";
import api from "./api";

/**
 * 统一 SWR fetcher。后端两种格式：裸数据，或包装体 { code, message, data }。
 * 若是包装体则取 data，否则原样返回。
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

/* —— 分页 —— */

/**
 * 每页条数默认值，与后端 core/pagination.DEFAULT_PAGE_SIZE 对齐。
 * 真正生效以后端为准（响应里的 page_size 是截断后的实际值），Pagination 渲染回显值。
 */
export const DEFAULT_PAGE_SIZE = 20;

/**
 * 分页信封：与后端 app/schemas/common.py::PageOut 逐字对应。
 * total/pages 由后端给、前端不做除法。字段名 page_size（下划线）是线上契约，要驼峰在解构时改名。
 */
export interface PageEnvelope<T> {
  items: T[];
  /** 全量条数（不是本页条数）。 */
  total: number;
  /** 当前页码，1 起。 */
  page: number;
  /** 后端**实际**生效的每页条数：请求值超上限时这里是截断后的值。 */
  page_size: number;
  /** 总页数。`total === 0` 时为 **0**（不是 1）。 */
  pages: number;
}

/**
 * 判断响应体是不是分页信封。
 * 旧形状（{code, data: [...]}）会被解成数组、取 data.items 得 undefined 渲染成空列表；
 * 这种错必须响亮，不能静默成"没有数据"。
 */
export function isPageEnvelope(value: unknown): value is PageEnvelope<unknown> {
  if (typeof value !== "object" || value === null) return false;
  const o = value as Record<string, unknown>;
  return (
    Array.isArray(o.items) &&
    typeof o.total === "number" &&
    typeof o.page === "number" &&
    typeof o.page_size === "number" &&
    typeof o.pages === "number"
  );
}

/** 分页专用 fetcher：形状不对直接抛，不把"没接分页"伪装成"没有数据"。 */
export async function pagedFetcher<T>(url: string): Promise<PageEnvelope<T>> {
  const raw = await fetcher<unknown>(url);
  if (!isPageEnvelope(raw)) {
    throw new Error(
      `${url} 返回的不是分页信封（缺 items / total / page / page_size / pages）。` +
        `该端点可能还没接 §1.12d 的分页。`
    );
  }
  return raw as PageEnvelope<T>;
}

/**
 * 把一组参数拼成 query string（不含前导 ?）。列表请求的唯一拼接点。
 * 跳过 undefined/null/空串（空串会拼出 WHERE x='' 静默返回空）；值一律 trim；转义交给 URLSearchParams。
 */
/**
 * 查询串能接受的值类型，唯一一份（toQueryString 与 usePagedApi 的 extraQuery 共用）。
 * boolean 合法：后端认 "true"/"false"，且 false 会被发出去（与"不传"是两件事，供三态筛选）。
 */
export type QueryValue = string | number | boolean | undefined | null;

export function toQueryString(params: Record<string, QueryValue>): string {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (!text) continue;
    sp.set(key, text);
  }
  return sp.toString();
}

/**
 * 分页列表 hook。page/pageSize 进 SWR key，翻页是新请求且各页各自缓存；
 * 配合 keepPreviousData 翻页时旧数据留屏。page 的夹取交给后端。
 * extraQuery 先铺、page/page_size 后覆盖，故过滤条件里写 page 不会劫持分页。
 */
export function usePagedApi<T = unknown>(
  path: string | null,
  page: number,
  pageSize: number,
  extraQuery?: Record<string, QueryValue>,
  config?: SWRConfiguration
) {
  const key = path
    ? `${path}?${toQueryString({ ...extraQuery, page, page_size: pageSize })}`
    : null;
  return useSWR<PageEnvelope<T>>(key, pagedFetcher<T>, config);
}

/**
 * 让某个列表的所有页缓存失效（改完数据后调用）。
 * 分页后 key 带 ?query、裸路径匹配不上；这里按 key===path 或 startsWith(path+"?") 匹配，
 * 带 ? 是为了不误伤 /path/:id 详情缓存。
 */
export function invalidatePaged(path: string) {
  return mutate(
    (key) => typeof key === "string" && (key === path || key.startsWith(`${path}?`)),
    undefined,
    { revalidate: true }
  );
}
