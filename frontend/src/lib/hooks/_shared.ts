// 从 lib/hooks.ts 拆分（2026-09-06）：跨域小助手。

/** 导出格式（§1.12h 的 `?format=`）。csv 是默认且在 URL 里**不出现**（保持既有链接不变）。 */
export type ExportFormat = "csv" | "json";

/** blob → 触发浏览器保存。revoke 必须在 click 之后（撤早了下载会是空文件）。 */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/**
 * 下载一个导出端点（§1.12h 的 CSV / JSON 都走这里）。
 *
 * **刻意走 `fetch` 而不是 axios**（与 `hooks/reports.ts::downloadReport` 同一理由）：
 * 1. 响应拦截器统一 `return response.data`，`content-disposition` 这类响应头就没了
 *    —— 而文件名正是从那里来的；
 * 2. `responseType: "blob"` 下失败响应体也是 Blob，`apiErrorMessage` 只能拿到
 *    「未知错误」—— 而导出失败的原因（**超上限要缩小范围**、没权限）全在后端那句 message 里。
 *
 * 三个消费方（审计 / 用量 / 将来的执行记录）共用这一份：各写一遍就是把
 * "失败原因读不出来"那个坑复制三遍，而且第 2 条的坑不报错、只是提示变模糊。
 */
export async function downloadCsv(url: string, fallbackName: string): Promise<string> {
  const token =
    typeof window === "undefined" ? null : localStorage.getItem("atp_token");
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });

  if (!res.ok) {
    let message = `导出失败（HTTP ${res.status}）`;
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

  const disposition = res.headers.get("content-disposition");
  const matched = disposition ? /filename="?([^";]+)"?/i.exec(disposition) : null;
  const filename = matched ? matched[1].trim() : fallbackName;
  saveBlob(await res.blob(), filename);
  return filename;
}
