/**
 * 用例编辑器的类型与 JSON 边界转换。
 * 后端 CaseOut 的 request/assertions/ui_steps/pre_dependencies 是 JSON 字符串，前端内存用对象，转换集中在这里。
 * 提取器（Extractor）只在接口资产上维护（§5.35 单源）；类型放这里仅因 api-editor 复用。
 */

// ==================== 后端载荷 ====================

/** 后端 CaseOut 的 TS 镜像。 */
export interface CaseApiPayload {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string | null;
  url: string | null;
  api_id: number | null;
  request: string | null;
  assertions: string | null;
  ui_steps: string | null;
  script_source: string | null;
  api_steps: string | null;
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
  post_language: string;
  post_script: string | null;
  post_dependencies: string | null;
  post_db_conn_id: number | null;
  db_conn_id: number | null;
  /** 显式绑定的参数化数据集（§3.7）；null = 不绑定，退回 `${}` 隐式兜底 */
  param_dataset_id: number | null;
  /** 要跑的数据行 id，JSON int 数组文本；null/空 = 该数据集全部行 */
  param_row_ids: string | null;
  created_at?: string;
}

// ==================== 内存态 ====================

export interface Assertion {
  type: string;
  expected: string | number;
  expr?: string;
  /** 数据库断言专用：要跑的 SQL（取首行首列标量值）。 */
  sql?: string;
  /** 数据库断言比较运算：eq / gt / lt，默认 eq。 */
  op?: string;
}

/** 提取来源，必须与后端 api_runner.ApiCaseRunner.EXTRACT_SOURCES 逐字对应。 */
export type ExtractSource =
  | "body"
  | "raw"
  | "regex"
  | "header"
  | "cookie"
  | "status"
  | "elapsed";

/**
 * 响应提取器。只挂在接口资产上，用例侧不维护。
 * source 省略时后端按 body 处理（老数据只有 name/expr），故可选。
 */
export interface Extractor {
  name: string;
  source?: ExtractSource;
  expr: string;
  scope?: "temp" | "global";
}

export interface Dependency {
  name: string;
  version: string;
}

export interface UiStep {
  title?: string;
  action: string;
  page_id?: number | null;
  element_id: number | null;
  /**
   * 内联选择器：element_id 为空时才生效（元素引用永远优先）。类型复用元素那套受控枚举，
   * 后端 ui_runner.inline_locator 用同一个 _build_locator。
   */
  selector_type?: string;
  selector?: string;
  slider?: {
    track_selector: string;
    success_selector: string;
    success_state: "hidden" | "visible";
    background_selector?: string;
    piece_selector?: string;
    min_confidence?: number;
    offset_px?: number;
    refresh_selector?: string;
    max_refreshes?: number;
  };
  value: string;
  timeout_ms?: number;
  continue_on_failure?: boolean;
  /** capture_api 步骤的提取规则：抓到接口后用 JSONPath 抽字段存成变量。 */
  extractors?: { name: string; jsonpath: string }[];
  /** 历史数据兼容；新 UI 已改为 expect_* 动作，不再新增独立断言。 */
  assertions?: UiAssertion[];
}

export interface UiAssertion {
  type: string;
  expected?: string;
  page_id?: number | null;
  element_id?: number | null;
}

export interface RequestPayload {
  headers: Record<string, string>;
  params: Record<string, string>;
  /** body 以字符串保存，直接喂给 Monaco 编辑；保存时原样写回 JSON。 */
  body: string;
}

