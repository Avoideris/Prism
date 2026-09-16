/** HTML 产物的隔离预处理：把产物脚本里的 localStorage 换成内存垫片。
 *
 * 从 app/(main)/ai/skills-artifacts/page.tsx 原样搬来，逻辑一行未改。
 * 与 xlsxParse / xmindParse 同列：纯字符串逻辑独立成模块，便于单测。
 */

const ARTIFACT_STORAGE_SHIM = `<script>
var __prismArtifactStorage = window.__prismArtifactStorage = (function () {
  var values = Object.create(null);
  return {
    getItem: function (key) {
      key = String(key);
      return Object.prototype.hasOwnProperty.call(values, key) ? values[key] : null;
    },
    setItem: function (key, value) {
      values[String(key)] = String(value);
    },
    removeItem: function (key) {
      delete values[String(key)];
    },
    clear: function () {
      values = Object.create(null);
    },
    key: function (index) {
      return Object.keys(values)[index] ?? null;
    },
    get length() {
      return Object.keys(values).length;
    }
  };
})();
</script>`;

export function prepareHtmlArtifact(source: string) {
  const rewritten = source.replace(
    /(<script\b[^>]*>)([\s\S]*?)(<\/script\s*>)/gi,
    (scriptTag, openingTag: string, scriptBody: string, closingTag: string) => {
      if (/\bsrc\s*=/i.test(openingTag)) return scriptTag;

      const storageSafeBody = scriptBody
        .replace(
          /\b(?:window|globalThis|self)\s*\.\s*localStorage\b/g,
          "window.__prismArtifactStorage"
        )
        .replace(
          /(^|[^\w$.])localStorage\b/g,
          "$1__prismArtifactStorage"
        );
      return `${openingTag}${storageSafeBody}${closingTag}`;
    }
  );

  const firstScript = rewritten.search(/<script\b/i);
  if (firstScript >= 0) {
    return `${rewritten.slice(0, firstScript)}${ARTIFACT_STORAGE_SHIM}${rewritten.slice(firstScript)}`;
  }

  const headEnd = rewritten.search(/<\/head\s*>/i);
  if (headEnd >= 0) {
    return `${rewritten.slice(0, headEnd)}${ARTIFACT_STORAGE_SHIM}${rewritten.slice(headEnd)}`;
  }

  return `${ARTIFACT_STORAGE_SHIM}${rewritten}`;
}
