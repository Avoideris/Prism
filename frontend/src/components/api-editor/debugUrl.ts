/**
 * 发送前的「请求地址」预览拼接。
 *
 * 这是**发送前**的展示用地址：占位符（`${字段名}` / 内置函数）原样保留，因为渲染只发生在
 * 后端。发送后那一块显示的是后端回声（`ApiDebugResult.request.url`），与这里不是同一个值
 * —— 两块并排放正是为了让人看见「我写的」和「实际发出去的」差在哪。
 *
 * 抽成纯函数是为了能单测三种边界：path 自带 `?`、空 key 不进 query、无环境时 path 不完整。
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
 * 「这个地址已经能独立定位资源」的判据，与后端 `runner/varsub._SCHEME` 逐字一致。
 *
 * 三处细节都是故意的：
 * - 要求 `://`：`localhost:3088/api` 与 `C:/x` 不是绝对地址（`urlsplit` 会把它们的
 *   scheme 判成 `localhost` / `c`，那种判法会让这类写法跳过 base_url 拼接）。
 * - 不限定 http/https：UI 用例拿 `file:///C:/x.html` 当起始页是真实用法，执行侧
 *   不会给它拼 base_url，预览也就不能拼，否则这里显示的地址和实际发出的不是一回事。
 * - 锚在开头：`/redirect?to=http://x` 是相对路径。
 */
const ABSOLUTE_URL = /^[a-zA-Z][a-zA-Z0-9+.\-]*:\/\//;


/**
 * 地址是否已能独立定位资源（即执行时不会再拼 base_url）。
 *
 * 导出它是为了让界面上的说明文案跟着同一个判据走：预览区要写「已是完整地址，
 * 执行时不拼接环境」，而那句话的真假必须与 `composeDebugUrl` 内部的判断同源，
 * 否则文案和拼接结果会各说各话。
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
    // 后端此时会拿空前缀去发，httpx 报的是 "Request URL is missing an 'http://'"，
    // 那句话对着界面上的人毫无指向性，所以在这里提前说清楚。
    warning = "没有选择环境，路径需要写成含 http(s):// 的完整地址";
  }

  // query：跳过空 key（与后端 core/kv.parse_kv_map 同口径——编辑器里那一行空白占位行
  // 不该拼出 `=` 这种空参数）。`enabled === false` 也跳过，给将来的启停勾选留位。
  const query = rows
    .filter((r) => r.enabled !== false && (r.key ?? "").trim())
    .map((r) => `${(r.key ?? "").trim()}=${r.value ?? ""}`)
    .join("&");

  // 拼接口径与后端 varsub.join_base_url 逐条对齐，包括分支顺序：
  // 绝对地址原样 → 没选环境时原样返回 path（让 warning 去说该去哪儿补）→
  // 空 path 只给 base → 否则两边各去一次斜杠再补一个。
  // 最后那条是修掉的粘连：裸 `base + p` 在 p 不带前导斜杠时拼出 `https://a.com/api/v1users`。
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
