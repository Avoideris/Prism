/**
 * 发送前的「请求地址」预览拼接（展示用）：占位符原样保留，渲染只在后端发生。
 * 发送后那块显示后端回声（ApiDebugResult.request.url），两块并排是为让人看见「写的」与「实际发的」差在哪。
 * 抽成纯函数以便单测边界：path 自带 ?、空 key 不进 query、无环境时 path 不完整。
 */

/** 与 `components/api-editor/model` 的 KVRow 兼容的最小形状（避免为预览引入类型依赖）。 */
export interface QueryRow {
  key: string;
  value?: string;
  enabled?: boolean;
}

export interface ComposedUrl {
  /** 拼好的展示地址；不完整时仍给出能看的部分 */
  url: string;
  /** 非空即在界面上以警示色提示；不阻止发送（后端才是权威） */
  warning: string;
}

/**
 * 「地址已能独立定位资源」的判据，与后端 runner/varsub._SCHEME 逐字一致。
 * 要求 ://（localhost:3088/api、C:/x 不算绝对地址）；不限定 http/https（file:// 是真实用法）；锚在开头。
 */
const ABSOLUTE_URL = /^[a-zA-Z][a-zA-Z0-9+.\-]*:\/\//;


/**
 * 地址是否已能独立定位资源（执行时不再拼 base_url）。
 * 导出它是让界面说明文案与 composeDebugUrl 内部判断同源，避免文案与结果各说各话。
 */
export function isAbsoluteUrl(text: string | null | undefined): boolean {
  return ABSOLUTE_URL.test((text ?? "").trim());
}


/**
 * 拼出预览地址。
 *
 * @param path    接口路径。以 http(s) 开头视为完整 URL，此时忽略 baseUrl（与后端同口径）。
 * @param baseUrl 所选环境的 base_url，没选环境传空串。
 * @param rows    query 参数行。
 */
export function composeDebugUrl(
  path: string,
  baseUrl: string,
  rows: QueryRow[] = []
): ComposedUrl {
  const p = (path ?? "").trim();
  const base = (baseUrl ?? "").trim().replace(/\/+$/, "");
  const absolute = ABSOLUTE_URL.test(p);

  let warning = "";
  if (!p) {
    warning = "请填写接口路径";
  } else if (!absolute && !base) {
    // 后端此时拿空前缀去发，httpx 报的 "missing http://" 对用户没指向性，这里提前说清。
    warning = "没有选择环境，路径需要写成含 http(s):// 的完整地址";
  }

  // query：跳过空 key（与后端 core/kv.parse_kv_map 同口径）；enabled===false 也跳过。
  const query = rows
    .filter((r) => r.enabled !== false && (r.key ?? "").trim())
    .map((r) => `${(r.key ?? "").trim()}=${r.value ?? ""}`)
    .join("&");

  // 拼接口径与后端 varsub.join_base_url 逐条对齐：绝对地址原样 → 没选环境返回 path →
  // 空 path 只给 base → 否则两边各去一次斜杠再补一个（避免 base+p 粘连出 .../api/v1users）。
  let url = absolute
    ? p
    : !base
      ? p
      : !p
        ? base
        : `${base}/${p.replace(/^\/+/, "")}`;
  if (query) {
    // path 里已经带了 `?` 就用 `&` 续上，否则会拼出第二个问号（那种地址服务端解不出参数）
    url += (url.includes("?") ? "&" : "?") + query;
  }
  return { url, warning };
}

/** 文本里是否含占位符（`${...}` 或 `{{...}}`）。用于给预览加一句"发送时会被替换"。 */
export function hasPlaceholder(...texts: (string | null | undefined)[]): boolean {
  return texts.some((t) => !!t && (/\$\{[^}]*\}/.test(t) || /\{\{[^}]*\}\}/.test(t)));
}