/** 详情页的内存态。 */
export interface CaseDraft {
  id: number;
  project_id: number;
  name: string;
  case_type: string;
  method: string;
  url: string;
  api_id: number | null;
  request: RequestPayload;
  assertions: Assertion[];
  ui_steps: UiStep[];
  script_source: string;
  api_steps: ApiStep[];
  pre_language: string;
  pre_script: string;
  pre_ref_case_id: number | null;
  pre_dependencies: Dependency[];
  /** 数据库断言目标库（用例级绑定，db 类型断言据此连被测库跑 SQL）。 */
  db_conn_id: number | null;
  /** 后置处理（Teardown）：用例结束后清理脏数据。语言可为 sql 走清理 SQL，或 python/js 走脚本。 */
  post_language: string;
  post_script: string;
  post_dependencies: Dependency[];
  /** 后置清理目标库：post_language=sql 时据此连库执行清理 SQL。 */
  post_db_conn_id: number | null;
  /** 显式绑定的参数化数据集（§3.7）：绑定后该用例每行数据摊成一个 pytest 测试项。 */
  param_dataset_id: number | null;
  /** 勾选要跑的数据行 id；空数组 = 该数据集全部行（保存时写 null）。 */
  param_row_ids: number[];
}

/** 接口步骤：一个有序步骤引用一个「接口管理」接口，自带断言。 */
export interface ApiStep {
  /** 步骤展示名（可选）。 */
  title?: string;
  /** One ordered step references one API. Batch selection creates multiple steps. */
  api_id: number | null;
  /** Legacy payload support; parseCase expands this into single-API steps. */
  api_ids?: number[];
  /** 可选请求覆盖：method/url/headers/params/body，覆盖引用接口模板（headers/params 合并，其余替换）。 */
  request?: {
    method?: string;
    url?: string;
    headers?: Record<string, string>;
    params?: Record<string, string>;
    body?: string;
  };
  /** 本步骤专属断言（结构同用例级 Assertion）。 */
  assertions?: Assertion[];
  // 提取器刻意不在步骤上：只在被引用的接口资产上维护（§5.35 单源）。这里留字段"以后再接"也不行——
  // 执行器不读它，界面上却像配了就生效，见 backend/tests/test_extractors.py。
}

// ==================== 常量 ====================

/**
 * 断言类型。value 必须与后端 api_runner._assert 的分支逐字对应。
 * needsExpr 决定界面是否显示 JSONPath/正则输入框。
 */
export const ASSERTION_TYPES = [
  { value: "status_code", label: "状态码等于", needsExpr: false },
  { value: "contains", label: "响应包含", needsExpr: false },
  { value: "jsonpath", label: "JSONPath 等于", needsExpr: true },
  { value: "gt", label: "JSONPath 大于", needsExpr: true },
  { value: "lt", label: "JSONPath 小于", needsExpr: true },
  { value: "regex", label: "正则匹配", needsExpr: false },
  { value: "rt_lt", label: "响应时间小于(ms)", needsExpr: false },
  { value: "db", label: "数据库断言", needsExpr: false },
];

/** 数据库断言比较运算（与后端 api_runner._assert_db 对应）。 */
export const DB_ASSERT_OPS = [
  { value: "eq", label: "等于" },
  { value: "gt", label: "大于" },
  { value: "lt", label: "小于" },
];

/** 一种提取来源的界面元数据。 */
export interface ExtractSourceMeta {
  value: ExtractSource;
  label: string;
  /** false = 该来源不需要表达式（状态码/耗时/整段原文），输入框禁用。 */
  needsExpr: boolean;
  placeholder?: string;
  /** 选中后显示的一行写法提示。 */
  hint: string;
}

/**
 * 提取来源清单。value 必须与后端 api_runner.ApiCaseRunner.EXTRACT_SOURCES 逐字对应
 * （test_extractors.py 读本文件断言两边同集合：漏配则界面选不到该来源）。
 */
