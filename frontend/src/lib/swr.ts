"use client";

import useSWR, { mutate, SWRConfiguration } from "swr";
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

/* ============================================================
   分页（§1.12d）
   ============================================================ */

/**
 * 每页条数的默认值，与后端 `core/pagination.DEFAULT_PAGE_SIZE` 对齐。
 *
 * 前端**必须**有个默认值：不发 `page_size` 就发不出第一次请求。
 * 但真正生效的值以后端为准 —— 响应里的 `page_size` 是**后端实际用的那个**
 * （请求值超上限时是截断后的），所以 `Pagination` 渲染的必须是回显值而不是这里。
 */
export const DEFAULT_PAGE_SIZE = 20;

/**
 * 分页信封：与后端 `app/schemas/common.py::PageOut` 逐字对应。
 *
 * **`total` 与 `pages` 由后端给，前端一个除法都不做。**
 * `pages` 是 `ceil(total / page_size)` 的派生值 —— 前端自己算就有两种取整口径
 * （`ceil` 与 `//` 各写一遍），两边必然分岔。后端的唯一计算点是
 * `core/pagination.page_payload`。
 *
 * 字段名是 `page_size`（下划线），不是 `pageSize`：这是**线上契约**，
 * 与后端、与 OpenAPI 文档保持逐字一致比 JS 命名习惯重要。
 * 页面里要驼峰就在解构时改名（`const { page_size: pageSize } = data`）。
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
 * 判断一个响应体是不是分页信封。
 *
 * 存在的理由：`fetcher` 对 `{code, data}` 会解包、对裸对象原样返回 ——
 * 于是**旧形状**（`{code, message, data: [...]}`，即 §1.12d 之前那 50 条的数组）
 * 会被解成一个数组。拿 `data.items` 得到 `undefined`，页面渲染成空列表，
 * 看上去就是"库里没有数据"。这种错**必须响亮**，不能静默成空列表
 * ——与后端 `_clean_gate_records.py` 那个"形状不对就 return []"是同一个病。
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
 * 把一组参数拼成 query string（**不含**前导 `?`）。列表请求的唯一拼接点。
 *
 * 三条规矩，都是踩过的：
 * - **跳过 `undefined` / `null` / 空串**：`?outcome=`（值给空了）在 FastAPI 里是**空串
 *   而不是 None** —— 没有取值域校验的字段会拼出 `WHERE action = ''`，**静默返回空列表**，
 *   用户以为"这段时间没人做过这事"。所以"空"一律等于"不传"。
 *   后端 `api/v1/audit.py::_blank_to_none` 是同一语义的另一道闸（别的客户端也会发空值）。
 * - **值一律 `trim()`**：从输入框直接来的值带空格，`" admin"` 与 `"admin"` 是两个筛选条件。
 * - **转义交给 `URLSearchParams`**：路径里的 `/`、`&`、中文（如 `path=/api/v1/用户`）
 *   手拼必错，且错法是"请求发出去了、后端收到别的值"。
 */
/**
 * 查询串能接受的值类型 —— **唯一一份**。
 *
 * `toQueryString` 与 `usePagedApi` 的 `extraQuery` 都用它。分成两份的话，
 * 同一个值会出现"这个入口收、那个入口不收"（§1.12f 加 `gaps: boolean` 时就撞上了：
 * 报错位置还指向调用方，看不出是类型声明分了两处）。
 *
 * `boolean` 是合法的查询值：后端 `Query(None)` 的 `bool` 认 `"true"`/`"false"`，
 * 而 `String(true)` 正好给出这两个词。**刻意不收**：让调用方自己转字符串的话，
 * 迟早出现 `"True"` / `"1"` 这种同义不同形的写法，而后端对认不出的值只会静默忽略。
 * 注意 `false` **会被发出去**（`String(false)` = `"false"` 非空）——
 * 这正是"只看无缺口"这类三态筛选需要的：`false` 与"不传"是两件事。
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
 * 分页列表 hook。
 *
 * `page` / `pageSize` 进 SWR key，所以翻页是一次新请求、且每页各自缓存
 * （翻回上一页不会重新拉）。配合 `swrConfig.keepPreviousData`，
 * 翻页时旧数据留在屏幕上、不会闪成骨架屏。
 *
 * `page` 传 0 或负数**不**在这里夹取：夹取是后端 `PageParams` 的事，
 * 前端再夹一遍就是第二份实现（两边口径一分岔，"第几页"就有两个答案）。
 *
 * `extraQuery` 是列表自带的过滤条件（§1.12e 审计页）：它先铺、`page`/`page_size`
 * 后覆盖，所以**过滤条件里写 `page` 不会劫持分页**。空值由 `toQueryString` 丢掉。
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
 * 让某个列表的**所有页**缓存失效（改完数据后调用）。
 *
 * 为什么不直接 `mutate("/execution/records")`：分页之后 key 是
 * `/execution/records?page=1&page_size=20`，裸路径**匹配不上任何一条缓存**，
 * 于是"删了一条记录、列表没刷新"——而且不报错。这类"看着刷新了其实没有"
 * 的 bug 只在分页之后才出现，所以收口在这里，调用方不必知道 key 长什么样。
 *
 * 过滤条件是 `key === path || key.startsWith(path + "?")`：
 * 带 `?` 是为了不误伤 `/execution/records/5` 这种**详情**缓存（它按 id 各自缓存，
 * 刷新它要多打一次请求，而详情页自己会重取）。
 */
export function invalidatePaged(path: string) {
  return mutate(
    (key) => typeof key === "string" && (key === path || key.startsWith(`${path}?`)),
    undefined,
    { revalidate: true }
  );
}
