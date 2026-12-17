"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AlignLeft, CheckCircle2, CircleAlert, Clock3, Database, Download, Eye, FileUp, Loader2, Play, RotateCcw } from "lucide-react";
import { Button, EmptyState, ErrorBanner, Field, Input, Modal, PageHeader, Select, Tabs, Textarea } from "@/components/ui";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";
import { useDBConnections, useProjects, type DBConnection } from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { formatSql, runSqlTest, targetName, type SqlDiff, type SqlStatement, type SqlTargetResult, type SqlTestMode, type SqlTestReport } from "@/lib/sqlTester";

const supported = new Set(["mysql", "pymysql", "postgres", "postgresql", "psycopg2", "tdsql", "tidb", "oceanbase", "sqlite"]);
const modes: { key: SqlTestMode; label: string }[] = [
  { key: "status", label: "连接状态" },
  { key: "exec", label: "SQL 执行" },
  { key: "mtr", label: "一致性测试" },
  { key: "bench", label: "性能基准" },
];
const initialBench = JSON.stringify({ queries: [{ name: "probe", sql: "SELECT 1" }], iterations: 10, warmup: 2 }, null, 2);

function show(value: unknown): string {
  if (value == null) return "NULL";
  return typeof value === "string" ? value : typeof value === "object" ? JSON.stringify(value) : String(value);
}

