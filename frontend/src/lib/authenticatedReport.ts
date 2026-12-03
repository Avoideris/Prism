import api from "./api";

export function reportRequestPath(sourceUrl: string): string {
  const origin = typeof window === "undefined" ? "http://localhost" : window.location.origin;
  const parsed = new URL(sourceUrl, origin);
  if (parsed.origin !== origin || !/^\/html-reports\/.+\.html?$/i.test(parsed.pathname)) {
    throw new Error("报告地址无效");
  }
  return `/execution/report-html?path=${encodeURIComponent(parsed.pathname)}`;
}

export async function fetchAuthenticatedReport(sourceUrl: string): Promise<string> {
  const html = (await api.get<string>(reportRequestPath(sourceUrl), { responseType: "text" })) as unknown as string;
  if (typeof html !== "string") throw new Error("报告内容格式无效");
  return html;
}

function makePytestXhtmlSandboxCompatible(html: string): string {
  if (!/<div\s+id="data-container"\s+data-jsonblob=/i.test(html)) return html;

  return html.replace(/<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, (script) =>
    script.replace(/const possibleFilters = \[[\s\S]*?(?=module\.exports = \{\s*getVisible,)/g, (storage) => {
      const pushState = "window.history.pushState({}, null, unescape(url.href))";
      if (!storage.includes(pushState) || !storage.includes("sessionStorage.getItem('sortAsc')")) return storage;
      // Keep pytest-xhtml's state local to its storage module in the opaque iframe.
      return 'let previewUrl = "about:srcdoc";\nconst previewStorage = new Map();\n' + storage
        .replaceAll("window.location.href", "previewUrl")
        .replaceAll(pushState, "previewUrl = url.href")
        .replaceAll("sessionStorage.getItem(", "previewStorage.get(")
        .replaceAll("sessionStorage.setItem(", "previewStorage.set(")
        .replaceAll("previewStorage.get('sortAsc')", "previewStorage.get('sortAsc') ?? null")
        .replaceAll("previewStorage.get('collapsedIds')", "previewStorage.get('collapsedIds') ?? null");
    }),
  );
}

export function prepareReportSrcDoc(html: string, sourceUrl: string): string {
  const origin = typeof window === "undefined" ? "http://localhost" : window.location.origin;
  const source = new URL(sourceUrl, origin);
  source.pathname = source.pathname.slice(0, source.pathname.lastIndexOf("/") + 1);
  source.search = "";
  source.hash = "";
  const href = source.href.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
  const head = /<head\b[^>]*>/i;
  const safeHtml = makePytestXhtmlSandboxCompatible(html).replace(/<base\b[^>]*>/gi, "");
  return head.test(safeHtml)
    ? safeHtml.replace(head, (opening) => `${opening}<base href="${href}">`)
    : `<head><base href="${href}"></head>${safeHtml}`;
}