export const EXTRACT_SOURCES: ExtractSourceMeta[] = [
  {
    value: "body",
    label: "响应体 (JSONPath)",
    needsExpr: true,
    placeholder: "$.data.token",
    hint: "从 $ 开始：$.data.token、$.list[0].id、$.list[-1].id；键名自带点用 $.data['a.b']",
  },
  {
    value: "raw",
    label: "响应原文",
    needsExpr: false,
    hint: "整个响应体按文本取，不解析 JSON（响应不是 JSON 时用这个）",
  },
  {
    value: "regex",
    label: "正则",
    needsExpr: true,
    placeholder: '"token":\\s*"(\\w+)"',
    hint: "在响应原文上匹配；写了括号取第 1 个捕获组，没写则取整段命中",
  },
  {
    value: "header",
    label: "响应头",
    needsExpr: true,
    placeholder: "Authorization",
    hint: "填头名即可，大小写不敏感",
  },
  {
    value: "cookie",
    label: "Cookie",
    needsExpr: true,
    placeholder: "sessionid",
    hint: "填 Cookie 名，大小写敏感（多条 Set-Cookie 都能取到）",
  },
  { value: "status", label: "状态码", needsExpr: false, hint: "本次响应的 HTTP 状态码" },
  { value: "elapsed", label: "响应耗时", needsExpr: false, hint: "本次请求耗时，单位毫秒" },
];

/** UI 步骤动作的元数据。value 必须与后端 runner/ui_runner.py 的分支逐字对应。 */
export interface UiActionMeta {
  value: string;
  label: string;
  /** 是否显示值输入框。 */
  needsValue: boolean;
  /** 是否必须选元素（决定元素/页面下拉是否出现）。 */
  needsElement: boolean;
  /** 元素可选：给了就作用在元素上，不给则退到页面级（目前只有「按键」）。 */
  optionalElement?: boolean;
  /** 值输入框的标签与占位；不给则用通用文案。 */
  valueLabel?: string;
  valuePlaceholder?: string;
  /** 给定时值输入框渲染成下拉，省得手打 true/false 打错。 */
  valueOptions?: { value: string; label: string }[];
  /** 只能选接口类型元素（element_kind='api'）。capture_api 专用。 */
  apiElement?: boolean;
}

/** UI 步骤动作。needsValue 决定是否显示值输入框。 */
export const UI_ACTIONS: UiActionMeta[] = [
  {
    value: "goto",
    label: "打开页面",
    needsValue: true,
    needsElement: false,
    valueLabel: "页面地址",
    valuePlaceholder: "例如：/login 或 https://example.com/login",
  },
  { value: "reload", label: "刷新当前页面", needsValue: false, needsElement: false },
  { value: "click", label: "点击", needsValue: false, needsElement: true },
  { value: "dblclick", label: "双击", needsValue: false, needsElement: true },
  { value: "fill", label: "输入", needsValue: true, needsElement: true, valueLabel: "输入内容" },
  { value: "clear", label: "清空", needsValue: false, needsElement: true },
  { value: "hover", label: "悬停", needsValue: false, needsElement: true },
  { value: "slide_drag", label: "滑动验证 · 拖到终点", needsValue: false, needsElement: false, optionalElement: true },
  { value: "slide_gap", label: "滑动验证 · 识别缺口", needsValue: false, needsElement: false, optionalElement: true },
  {
    value: "scroll",
    label: "滚动",
    needsValue: true,
    needsElement: false,
    // 选了元素就滚到该元素可见；不选则按像素整页滚轮 —— 录制器两种都会生成。
    optionalElement: true,
    valueLabel: "滚动像素（dx,dy）",
    valuePlaceholder: "例如：0,500（选了元素可留空）",
  },
  {
    value: "capture_api",
    label: "抓取接口",
    needsValue: false,
    needsElement: true,
    // 只能选「接口」类型元素：执行时抓页面发出的匹配请求并提取返回数据存成变量。
    apiElement: true,
  },
  {
    value: "press",
    label: "按键",
    needsValue: true,
    needsElement: false,
    // 选了元素就对该元素按键，不选则走全局键盘 —— 录制器两种都会生成。
    optionalElement: true,
    valueLabel: "按键名",
    valuePlaceholder: "例如：Enter / Tab / Control+A",
  },
  {
    value: "set_checked",
    label: "勾选/取消勾选",
    needsValue: true,
    needsElement: true,
    valueLabel: "目标状态",
    valueOptions: [
      { value: "true", label: "勾选" },
      { value: "false", label: "取消勾选" },
    ],
  },
  {
    value: "select_option",
    label: "下拉选择",
    needsValue: true,
    needsElement: true,
    valueLabel: "选项",
    valuePlaceholder: "填 option 的 value 或可见文本；多选用英文逗号分隔",
  },
  {
    value: "wait",
    label: "等待(ms)",
    needsValue: true,
    needsElement: false,
    valueLabel: "等待时长（毫秒）",
    valuePlaceholder: "例如：1000",
  },
  { value: "screenshot", label: "截图", needsValue: false, needsElement: false },
  {
    value: "switch_page",
    label: "切换到新页面",
    needsValue: true,
    needsElement: false,
    valueLabel: "目标页面 URL 片段（可留空）",
    valuePlaceholder: "留空 = 切到最新打开的标签页",
  },
  // Playwright expect 风格断言：断言本身就是一个步骤动作，避免另建断言面板。
  { value: "expect_visible", label: "断言 · 元素可见", needsValue: false, needsElement: true },
  { value: "expect_hidden", label: "断言 · 元素隐藏", needsValue: false, needsElement: true },
  { value: "expect_text", label: "断言 · 文本相等", needsValue: true, needsElement: true, valueLabel: "期望文本" },
  { value: "expect_text_contains", label: "断言 · 文本包含", needsValue: true, needsElement: true, valueLabel: "期望文本" },
  { value: "expect_value", label: "断言 · 输入值相等", needsValue: true, needsElement: true, valueLabel: "期望值" },
  { value: "expect_url", label: "断言 · URL 包含", needsValue: true, needsElement: false, valueLabel: "URL 片段" },
  { value: "expect_title", label: "断言 · 标题包含", needsValue: true, needsElement: false, valueLabel: "标题片段" },
  { value: "expect_enabled", label: "断言 · 元素已启用", needsValue: false, needsElement: true },
  { value: "expect_disabled", label: "断言 · 元素已禁用", needsValue: false, needsElement: true },
  { value: "expect_checked", label: "断言 · 元素已选中", needsValue: false, needsElement: true },
];