function download(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function StatementView({ statement, index }: { statement: SqlStatement; index: number }) {
  return <section className="border-t border-border py-3">
    <div className="mb-2 flex flex-wrap items-center gap-3 text-small">
      <span className="font-medium">语句 {index + 1}</span>
      <span className={statement.status === "ok" || statement.status === "expected_error" ? "text-success" : "text-destructive"}>{statement.status}</span>
      {statement.duration_ms != null && <span className="tnum text-muted-foreground">{statement.duration_ms.toFixed(2)} ms</span>}
      {statement.rowcount != null && <span className="tnum text-muted-foreground">{statement.rowcount} 行</span>}
    </div>
    {statement.error && <p className="break-words text-small text-destructive">{statement.error}</p>}
    {statement.columns.length > 0 && <div className="overflow-x-auto">
      <table className="w-full min-w-[360px] border-collapse text-small">
        <thead><tr>{statement.columns.map((column, col) => <th key={`${column}-${col}`} className="border-b border-border bg-muted/40 px-2 py-1.5 text-left font-medium">{column}</th>)}</tr></thead>
        <tbody>{statement.rows.map((row, rowIndex) => <tr key={rowIndex}>{row.map((value, col) => <td key={col} className="max-w-64 break-words border-b border-border/60 px-2 py-1.5 align-top">{show(value)}</td>)}</tr>)}</tbody>
      </table>
    </div>}
    {statement.truncated && <p className="mt-2 text-small text-warning">结果已截断，不能判定一致性</p>}
  </section>;
}

function TargetView({ name, result }: { name: string; result: SqlTargetResult }) {
  const data = result.data;
  return <section className="min-w-0 border-t border-border pt-4">
    <div className="mb-3 flex items-center gap-2">
      {result.status === "ok" ? <CheckCircle2 className="h-4 w-4 text-success" /> : <CircleAlert className="h-4 w-4 text-destructive" />}
      <h3 className="min-w-0 truncate text-body font-semibold" title={name}>{name}</h3>
      <span className="ml-auto text-caption text-muted-foreground">{result.status}</span>
    </div>
    {result.error && <p className="break-words text-small text-destructive">{result.error}</p>}
    {data?.version && <p className="text-small text-muted-foreground">{data.driver} · {data.version}</p>}
    {data?.statements?.map((statement, index) => <StatementView key={index} statement={statement} index={index} />)}
    {data?.queries && <div className="overflow-x-auto"><table className="w-full min-w-[420px] border-collapse text-small">
      <thead><tr>{["查询", "次数", "P50", "P95", "P99", "均值"].map((label) => <th key={label} className="border-b border-border bg-muted/40 px-2 py-2 text-left font-medium">{label}</th>)}</tr></thead>
      <tbody>{Object.entries(data.queries).map(([query, detail]) => <tr key={query}>
        <td className="border-b border-border/60 px-2 py-2">{query}</td>
        {[detail.stats?.count, detail.stats?.p50_ms, detail.stats?.p95_ms, detail.stats?.p99_ms, detail.stats?.mean_ms].map((value, index) =>
          <td key={index} className="tnum border-b border-border/60 px-2 py-2">{value ?? "—"}</td>)}
      </tr>)}</tbody>
    </table>{Object.values(data.queries).flatMap((entry) => entry.errors).map((error, index) => <p key={index} className="mt-2 break-words text-small text-destructive">{error}</p>)}</div>}
    {data?.teardown_errors?.map((error, index) => <p key={index} className="text-small text-destructive">清理失败：{error}</p>)}
  </section>;
}

function DifferenceView({ diffs }: { diffs: SqlDiff[] }) {
  if (!diffs.length) return <p className="py-3 text-small text-success">未发现差异</p>;
  return <div className="overflow-x-auto"><table className="w-full min-w-[600px] border-collapse text-small">
    <thead><tr>{["目标库", "位置", "类型", "基准", "实际"].map((title) => <th key={title} className="border-b border-border px-2 py-2 text-left font-medium">{title}</th>)}</tr></thead>
    <tbody>{diffs.map((diff, index) => <tr key={index} className="bg-destructive/5 text-destructive">
      <td className="border-b border-border/70 px-2 py-2">{diff.dbms}</td>
      <td className="border-b border-border/70 px-2 py-2">{[diff.line != null ? `L${diff.line}` : diff.statement_index != null ? `SQL ${diff.statement_index}` : "—", diff.row != null ? `行 ${diff.row + 1}` : "", diff.column ?? ""].filter(Boolean).join(" / ")}</td>
      <td className="border-b border-border/70 px-2 py-2">{diff.kind}</td>
      <td className="max-w-64 break-words border-b border-border/70 px-2 py-2">{show(diff.expected)}</td>
      <td className="max-w-64 break-words border-b border-border/70 px-2 py-2">{show(diff.actual)}</td>
    </tr>)}</tbody>
  </table></div>;
}

export default function SqlAnalysisPage() {
  const { data: projects, error: projectError } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const { data: connections, error: connectionError, isLoading } = useDBConnections(activeProject);
  const available = (connections ?? []).filter((connection) => supported.has(connection.dialect.toLowerCase()));
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const initializedProject = useRef<number | null>(null);
  const [mode, setMode] = useState<SqlTestMode>("exec");
  const [sql, setSql] = useState("");
  const [formatting, setFormatting] = useState(false);
  const [mtr, setMtr] = useState("");
  const [expected, setExpected] = useState("");
  const [bench, setBench] = useState(initialBench);
  const [timeout, setTimeoutValue] = useState(30);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState<SqlTestReport | null>(null);
  const [preview, setPreview] = useState(false);

  useEffect(() => {
    if (activeProject == null || !connections || isLoading || initializedProject.current === activeProject) return;
    initializedProject.current = activeProject;
    setSelectedIds(connections.filter((connection) => supported.has(connection.dialect.toLowerCase())).map((connection) => connection.id));
  }, [activeProject, connections, isLoading]);

  const targets = available.filter((connection) => selectedIds.includes(connection.id)).map(targetName);

  function switchProject(id: number) {
    setProjectId(id);
    initializedProject.current = null;
    setSelectedIds([]);
    setReport(null);
    setError("");
  }

  async function loadFile(file: File | undefined, setValue: (value: string) => void) {
    if (!file) return;
    try { setValue(await file.text()); setError(""); }
    catch (cause) { setError(apiErrorMessage(cause, "读取文件失败")); }
  }

  async function handleFormatSql() {
    if (busy || formatting || !sql.trim()) return;
    setFormatting(true);
    setError("");
    const original = sql;
    try {
      const formatted = await formatSql(original);
      setSql((current) => current === original ? formatted : current);
    }
    catch (cause) { setError(apiErrorMessage(cause, "格式化 SQL 失败")); }
    finally { setFormatting(false); }
  }

  async function execute() {
    setError("");
    setReport(null);
    if (!targets.length) { setError("至少选择一个数据库连接"); return; }
    let payload: Record<string, unknown> = {};
    if (mode === "exec") {
      if (!sql.trim()) { setError("请输入 SQL 或上传 .sql 文件"); return; }
      payload = { sql };
    } else if (mode === "mtr") {
      if (!mtr.trim()) { setError("请输入 .test 内容或上传文件"); return; }
      payload = { file_content: mtr, ...(expected.trim() ? { expected_content: expected } : {}) };
    } else if (mode === "bench") {
      try {
        const parsed: unknown = JSON.parse(bench);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("基准配置须为 JSON 对象");
        payload = { bench_config: parsed };
      } catch (cause) { setError(apiErrorMessage(cause, "基准配置不是有效 JSON")); return; }
    }
    setBusy(true);
    try { setReport(await runSqlTest(mode, targets, payload, timeout)); }
    catch (cause) { setError(apiErrorMessage(cause, "SQL 分析请求失败")); }
    finally { setBusy(false); }
  }

  return <div className="space-y-7">
    <PageHeader title="SQL 分析" eyebrow="项目配置" actions={<div className="flex flex-wrap items-center gap-2">
      <Select aria-label="选择项目" value={activeProject ?? ""} disabled={busy} onChange={(event) => switchProject(Number(event.target.value))}>
        {projects?.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
      </Select>
      <Link href="/project/databases" data-ui-control="segmented" className="inline-flex h-8 items-center gap-1.5 rounded-md border border-input px-3 text-body hover:border-primary hover:text-primary"><Database className="h-4 w-4" />数据库连接</Link>
    </div>} />
    {(projectError || connectionError) && <ErrorBanner>{apiErrorMessage(projectError || connectionError, "读取数据库连接失败")}</ErrorBanner>}
    {projects?.length === 0 ? <NoProjectGuide feature="SQL 分析" /> : !activeProject ? <EmptyState title="暂无可用项目" /> : <>
      <section className="space-y-3 border-y border-border py-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-body font-semibold">目标数据库 <span className="ml-1 text-small font-normal text-muted-foreground">已选 {targets.length} / {available.length}</span></h2>
          <div className="flex items-center gap-2"><Button size="sm" variant="ghost" disabled={busy || !available.length} onClick={() => setSelectedIds(available.map((item) => item.id))}>全选</Button><Button size="sm" variant="ghost" disabled={busy || !selectedIds.length} onClick={() => setSelectedIds([])}>清空</Button></div>
        </div>
        {isLoading ? <p className="text-small text-muted-foreground">加载中…</p> : !available.length ? <EmptyState title="当前项目没有可用的数据库连接" action={<Link href="/project/databases" className="text-small text-primary">前往数据库连接</Link>} /> :
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">{available.map((connection: DBConnection) => <label key={connection.id} className="flex min-w-0 cursor-pointer items-center gap-2 border-b border-border/60 py-2 text-small">
            <input data-ui-control="checkbox" type="checkbox" className="h-4 w-4 accent-current" checked={selectedIds.includes(connection.id)} disabled={busy} onChange={() => setSelectedIds((ids) => ids.includes(connection.id) ? ids.filter((id) => id !== connection.id) : [...ids, connection.id])} />
            <span className="min-w-0 flex-1 truncate" title={connection.name}>{connection.name}</span><span className="shrink-0 text-caption text-muted-foreground">{connection.dialect}</span>
          </label>)}</div>}
      </section>
      <Tabs tabs={modes} active={mode} onChange={(next) => { if (!busy) { setMode(next as SqlTestMode); setReport(null); setError(""); } }} />
      <section className="space-y-4">
        {mode === "exec" && <Field label="SQL">
          <div className="mb-2 flex justify-end">
            <Button size="sm" variant="default" title="格式化 SQL" disabled={busy || formatting || !sql.trim()} onClick={() => void handleFormatSql()}>
              {formatting ? <Loader2 className="h-4 w-4 animate-spin" /> : <AlignLeft className="h-4 w-4" />}
              {formatting ? "格式化中…" : "格式化"}
            </Button>
          </div>
          <Textarea value={sql} onChange={(event) => setSql(event.target.value)} className="h-44 w-full resize-y font-mono text-small" spellCheck={false} aria-label="SQL" />
        </Field>}
        {mode === "mtr" && <div className="grid gap-4 lg:grid-cols-2"><Field label=".test 内容"><Textarea value={mtr} onChange={(event) => setMtr(event.target.value)} className="h-52 w-full resize-y font-mono text-small" spellCheck={false} aria-label="MTR 测试内容" /></Field><Field label="预期结果（可选）"><Textarea value={expected} onChange={(event) => setExpected(event.target.value)} className="h-52 w-full resize-y font-mono text-small" spellCheck={false} aria-label="MTR 预期结果" /></Field></div>}
        {mode === "bench" && <Field label="基准配置 JSON"><Textarea value={bench} onChange={(event) => setBench(event.target.value)} className="h-52 w-full resize-y font-mono text-small" spellCheck={false} aria-label="基准配置 JSON" /></Field>}
        <div className="flex flex-wrap items-end gap-3">
          {mode !== "status" && <label data-ui-control="segmented" className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-input px-3 text-body hover:border-primary hover:text-primary"><FileUp className="h-4 w-4" />{mode === "exec" ? "导入 .sql" : mode === "mtr" ? "导入 .test" : "导入 .json"}<input type="file" className="sr-only" disabled={busy} accept={mode === "exec" ? ".sql,text/plain" : mode === "mtr" ? ".test,text/plain" : ".json,application/json"} onChange={(event) => { void loadFile(event.target.files?.[0], mode === "exec" ? setSql : mode === "mtr" ? setMtr : setBench); event.target.value = ""; }} /></label>}
          {mode === "mtr" && <label data-ui-control="segmented" className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-input px-3 text-body hover:border-primary hover:text-primary"><FileUp className="h-4 w-4" />导入 .result<input type="file" className="sr-only" disabled={busy} accept=".result,text/plain" onChange={(event) => { void loadFile(event.target.files?.[0], setExpected); event.target.value = ""; }} /></label>}
          <Field label="超时（秒）" className="w-28"><Input type="number" min={1} max={3600} value={timeout} disabled={busy} onChange={(event) => setTimeoutValue(Number(event.target.value))} aria-label="超时秒数" /></Field>
          <Button disabled={busy || formatting || !targets.length || isLoading} onClick={() => void execute()}>{busy ? <Loader2 className="h-4 w-4 animate-spin" /> : mode === "status" ? <RotateCcw className="h-4 w-4" /> : <Play className="h-4 w-4" />}{busy ? "执行中…" : mode === "status" ? "检查连接" : mode === "exec" ? "执行 SQL" : mode === "mtr" ? "运行测试" : "运行基准"}</Button>
        </div>
      </section>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {report && <div className="space-y-5" aria-live="polite">
        <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3"><h2 className="mr-auto text-h3">结果</h2>
          {report.report_html && <Button size="sm" variant="default" title="预览 HTML 报告" onClick={() => setPreview(true)}><Eye className="h-4 w-4" />预览</Button>}
          {report.report_html && <Button size="sm" variant="default" title="下载 HTML 报告" onClick={() => download("sql-analysis.html", report.report_html!, "text/html;charset=utf-8")}><Download className="h-4 w-4" />HTML</Button>}
          <Button size="sm" variant="default" title="下载 JSON 结果" onClick={() => download("sql-analysis.json", JSON.stringify(report, null, 2), "application/json;charset=utf-8")}><Download className="h-4 w-4" />JSON</Button>
        </div>
        <div className="grid gap-x-6 gap-y-5 lg:grid-cols-2">{Object.entries(report.results).map(([name, result]) => <TargetView key={name} name={name} result={result} />)}</div>
        {Object.keys(report.chart_data).length > 0 && <section className="border-t border-border pt-4"><h2 className="mb-3 text-body font-semibold">P95 耗时对比</h2><div className="space-y-3">{Object.entries(report.chart_data).flatMap(([query, entries]) => Object.entries(entries).map(([name, value]) => <div key={`${query}-${name}`} className="grid grid-cols-[minmax(120px,1fr)_minmax(100px,2fr)_72px] items-center gap-3 text-small"><span className="truncate" title={`${query} / ${name}`}>{query} / {name}</span><div className="h-3 bg-muted"><div className="h-full bg-primary" style={{ width: `${Math.max(2, value.bar_percent)}%` }} /></div><span className="tnum text-right">{value.p95_ms} ms</span></div>))}</div></section>}
        {report.operation !== "status" && report.operation !== "bench" && <section className="border-t border-border pt-4"><h2 className="mb-2 text-body font-semibold">差异 · {report.diffs.length}</h2><DifferenceView diffs={report.diffs} /></section>}
      </div>}
      <Modal open={preview && Boolean(report?.report_html)} onClose={() => setPreview(false)} title="SQL 分析报告" width="max-w-6xl" footer={<Button onClick={() => setPreview(false)}>关闭</Button>}>
        <iframe title="SQL 分析报告预览" srcDoc={report?.report_html ?? ""} sandbox="" className="h-[60vh] w-full border border-border bg-white" />
      </Modal>
    </>}
  </div>;
}