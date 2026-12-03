import api from "./api";

const SCREENSHOT_PATH = /^\/(?:uploads\/ui-screenshots|execution\/screenshots)\/([^/]+)$/;
const SAFE_FILENAME = /^[A-Za-z0-9][A-Za-z0-9._-]*\.png$/;

export function screenshotRequestPath(sourceUrl: string): string {
  const origin = typeof window === "undefined" ? "http://localhost" : window.location.origin;
  const parsed = new URL(sourceUrl, origin);
  if (parsed.origin !== origin) throw new Error("截图地址无效");
  const match = parsed.pathname.match(SCREENSHOT_PATH);
  const filename = match ? decodeURIComponent(match[1]) : "";
  if (!SAFE_FILENAME.test(filename)) throw new Error("截图地址无效");
  return `/execution/screenshots/${encodeURIComponent(filename)}`;
}

export async function fetchAuthenticatedScreenshot(sourceUrl: string): Promise<Blob> {
  return (await api.get<Blob>(screenshotRequestPath(sourceUrl), { responseType: "blob" })) as unknown as Blob;
}