// ==================== JSON 边界 ====================

/**
 * 容错解析。脏数据（null / 空串 / 非法 JSON / null 字面量）一律降级为 fallback。
 * 绝不抛错——历史坏数据不应该让整个详情页白屏。
 */
export function safeParse<T>(raw: string | null, fallback: T): T {
  if (!raw) return fallback;
  try {
    const v = JSON.parse(raw);
    return (v ?? fallback) as T;
  } catch {
    console.warn("[case-editor] JSON 解析失败，已降级为空值:", raw?.slice(0, 80));
    return fallback;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parseObjectArray<T>(raw: string | null): T[] {
  const value = safeParse<unknown>(raw, []);
  return Array.isArray(value) ? (value.filter(isRecord) as T[]) : [];
}

function stringRecord(value: unknown): Record<string, string> {
  if (!isRecord(value)) return {};
  return Object.fromEntries(
    Object.entries(value).filter((entry): entry is [string, string] => typeof entry[1] === "string")
  );
}

/**
 * Upgrade legacy steps in memory. Older data allowed api_ids on one step; each
 * referenced API now becomes an independent ordered step without mutating DB
 * until the user saves the case.
 */
export function normalizeApiSteps(steps: Array<Partial<ApiStep>>): ApiStep[] {
  return steps.flatMap((step) => {
    const legacyIds = Array.isArray(step.api_ids)
      ? step.api_ids.filter((id): id is number => Number.isInteger(id))
      : [];
    const ids = typeof step.api_id === "number" ? [step.api_id] : legacyIds;
    if (ids.length === 0) return [{ ...step, api_id: null, api_ids: undefined } as ApiStep];
    return ids.map((apiId, index) => ({
      ...step,
      title:
        ids.length > 1 && step.title
          ? `${step.title} ${index + 1}`
          : step.title,
      api_id: apiId,
      api_ids: undefined,
    })) as ApiStep[];
  });
}

/** 后端载荷 → 内存态。 */
export function parseCase(raw: CaseApiPayload): CaseDraft {
  const parsedRequest = safeParse<unknown>(raw.request, {});
  const req = isRecord(parsedRequest) ? parsedRequest : {};
  const rawBody = req.body;

  return {
    id: raw.id,
    project_id: raw.project_id,
    name: raw.name,
    case_type: raw.case_type || "api",
    method: raw.method || "GET",
    url: raw.url || "",
    api_id: raw.api_id,
    request: {
      headers: stringRecord(req.headers),
      params: stringRecord(req.params),
      body:
        rawBody === undefined || rawBody === null
          ? ""
          : typeof rawBody === "string"
            ? rawBody
            : JSON.stringify(rawBody, null, 2),
    },
    assertions: parseObjectArray<Assertion>(raw.assertions),
    ui_steps: parseObjectArray<UiStep>(raw.ui_steps),
    script_source: raw.script_source || "",
    api_steps: normalizeApiSteps(parseObjectArray<Partial<ApiStep>>(raw.api_steps)),
    pre_language: raw.pre_language || "python",
    pre_script: raw.pre_script || "",
    pre_ref_case_id: raw.pre_ref_case_id,
    pre_dependencies: parseObjectArray<Dependency>(raw.pre_dependencies),
    post_language: raw.post_language || "python",
    post_script: raw.post_script || "",
    post_dependencies: parseObjectArray<Dependency>(raw.post_dependencies),
    post_db_conn_id: raw.post_db_conn_id ?? null,
    db_conn_id: raw.db_conn_id ?? null,
    param_dataset_id: raw.param_dataset_id ?? null,
    // 只留整数：历史脏数据里混进字符串行号会让「勾选了哪几行」判断失灵
    param_row_ids: (() => {
      const value = safeParse<unknown>(raw.param_row_ids, []);
      return (Array.isArray(value) ? value : []).filter(
      (v): v is number => Number.isInteger(v)
      );
    })(),
  };
}

/** 空数组/空对象写 null，保持库里干净。 */
function nullIfEmpty(value: unknown[]): string | null {
  return value.length > 0 ? JSON.stringify(value) : null;
}

/** 内存态 → 后端载荷（PUT body）。 */
export function serializeCase(d: CaseDraft): Record<string, unknown> {
  const req: Record<string, unknown> = {};
  if (Object.keys(d.request.headers).length > 0) req.headers = d.request.headers;
  if (Object.keys(d.request.params).length > 0) req.params = d.request.params;
  if (d.request.body.trim()) req.body = d.request.body;

  const legacySingleRequest = d.case_type === "api" && d.api_steps.length === 0;
  return {
    name: d.name,
    case_type: d.case_type,
    // API method/url/request belong to a step. Keep them only for old cases
    // that still use the single-request fallback.
    method: d.case_type === "ui" || !legacySingleRequest ? null : d.method,
    url: d.case_type === "api" && !legacySingleRequest ? null : d.url,
    api_id: d.api_id,
    request: Object.keys(req).length > 0 && legacySingleRequest ? JSON.stringify(req) : null,
    assertions: legacySingleRequest ? nullIfEmpty(d.assertions) : null,
    // extractors 不在这里：用例侧不再提交提取器（§5.35 单源，见 Extractor 的注记）
    ui_steps: nullIfEmpty(d.ui_steps),
    script_source: d.script_source.trim() || null,
    api_steps: nullIfEmpty(d.api_steps),
    pre_language: d.pre_language,
    pre_script: d.pre_script.trim() || null,
    pre_ref_case_id: d.pre_ref_case_id,
    pre_dependencies: nullIfEmpty(d.pre_dependencies),
    post_language: d.post_language,
    post_script: d.post_script.trim() || null,
    post_dependencies: nullIfEmpty(d.post_dependencies),
    post_db_conn_id: d.post_db_conn_id,
    db_conn_id: d.db_conn_id,
    param_dataset_id: d.param_dataset_id,
    // 没绑数据集时行勾选一律清空，否则换绑后会残留上一个数据集的行 id
    param_row_ids: d.param_dataset_id ? nullIfEmpty(d.param_row_ids) : null,
  };
}
