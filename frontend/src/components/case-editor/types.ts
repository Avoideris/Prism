/**
 * 用例编辑器的类型与 JSON 边界转换。
 *
 * 后端 CaseOut 中 request/assertions/extractors/ui_steps/pre_dependencies
 * 五个字段是 JSON 序列化后的字符串，前端内存中用对象。所有转换集中在这里。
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
  extractors: string | null;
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

export interface Extractor {
  name: string;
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
  value: string;
  timeout_ms?: number;
  continue_on_failure?: boolean;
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
  extractors: Extractor[];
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
}

/** 接口步骤：一个有序步骤引用一个「接口管理」接口，自带断言与提取器。 */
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
  /** 本步骤专属提取器（结构同用例级 Extractor）。 */
  extractors?: Extractor[];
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

/** UI 步骤动作。needsValue 决定是否显示值输入框。 */
export const UI_ACTIONS = [
  { value: "goto", label: "打开页面", needsValue: true, needsElement: false },
  { value: "click", label: "点击", needsValue: false, needsElement: true },
  { value: "fill", label: "输入", needsValue: true, needsElement: true },
  { value: "clear", label: "清空", needsValue: false, needsElement: true },
  { value: "hover", label: "悬停", needsValue: false, needsElement: true },
  { value: "wait", label: "等待(ms)", needsValue: true, needsElement: false },
  { value: "screenshot", label: "截图", needsValue: false, needsElement: false },
  // Playwright expect 风格断言：断言本身就是一个步骤动作，避免另建断言面板。
  { value: "expect_visible", label: "断言 · 元素可见", needsValue: false, needsElement: true },
  { value: "expect_hidden", label: "断言 · 元素隐藏", needsValue: false, needsElement: true },
  { value: "expect_text", label: "断言 · 文本相等", needsValue: true, needsElement: true },
  { value: "expect_text_contains", label: "断言 · 文本包含", needsValue: true, needsElement: true },
  { value: "expect_value", label: "断言 · 输入值相等", needsValue: true, needsElement: true },
  { value: "expect_url", label: "断言 · URL 包含", needsValue: true, needsElement: false },
  { value: "expect_title", label: "断言 · 标题包含", needsValue: true, needsElement: false },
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
  const req = safeParse<Record<string, unknown>>(raw.request, {});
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
      headers: (req.headers as Record<string, string>) ?? {},
      params: (req.params as Record<string, string>) ?? {},
      body:
        rawBody === undefined || rawBody === null
          ? ""
          : typeof rawBody === "string"
            ? rawBody
            : JSON.stringify(rawBody, null, 2),
    },
    assertions: safeParse<Assertion[]>(raw.assertions, []),
    extractors: safeParse<Extractor[]>(raw.extractors, []),
    ui_steps: safeParse<UiStep[]>(raw.ui_steps, []),
    script_source: raw.script_source || "",
    api_steps: normalizeApiSteps(safeParse<Array<Partial<ApiStep>>>(raw.api_steps, [])),
    pre_language: raw.pre_language || "python",
    pre_script: raw.pre_script || "",
    pre_ref_case_id: raw.pre_ref_case_id,
    pre_dependencies: safeParse<Dependency[]>(raw.pre_dependencies, []),
    post_language: raw.post_language || "python",
    post_script: raw.post_script || "",
    post_dependencies: safeParse<Dependency[]>(raw.post_dependencies, []),
    post_db_conn_id: raw.post_db_conn_id ?? null,
    db_conn_id: raw.db_conn_id ?? null,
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
    extractors: legacySingleRequest ? nullIfEmpty(d.extractors) : null,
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
  };
}
