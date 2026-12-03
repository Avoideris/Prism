// Report hooks.
import api from "../api";
import { DEFAULT_PAGE_SIZE, invalidatePaged, toQueryString, usePagedApi } from "../swr";
import { saveBlob, type ExportFormat } from "./_shared";

// ==================== 报告管理 ====================
export interface ReportItem {
  id: number;
  record_id: number;
  /** 对应的执行记录是否还在。false = 孤儿报告，磁盘产物已随记录一起被删，点开必然 404。 */
  record_exists?: boolean;
  report_type: string;
  report_path: string | null;
  name: string | null;
  status: string | null;
  total: number;
  passed: number;
  failed: number;
  pass_rate: number;
  duration_ms: number;
  created_at: string | null;
}

/** 报告列表（分页）。返回 PageEnvelope<ReportItem>，调用方自取 items（摊平会丢 total/pages）。 */
export function useReports(
  filters: ReportFilters = {},
  page = 1,
  pageSize = DEFAULT_PAGE_SIZE
) {
  return usePagedApi<ReportItem>("/reports", page, pageSize, { ...filters });
}

/* —— 过滤 —— */

/**
 * 报告类型取值域——落库的那一套，与后端 core/exec_vocab.py::REPORT_TYPES 相等。
 * 与"生成报告"的可选值不同：生成侧能传 html，但落库前会翻译成 xhtml/builtin，故库里没有 html。
 */
export const REPORT_TYPE_OPTIONS = [
  "json",
  "allure",
  "xhtml",
  "builtin",
  "native_html",
] as const;

/**
 * 报告列表的过滤条件。字段名与后端查询参数逐字一致。
 * 时间字段是已带时区的 ISO 串（见 `hooks/audit.ts::toIsoFromLocalInput`）。
 */
export interface ReportFilters {
  report_type?: string;
  record_id?: number;
  start?: string;
  end?: string;
}

/** 参与"筛选了几个条件"计数的键。 */
const REPORT_FILTER_KEYS: (keyof ReportFilters)[] = [
  "report_type",
  "record_id",
  "start",
  "end",
];

/** 实际生效的筛选条件个数（空值不算；`record_id` 是数字，0 也算"填了"）。 */
export function activeReportFilterCount(filters: ReportFilters): number {
  return REPORT_FILTER_KEYS.filter((k) => {
    const v = filters[k];
    if (v === undefined || v === null) return false;
    if (typeof v === "string") return v.trim() !== "";
    return true;
  }).length;
}

/**
 * 导出的 URL（§1.12h）。**不带 `page` / `page_size`** —— 导出的是"当前筛选下的全部匹配行"。
 *
 * 与 `useReports` 共用同一个 `filters` 对象，所以导出与列表必然同源。
 */
export function buildReportsExportUrl(
  filters: ReportFilters,
  format: ExportFormat = "csv"
): string {
  const q = toQueryString({ ...filters, ...(format === "csv" ? {} : { format }) });
  return `/api/v1/reports/export${q ? `?${q}` : ""}`;
}

/** 报告列表改过数据后调用：让**所有页**的缓存失效。 */
export function invalidateReports() {
  return invalidatePaged("/reports");
}

export async function generateReport(recordId: number, reportType = "json") {
  const res = (await api.post("/reports/generate", {
    record_id: recordId,
    report_type: reportType,
  })) as { code: number; data: { id: number; summary: Record<string, unknown> } };
  await invalidateReports();
  return res.data;
}

/** Allure 报告信息（来自后端 /reports/allure）。 */
export interface AllureInfo {
  results_dir?: string;
  /** 源：执行期真结果 vs 按日志重建 */
  source?: "pytest-results" | "reconstructed-from-logs";
  result_count?: number;
  /** 本机是否有可用 JRE（allure CLI 依赖） */
  java?: boolean;
  /** 是否产出了可打开的 index.html（含非官方降级预览页） */
  html_generated?: boolean;
  /** 是否为真·官方 Allure（false=降级预览页，不冒充） */
  html_official?: boolean;
  html_reason?: string;
  html_url?: string | null;
}

export async function generateAllure(recordId: number) {
  const res = (await api.post("/reports/allure", {
    record_id: recordId,
  })) as {
    code: number;
    message: string;
    data: { id: number; summary: Record<string, unknown>; allure: AllureInfo };
  };
  await invalidateReports();
  // 把后端那句据实分档的 message 一并带出（官方/预览/真结果/重建都在里头）
  return { ...res.data, message: res.message };
}

export async function getReportDetail(id: number) {
  return (await api.get(`/reports/${id}`)) as {
    code: number;
    data: {
      id: number;
      record_id: number;
      report_type: string;
      summary: Record<string, unknown>;
      created_at: string | null;
    };
  };
}

export async function deleteReport(id: number) {
  await api.delete(`/reports/${id}`);
  await invalidateReports();
}

/** 报告下载回执：文件名 + 截图三态计数（打包时才有意义）。 */
export interface ReportDownloadResult {
  filename: string;
  /** 随包本地化的截图张数 */
  shotsCopied: number;
  /** 未能随包带走的截图处数（文件已不在磁盘，或引用越界被拒） */
  shotsMissing: number;
  /** 包内入口文件（allure 为 index.html；没有则空串） */
  entry: string;
}


/** 下载报告：mode="file" 取本体，mode="package" 取离线 zip。
 * 走 fetch 而非 axios：拦截器会吞掉自定义响应头（截图三态计数），且 blob 下失败响应体也是 Blob、拿不到后端 message。
 */
export async function downloadReport(
  id: number,
  mode: "file" | "package" = "file",
): Promise<ReportDownloadResult> {
  const token =
    typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(
    `/api/v1/reports/${id}/${mode === "package" ? "package" : "download"}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : undefined },
  );

  if (!res.ok) {
    let message = `下载失败（HTTP ${res.status}）`;
    try {
      const body = (await res.json()) as { message?: unknown; detail?: unknown };
      for (const candidate of [body?.message, body?.detail]) {
        if (typeof candidate === "string" && candidate.trim()) {
          message = candidate;
          break;
        }
      }
    } catch {
      // 不是 JSON（例如代理层的 HTML 错误页）就保留 HTTP 状态那句
    }
    throw new Error(message);
  }

  const fallback = `prism-report-${id}.${mode === "package" ? "zip" : "html"}`;
  const disposition = res.headers.get("content-disposition");
  const matched = disposition ? /filename="?([^";]+)"?/i.exec(disposition) : null;
  const filename = matched ? matched[1].trim() : fallback;
  saveBlob(await res.blob(), filename);
  return {
    filename,
    shotsCopied: Number(res.headers.get("x-prism-shots-copied") ?? 0),
    shotsMissing: Number(res.headers.get("x-prism-shots-missing") ?? 0),
    entry: res.headers.get("x-prism-package-entry") ?? "",
  };
}
