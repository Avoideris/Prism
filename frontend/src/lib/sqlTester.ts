import api from "./api";

export type SqlTestMode = "status" | "exec" | "mtr" | "bench";

export interface SqlStatement {
  status: "ok" | "error" | "timeout" | "expected_error";
  columns: string[];
  rows: unknown[][];
  duration_ms: number | null;
  rowcount: number | null;
  truncated: boolean;
  error: string | null;
}

export interface SqlDiff {
  dbms: string;
  baseline: string;
  kind: string;
  row: number | null;
  column: string | null;
  expected: unknown;
  actual: unknown;
  statement_index: number | null;
  line: number | null;
}

export interface BenchStats {
  count: number;
  min_ms: number;
  max_ms: number;
  mean_ms: number;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
}

export interface SqlTargetResult {
  status: "ok" | "error" | "timeout";
  error?: string;
  data?: {
    reachable?: boolean;
    version?: string;
    driver?: string;
    database?: string;
    statements?: SqlStatement[];
    queries?: Record<string, { samples_ms: number[]; errors: string[]; stats: BenchStats | null }>;
    setup_errors?: string[];
    teardown_errors?: string[];
    output?: string;
  };
}

export interface SqlTestReport {
  operation: SqlTestMode;
  results: Record<string, SqlTargetResult>;
  diffs: SqlDiff[];
  chart_data: Record<string, Record<string, { p95_ms: number; bar_percent: number }>>;
  report_html: string | null;
}

export function targetName(connection: { project_id: number | null; id: number; name: string }): string {
  return `${connection.project_id ?? "global"}:${connection.id}:${connection.name}`;
}

export function buildSqlTestRequest(
  mode: SqlTestMode,
  dbmsList: readonly string[],
  payload: Record<string, unknown> = {},
  timeoutSeconds = 30,
) {
  if (!dbmsList.length) throw new Error("至少选择一个数据库连接");
  if (!Number.isFinite(timeoutSeconds) || timeoutSeconds <= 0 || timeoutSeconds > 3600) {
    throw new Error("超时时间须在 1 至 3600 秒之间");
  }
  return {
    path: `/sql-test/${mode}`,
    body: { dbms_list: [...dbmsList], ...payload, options: { timeout_seconds: timeoutSeconds, json_output: true } },
    timeoutMs: Math.ceil(timeoutSeconds * 1000) + 12000,
  };
}

export async function runSqlTest(
  mode: SqlTestMode,
  dbmsList: readonly string[],
  payload: Record<string, unknown> = {},
  timeoutSeconds = 30,
): Promise<SqlTestReport> {
  const request = buildSqlTestRequest(mode, dbmsList, payload, timeoutSeconds);
  return await api.post(request.path, request.body, { timeout: request.timeoutMs }) as unknown as SqlTestReport;
}

export async function formatSql(sql: string): Promise<string> {
  if (!sql.trim()) throw new Error("请输入 SQL 后再格式化");
  const result = await api.post("/sql-test/format", { sql }, { timeout: 10000 }) as unknown as { formatted_sql: string };
  return result.formatted_sql;
}
