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
  pre_language: string;
  pre_script: string | null;
  pre_ref_case_id: number | null;
  pre_dependencies: string | null;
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
}

export interface Dependency {
  name: string;
  version: string;
}

export interface UiStep {
  action: string;
  element_id: number | null;
  value: string;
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
  pre_language: string;
  pre_script: string;
  pre_ref_case_id: number | null;
  pre_dependencies: Dependency[];
  /** 数据库断言目标库（用例级绑定，db 类型断言据此连被测库跑 SQL）。 */
  db_conn_id: number | null;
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
  { value: "click", label: "点击", needsValue: false },
  { value: "fill", label: "输入", needsValue: true },
  { value: "check", label: "校验文本", needsValue: true },
  { value: "wait", label: "等待(ms)", needsValue: true },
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
    pre_language: raw.pre_language || "python",
    pre_script: raw.pre_script || "",
    pre_ref_case_id: raw.pre_ref_case_id,
    pre_dependencies: safeParse<Dependency[]>(raw.pre_dependencies, []),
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

  return {
    name: d.name,
    case_type: d.case_type,
    method: d.method,
    url: d.url,
    api_id: d.api_id,
    request: Object.keys(req).length > 0 ? JSON.stringify(req) : null,
    assertions: nullIfEmpty(d.assertions),
    extractors: nullIfEmpty(d.extractors),
    ui_steps: nullIfEmpty(d.ui_steps),
    pre_language: d.pre_language,
    pre_script: d.pre_script.trim() || null,
    pre_ref_case_id: d.pre_ref_case_id,
    pre_dependencies: nullIfEmpty(d.pre_dependencies),
    db_conn_id: d.db_conn_id,
  };
}
