// 从 lib/hooks.ts 拆分（2026-09-06）：跨域小助手。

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
