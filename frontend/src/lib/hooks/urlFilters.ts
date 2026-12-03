"use client";

/**
 * 列表页筛选条件 ↔ URL query 同步（审计 / 用量 / 执行记录 / 报告四页共用）。
 * 提交时把草稿写进 URL，挂载时从 URL 恢复，避免刷新/分享/历史回退丢失筛选。
 *
 * 三个刻意的决定：
 * ① URL 存草稿值（startLocal）而非生效值（ISO），草稿⇄URL 无损往返；代价是跨时区分享随打开者本地时区。
 * ② 用 window.history.replaceState 而非 useSearchParams/router.replace（避开 Suspense 与路由生命周期）；replace 不留历史站。
 * ③ 只在挂载时读一次 URL，之后由 apply/reset 维护（避免两个真源互相同步）。
 */
import { useEffect, useState } from "react";

import { readParam } from "@/lib/deepLink";
import { toQueryString } from "@/lib/swr";

/**
 * 从 query 串按 empty 的键恢复草稿。纯函数。只认 empty 声明过的键，缺失/空串保持空草稿值。
 */
export function draftFromSearch<D extends Record<string, string>>(
  search: string,
  empty: D
): D {
  const draft = { ...empty };
  for (const key of Object.keys(empty)) {
    const value = readParam(search, key);
    if (value !== null) (draft as Record<string, string>)[key] = value;
  }
  return draft;
}

/** 草稿有没有任一非空键（决定"要不要拿 URL 覆盖初始空态"）。 */
export function hasAnyValue(draft: Record<string, string>): boolean {
  return Object.values(draft).some((v) => v.trim() !== "");
}

export interface UrlFiltersOptions<D extends Record<string, string>, F> {
  /** 空草稿。它的键集合同时就是参与 URL 同步的键集合。 */
  emptyDraft: D;
  /** 生效条件的空值（通常就是 `{}`）。 */
  emptyFilters: F;
  /** 草稿 → 生效条件（空串归一、时间转 ISO 都在这里，与各页原 apply 同一套）。 */
  toFilters: (draft: D) => F;
}

/**
 * 草稿/生效两态 + URL 同步。apply/reset 不回第 1 页（页码由页面自己 setPage(1)）。
 */
export function useUrlFilters<D extends Record<string, string>, F>({
  emptyDraft,
  emptyFilters,
  toFilters,
}: UrlFiltersOptions<D, F>) {
  const [draft, setDraft] = useState<D>(emptyDraft);
  const [filters, setFilters] = useState<F>(emptyFilters);

  // 挂载后从 URL 恢复。不能在 useState 初值里读 window（SSR 无它，会 hydration 报错）。
  useEffect(() => {
    const restored = draftFromSearch(window.location.search, emptyDraft);
    if (!hasAnyValue(restored)) return;
    setDraft(restored);
    setFilters(toFilters(restored));
    // 只跑一次：URL 是进来时的落点，之后由 apply/reset 维护（见文件头③）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function writeUrl(d: D) {
    const q = toQueryString(d);
    // replace 不留历史站；空草稿把 query 整个摘掉，不留裸 ?。
    window.history.replaceState(
      null,
      "",
      q ? `${window.location.pathname}?${q}` : window.location.pathname
    );
  }

  function apply() {
    setFilters(toFilters(draft));
    writeUrl(draft);
  }

  function reset() {
    setDraft(emptyDraft);
    setFilters(emptyFilters);
    writeUrl(emptyDraft);
  }

  return { draft, setDraft, filters, apply, reset };
}
