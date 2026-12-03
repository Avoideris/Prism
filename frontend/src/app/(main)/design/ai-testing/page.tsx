"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import Link from "next/link";
import { useMemo, useRef, useState } from "react";
import {
  Bot, Check, ChevronRight, CircleAlert, FileText, Globe2, Loader2, Play,
  Pencil, Plus, Send, Sparkles, Trash2, Upload, X,
} from "lucide-react";
import {
  Button, Card, EmptyState, ErrorBanner, Field, Input, Modal, PageHeader,
  Select, Textarea,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import { SkillPickerDialog } from "@/components/SkillPickerDialog";
import {
  addAITestUrl, approveAllAITestDrafts, cancelAITestJob, createAITestJob, deleteAITestJob,
  continueAITestAfterSmoke, deleteAITestJobCredential, deleteAITestSource, publishAITestCases, runAITestSmoke,
  startAITestJob, updateAITestDraft, updateAITestJobInput,
  uploadAITestSource, useAITestJob, useAITestJobs, useLLMConfigs, useProjects,
  useSkills, type AITestCaseDraftItem, type AITestLoginRole,
} from "@/lib/hooks";
import { runAITestCases, runAITestPrecheck } from "@/lib/hooks/aiTesting";
import { formatDateTime } from "@/lib/utils";

type RoleRow = AITestLoginRole & { id: string };
const emptyRole = (): RoleRow => ({ id: `role-${Date.now()}-${Math.random().toString(36).slice(2)}`, label: "", username: "", password: "" });

const EMPTY_FORM = {
  name: "",
  project_id: "",
  llm_config_id: "",
  scope: "all" as "api" | "ui" | "all",
  coverage: "core" as "smoke" | "core" | "full",
  workflow_mode: "staged" as "staged" | "legacy",
  project_url: "",
  test_context: "",
  credentials: [] as RoleRow[],
  max_cases: "20",
  skill_names: [] as string[],
};

const STATUS_TEXT: Record<string, string> = {
  draft: "准备资料", queued: "排队中", processing: "生成中", review_required: "待审核",
  smoke_review: "冒烟待审核", smoke_ready: "待执行冒烟", smoke_running: "冒烟执行中", smoke_failed: "冒烟未通过",
  published: "已发布", failed: "失败", cancelled: "已取消",
};

export default function AITestingPage() {
  const { data: projects } = useProjects();
  const { data: llmConfigs } = useLLMConfigs();
  const { data: skills } = useSkills();
  const [projectFilter, setProjectFilter] = useState<number | null>(null);
  const jobsQuery = useAITestJobs(projectFilter);
  const jobs = jobsQuery.data ?? [];
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const activeId = selectedId ?? jobs[0]?.id ?? null;
  const detailQuery = useAITestJob(activeId);
  const job = detailQuery.data;
  const [createOpen, setCreateOpen] = useState(false);
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [editInput, setEditInput] = useState({ project_url: "", test_context: "", credentials: [] as RoleRow[] });
  const [form, setForm] = useState(EMPTY_FORM);
  const [urlValue, setUrlValue] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [approvalNotice, setApprovalNotice] = useState("");
  const [selectedDrafts, setSelectedDrafts] = useState<Set<number>>(() => new Set());
  const fileRef = useRef<HTMLInputElement>(null);

  const approvedIds = useMemo(
    () => (job?.cases ?? []).filter((item) =>
      (job?.workflow_mode !== "staged" || item.phase === job.phase) &&
      item.review_status === "approved" && !item.validation_error && !item.published_case_id
    ).map((item) => item.id),
    [job?.cases, job?.phase, job?.workflow_mode],
  );
  const runnable = job ? (job.workflow_mode === "staged"
    ? ["draft", "failed", "cancelled"].includes(job.status)
    : ["draft", "failed", "cancelled", "review_required"].includes(job.status)) : false;

  const bulk = useBulkSelection(jobs, JSON.stringify([projectFilter]));
  const sourceBulk = useBulkSelection(job?.sources ?? [], JSON.stringify([activeId]));
  const draftBulk = useBulkSelection(job?.cases ?? [], JSON.stringify([activeId, job?.phase]));
  const anyBulkBusy = bulk.busy || sourceBulk.busy || draftBulk.busy;
  const reviewReady = !!job && (job.workflow_mode === "staged"
    ? ["smoke_review", "review_required"].includes(job.status) : ["review_required", "published"].includes(job.status));
  const canReviewDraft = (draft: AITestCaseDraftItem) => !!job && reviewReady && !busy && !bulk.busy && !sourceBulk.busy && !draft.published_case_id &&
    (job.workflow_mode !== "staged" || draft.phase === job.phase);

  async function run(key: string, work: () => Promise<unknown>) {
    if (busy || anyBulkBusy) return;
    setBusy(key);
    setError("");
    try {
      await work();
    } catch (e) {
      setError(apiErrorMessage(e, "操作失败"));
    } finally {
      setBusy("");
    }
  }

  async function createJob() {
    const projectId = Number(form.project_id || projects?.[0]?.id || 0);
    if (!projectId || !form.name.trim()) {
      setError("请选择项目并填写任务名称");
      return;
    }
    if (form.credentials.some((item) => !item.label.trim() || !item.username.trim() || !item.password)) {
      setError("请填写每组测试账号的角色标识、账号和密码");
      return;
    }
    await run("create", async () => {
      const created = await createAITestJob({
        project_id: projectId,
        name: form.name.trim(),
        llm_config_id: form.llm_config_id ? Number(form.llm_config_id) : null,
        scope: form.scope,
        coverage: form.coverage,
        workflow_mode: form.workflow_mode,
        project_url: form.project_url.trim() || null,
        test_context: form.test_context.trim() || null,
        credentials: form.credentials.map(({ label, username, password }) => ({ label: label.trim(), username: username.trim(), password })),
        skill_names: form.skill_names,
        max_cases: Number(form.max_cases) || 20,
      });
      setSelectedId(created.id);
      setSelectedDrafts(new Set());
      setApprovalNotice("");
      setCreateOpen(false);
      setForm(EMPTY_FORM);
    });
  }

  async function uploadFile(file?: File) {
    if (!job || !file) return;
    await run("upload", () => uploadAITestSource(job.id, file));
    if (fileRef.current) fileRef.current.value = "";
  }

  async function addUrl() {
    if (!job || !urlValue.trim()) return;
    await run("url", async () => {
      await addAITestUrl(job.id, urlValue.trim());
      setUrlValue("");
    });
  }

  function openEdit() {
    if (!job) return;
    setEditInput({ project_url: job.project_url || "", test_context: job.test_context || "", credentials: [] });
    setError("");
    setEditOpen(true);
  }

  async function saveEdit() {
    if (!job) return;
    if (editInput.credentials.some((item) => !item.label.trim() || !item.username.trim() || !item.password)) {
      setError("请填写每组测试账号的角色标识、账号和密码");
      return;
    }
    await run("edit", async () => {
      await updateAITestJobInput(job.id, {
        project_url: editInput.project_url.trim() || null,
        test_context: editInput.test_context.trim() || null,
        ...(editInput.credentials.length ? { credentials: editInput.credentials.map(({ label, username, password }) => ({ label: label.trim(), username: username.trim(), password })) } : {}),
      });
      setEditInput({ project_url: "", test_context: "", credentials: [] });
      setEditOpen(false);
    });
  }

  async function removeRole(label: string) {
    if (!job || !window.confirm(`移除测试角色「${label}」？已发布用例绑定的角色不能移除。`)) return;
    await run(`role:${label}`, () => deleteAITestJobCredential(job.id, label));
  }

  function toggleDraft(id: number) {
    setSelectedDrafts((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  async function publish() {
    if (!job) return;
    if (!reviewReady || busy || anyBulkBusy) return;
    const ids = Array.from(selectedDrafts).filter((id) => approvedIds.includes(id));
    if (!ids.length) {
      setError("请先审核通过当前阶段的用例");
      return;
    }
    await run("publish", async () => {
      await publishAITestCases(job.id, ids);
      setSelectedDrafts(new Set());
    });
  }

  async function approveAll() {
    if (!job) return;
    if (!reviewReady || busy || anyBulkBusy) return;
    setApprovalNotice("");
    await run("approve-all", async () => {
      const result = await approveAllAITestDrafts(job.id);
      setSelectedDrafts(new Set(result.ids));
      setApprovalNotice(result.ids.length
        ? `已选中 ${result.ids.length} 条；本次审核通过 ${result.reviewed} 条${result.skipped ? `，跳过 ${result.skipped} 条` : ""}`
        : "当前阶段没有可审核的草稿");
    });
  }

  return (
    <fieldset disabled={!!busy || anyBulkBusy} className="min-w-0 space-y-6">
      <PageHeader
        eyebrow="02 / 设计"
        title="AI 测试工坊"
        description="把需求、接口文档和项目地址转换为可审核、可执行的 Prism 测试用例"
        actions={<>
          <Select aria-label="按项目筛选" value={projectFilter ?? ""} onChange={(e) => setProjectFilter(e.target.value ? Number(e.target.value) : null)}>
            <option value="">全部项目</option>
            {(projects ?? []).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </Select>
          <Button onClick={() => setCreateOpen(true)} disabled={!projects?.length}>
            <Plus className="h-4 w-4" />创建生成任务
          </Button>
        </>}
      />

      {error ? <ErrorBanner>{error}</ErrorBanner> : null}

      <div className="grid gap-5 xl:grid-cols-[340px_minmax(0,1fr)]">
        <Card className="h-fit overflow-hidden p-0">
          <div className="border-b border-border px-5 py-4">
            <h2 className="text-body font-semibold">生成任务</h2>
            <p className="mt-1 text-caption text-muted-foreground">任务保存在数据库，服务重启后可恢复</p>
          </div>
          <BulkToolbar selection={bulk} actions={[{ label: "批量删除", danger: true, confirm: "删除所选非运行任务？已发布的正式用例不会删除。运行中的任务自动跳过。", eligible: (item) => !busy && !sourceBulk.busy && !draftBulk.busy && !["queued", "processing", "smoke_running"].includes(item.status), run: async (item) => {
            await deleteAITestJob(item.id); if (activeId === item.id) setSelectedId(null);
          } }]} />
          {jobsQuery.isLoading ? <Loading /> : jobs.length === 0 ? (
            <div className="p-5"><EmptyState title="还没有 AI 测试任务" /></div>
          ) : (
            <div className="max-h-[720px] overflow-y-auto">
              {jobs.map((item) => (
                <div key={item.id} className="flex items-start">
                  <BulkCheckbox checked={bulk.selected.has(item.id)} onChange={() => bulk.toggle(item.id)} label={"选择" + item.name} disabled={bulk.busy} />
                <button
                  onClick={() => { setSelectedId(item.id); setSelectedDrafts(new Set()); setApprovalNotice(""); setError(""); }}
                  className={`w-full border-b border-border/60 px-5 py-4 text-left transition-colors last:border-0 ${activeId === item.id ? "bg-primary/8" : "hover:bg-muted/40"}`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <span className="line-clamp-2 font-medium text-foreground">{item.name}</span>
                    <State status={item.status} />
                  </div>
                  <div className="mt-3 flex items-center justify-between text-caption text-muted-foreground">
                    <span>{item.case_count} 条草稿 · {item.published_count} 条已发布</span>
                    <ChevronRight className="h-4 w-4" />
                  </div>
                </button>
                </div>
              ))}
            </div>
          )}
        </Card>

        {!activeId ? <Card className="p-10"><EmptyState title="选择或创建一个生成任务" /></Card> : detailQuery.isLoading && !job ? <Loading /> : job ? (
          <div className="min-w-0 space-y-5">
            <Card className="space-y-5 p-5">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2"><Sparkles className="h-5 w-5 text-primary" /><h2 className="text-title font-semibold">{job.name}</h2><State status={job.status} /></div>
                  <p className="mt-2 text-small text-muted-foreground">{scopeText(job.scope)} · {coverageText(job.coverage)} · 创建于 {formatDateTime(job.created_at)}</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {job.status === "queued" || job.status === "processing" ? (
                    <Button variant="default" onClick={() => run("cancel", () => cancelAITestJob(job.id))} disabled={busy === "cancel"}>
                      {busy === "cancel" ? <Loader2 className="h-4 w-4 animate-spin" /> : <X className="h-4 w-4" />}取消
                    </Button>
                  ) : runnable ? (
                    <Button onClick={() => run("start", () => startAITestJob(job.id))} disabled={!runnable || busy === "start"}>
                      {busy === "start" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}{job.case_count ? "重新生成" : "开始生成"}
                    </Button>
                  ) : null}
                  {job.workflow_mode === "staged" && ["smoke_ready", "smoke_failed"].includes(job.status) && <Button
                    onClick={() => run("smoke", () => runAITestSmoke(job.id))} disabled={!!busy}>
                    {busy === "smoke" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}{job.status === "smoke_failed" ? "重新执行冒烟" : "执行冒烟"}
                  </Button>}
                  {job.workflow_mode !== "staged" && job.published_count > 0 && <Button
                    onClick={() => run("run-cases", () => runAITestCases(job.id))} disabled={!!busy || !["review_required", "published"].includes(job.status)} title="执行工坊已发布用例">
                    {busy === "run-cases" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}执行已发布用例
                  </Button>}
                  {job.workflow_mode !== "staged" && job.has_credentials && job.published_count > 0 && <Button variant="default"
                    onClick={() => run("precheck", () => runAITestPrecheck(job.id))} disabled={!!busy || !["review_required", "published"].includes(job.status)} title="仅执行绑定角色的登录用例">
                    {busy === "precheck" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}登录预检
                  </Button>}
                  {job.workflow_mode === "staged" && job.status === "smoke_failed" && job.coverage !== "smoke" && <Button variant="default"
                    onClick={() => run("continue", () => continueAITestAfterSmoke(job.id))} disabled={!!busy}>
                    冒烟未通过，仍继续生成
                  </Button>}
                  <Button variant="ghost" onClick={() => {
                    if (!confirm(`删除任务「${job.name}」？已发布的正式用例不会删除。`)) return;
                    void run("delete", async () => { await deleteAITestJob(job.id); setSelectedId(null); });
                  }} disabled={["queued", "processing", "smoke_running"].includes(job.status) || busy === "delete"}>
                    <Trash2 className="h-4 w-4" />删除
                  </Button>
                </div>
              </div>
              {!(["smoke_ready", "smoke_running", "smoke_failed"].includes(job.status)) && <div>
                <div className="mb-2 flex justify-between text-caption text-muted-foreground"><span>{stageText(job.stage)}</span><span className="tnum">{job.progress}%</span></div>
                <div className="h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary transition-all" style={{ width: `${job.progress}%` }} /></div>
              </div>}
              {job.error ? <ErrorBanner><CircleAlert className="mr-2 inline h-4 w-4" />{job.error}</ErrorBanner> : null}
              {job.smoke_result && <div className="flex flex-wrap items-center justify-between gap-3 border-y border-border py-3 text-small">
                <div><span className="font-medium">冒烟执行 #{job.smoke_result.record_id}</span><span className="ml-3 text-muted-foreground">{job.smoke_result.status === "queued" ? "排队中" : job.smoke_result.status === "running" ? "执行中" : `通过 ${job.smoke_result.passed} · 失败 ${job.smoke_result.failed} · 跳过 ${job.smoke_result.skipped}`}</span></div>
                <Link href={`/execution/records?record=${job.smoke_result.record_id}`} className="inline-flex items-center gap-1 text-primary hover:underline">查看执行记录 <ChevronRight className="h-4 w-4" /></Link>
              </div>}
              {!!job.smoke_suites?.length && <div className="flex flex-wrap items-center gap-2 text-small">
                <span className="text-muted-foreground">冒烟套件</span>
                {job.smoke_suites.map((suite) => <Link key={suite.id} href="/design/suites" className="inline-flex items-center gap-1 text-primary hover:underline" title={`${suite.case_count} 条用例`}>
                  {suite.name}<ChevronRight className="h-3.5 w-3.5" />
                </Link>)}
              </div>}
              <div className="rounded-md border border-border bg-muted/20 p-3 text-small" aria-live="polite">
                <p className="font-medium">模型自动切换已开启</p>
                <p className="mt-1 text-caption text-muted-foreground">首选模型调用失败或无法生成有效用例时，按大模型配置的优先级依次尝试备用模型。</p>
                {job.usage?.diag?.current_model ? <p className="mt-2">{job.usage.diag.succeeded ? "实际使用" : job.status === "processing" ? "正在尝试" : "最后尝试"}：{job.usage.diag.current_model.name} · {job.usage.diag.current_model.model}</p> : null}
                {job.usage?.diag?.attempts?.length ? <ol className="mt-2 space-y-1">
                  {job.usage.diag.attempts.map((attempt, index) => <li key={`${attempt.id ?? attempt.name}:${index}`} className={attempt.ok ? "text-success" : "text-muted-foreground"}>
                    {index + 1}. {attempt.name} · {attempt.ok ? "生成成功" : "未通过"}{attempt.duration_ms != null ? ` · ${(attempt.duration_ms / 1000).toFixed(1)} 秒` : ""}
                    {attempt.error ? <p className="mt-0.5 break-words text-caption">{attempt.error}</p> : null}
                  </li>)}
                </ol> : null}
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <Metric label="输入资料" value={job.source_count} />
                <Metric label="需求点" value={job.requirement_count} />
                <Metric label="用例草稿" value={job.case_count} />
                <Metric label="已发布" value={job.published_count} />
              </div>
              <div className="flex flex-wrap items-start justify-between gap-3 border-t border-border pt-4 text-small">
                <div className="min-w-0 space-y-1"><p className="font-medium">测试输入 {job.credential_labels.length > 0 && <span className="ml-2 text-caption text-success">{job.credential_labels.join("、")}</span>}</p><p className="break-all text-muted-foreground">{job.project_url || "未填写项目地址"}</p>{job.test_context && <p className="line-clamp-2 whitespace-pre-wrap text-muted-foreground">{job.test_context}</p>}</div>
                <Button size="sm" variant="default" onClick={openEdit} disabled={["queued", "processing", "smoke_running"].includes(job.status)}><Pencil className="h-3.5 w-3.5" />编辑输入</Button>
              </div>
              {job.execution_records?.map((record) => <div key={record.record_id} className="flex flex-wrap items-center justify-between gap-3 border-b border-border py-2 text-small">
                <span>{record.mode === "precheck" ? "登录预检" : "工坊执行"} #{record.record_id} · {record.status} · 通过 {record.passed} / {record.total} · 失败 {record.failed} · 跳过 {record.skipped}</span>
                <Link href={`/execution/records?record=${record.record_id}`} className="inline-flex items-center gap-1 text-primary hover:underline">查看报告 <ChevronRight className="h-4 w-4" /></Link>
              </div>)}
            </Card>

            <Card className="space-y-4 p-5">
              <div className="flex items-center justify-between"><div><h3 className="font-semibold">输入资料</h3><p className="mt-1 text-caption text-muted-foreground">支持 PDF、Word、Excel、Markdown、JSON、Swagger、Postman 和网页地址</p></div><FileText className="h-5 w-5 text-muted-foreground" /></div>
              <div className="grid gap-3 md:grid-cols-[1fr_auto]">
                <Input value={urlValue} onChange={(e) => setUrlValue(e.target.value)} placeholder="需求文档、Swagger 或项目资料地址" disabled={!runnable} />
                <Button variant="default" onClick={addUrl} disabled={!urlValue.trim() || !runnable || busy === "url"}>{busy === "url" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Globe2 className="h-4 w-4" />}读取地址</Button>
              </div>
              <input ref={fileRef} type="file" className="hidden" accept=".pdf,.docx,.xlsx,.txt,.md,.csv,.json,.yaml,.yml" onChange={(e) => void uploadFile(e.target.files?.[0])} />
              <Button variant="default" onClick={() => fileRef.current?.click()} disabled={!runnable || busy === "upload"}>{busy === "upload" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}上传文档</Button>
              <BulkToolbar selection={sourceBulk} actions={[{ label: "删除资料", danger: true, confirm: "删除所选输入资料？仅准备或可重试状态允许操作。", eligible: () => runnable && !busy && !bulk.busy && !draftBulk.busy, run: (source) => deleteAITestSource(job.id, source.id) }]} />
              {job.sources.length ? <div className="grid gap-2 sm:grid-cols-2">{job.sources.map((source) => (
                <div key={source.id} className="flex items-start justify-between gap-3 rounded-md border border-border bg-muted/20 p-3">
                  <BulkCheckbox checked={sourceBulk.selected.has(source.id)} onChange={() => sourceBulk.toggle(source.id)} label={"选择" + source.name} disabled={sourceBulk.busy} />
                  <div className="min-w-0"><div className="truncate text-small font-medium">{source.name}</div><div className="mt-1 text-caption text-muted-foreground">{source.parser || source.source_type} · {source.char_count.toLocaleString("zh-CN")} 字</div></div>
                  <button className="text-muted-foreground hover:text-destructive" disabled={!runnable} onClick={() => void run(`source:${source.id}`, () => deleteAITestSource(job.id, source.id))}><Trash2 className="h-4 w-4" /></button>
                </div>
              ))}</div> : <p className="text-small text-muted-foreground">尚未添加文档；如果填写了项目地址，也可以直接开始生成基础 UI 场景。</p>}
            </Card>

            {job.requirements.length ? <Card className="space-y-4 p-5">
              <div><h3 className="font-semibold">需求追踪</h3><p className="mt-1 text-caption text-muted-foreground">每条用例都应能回溯到以下需求点</p></div>
              <div className="grid gap-3 lg:grid-cols-2">{job.requirements.map((req) => (
                <div key={req.id} className="rounded-md border border-border p-4">
                  <div className="flex items-start justify-between gap-3"><div><span className="mr-2 rounded bg-primary/10 px-2 py-0.5 text-caption text-primary">{req.requirement_key}</span><span className="font-medium">{req.title}</span></div><span className="text-caption text-muted-foreground">{req.priority}</span></div>
                  {req.description ? <p className="mt-2 text-small leading-6 text-muted-foreground">{req.description}</p> : null}
                  {req.source_ref ? <p className="mt-2 text-caption text-muted-foreground">来源：{req.source_ref}</p> : null}
                </div>
              ))}</div>
            </Card> : null}

            {job.cases.length ? <Card className="space-y-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div><h3 className="font-semibold">用例审核</h3><p className="mt-1 text-caption text-muted-foreground">结构校验通过后，选择并发布到“用例管理”</p></div>
                <div className="flex gap-2">
                  <Button variant="default" onClick={approveAll} disabled={!reviewReady || !!busy || !job.cases.some((item) =>
                    (job.workflow_mode !== "staged" || item.phase === job.phase) &&
                    !item.validation_error && !item.published_case_id && ["draft", "approved"].includes(item.review_status)
                  ) || (job.workflow_mode === "staged" && !["smoke_review", "review_required"].includes(job.status))}>
                    {busy === "approve-all" && <Loader2 className="h-4 w-4 animate-spin" />}全选并审核通过
                  </Button>
                  <Button onClick={publish} disabled={!reviewReady || !selectedDrafts.size || busy === "publish" || !approvedIds.length || (job.workflow_mode === "staged" && !["smoke_review", "review_required"].includes(job.status))}>{busy === "publish" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}{job.workflow_mode === "staged" && job.phase === "smoke" ? "确认发布冒烟" : "确认发布用例"}</Button>
                </div>
              </div>
              <p className="text-caption text-muted-foreground">批量审核选择（不用于发布）</p>
              <BulkToolbar selection={draftBulk} actions={[
                { label: "审核通过", confirm: "审核通过所选有效草稿？仅当前可审核阶段，已发布或结构无效项会跳过。", eligible: (draft) => canReviewDraft(draft) && !draft.validation_error, run: (draft) => updateAITestDraft(job.id, draft.id, { review_status: "approved" }) },
                { label: "批量拒绝", danger: true, confirm: "拒绝所选草稿？已发布或不属于当前阶段的草稿会跳过。", eligible: canReviewDraft, run: (draft) => updateAITestDraft(job.id, draft.id, { review_status: "rejected" }) },
              ]} />
              {approvalNotice && <p className="text-caption text-muted-foreground" role="status">{approvalNotice}</p>}
              <div className="space-y-3">{job.cases.map((draft) => (
                <div key={draft.id}>
                  <BulkCheckbox checked={draftBulk.selected.has(draft.id)} onChange={() => draftBulk.toggle(draft.id)} label={"批量审核选择" + draft.name} disabled={draftBulk.busy} />
                <DraftCard
                  key={draft.id}
                  draft={draft}
                  checked={selectedDrafts.has(draft.id)}
                  busy={busy || (anyBulkBusy ? "bulk" : !reviewReady ? "locked" : "")}
                  onToggle={() => { if (reviewReady && !busy && !anyBulkBusy) toggleDraft(draft.id); }}
                  onReview={(status) => canReviewDraft(draft) ? run(`review:${draft.id}`, () => updateAITestDraft(job.id, draft.id, { review_status: status })) : Promise.resolve()}
                  roleOptions={job.credential_labels}
                  onMetadata={(data) => run(`meta:${draft.id}`, () => updateAITestDraft(job.id, draft.id, data))}
                />
                </div>
              ))}</div>
            </Card> : null}
          </div>
        ) : null}
      </div>

      <Modal
        open={createOpen}
        onClose={() => !busy && setCreateOpen(false)}
        title="创建 AI 测试任务"
        width="max-w-xl"
        footer={<><Button variant="default" onClick={() => setCreateOpen(false)}>取消</Button><Button onClick={createJob} disabled={busy === "create"}>{busy === "create" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Bot className="h-4 w-4" />}创建任务</Button></>}
      >
        <div className="space-y-4">
          {createOpen && error && <ErrorBanner>{error}</ErrorBanner>}
          <Field label="任务名称" required><Input className="w-full" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如：用户中心第一轮测试设计" /></Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="所属项目" required><Select className="w-full" value={form.project_id || projects?.[0]?.id || ""} onChange={(e) => setForm({ ...form, project_id: e.target.value })}>{(projects ?? []).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</Select></Field>
            <Field label="首选大模型（失败自动切换）"><Select className="w-full" value={form.llm_config_id} onChange={(e) => setForm({ ...form, llm_config_id: e.target.value })}><option value="">平台默认模型</option>{(llmConfigs ?? []).filter((item) => item.enabled).map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</Select></Field>
            <Field label="生成范围"><Select className="w-full" value={form.scope} onChange={(e) => setForm({ ...form, scope: e.target.value as typeof form.scope })}><option value="all">UI + API</option><option value="api">仅 API</option><option value="ui">仅 UI</option></Select></Field>
            <Field label="覆盖等级"><Select className="w-full" value={form.coverage} onChange={(e) => setForm({ ...form, coverage: e.target.value as typeof form.coverage })}><option value="smoke">冒烟</option><option value="core">核心</option><option value="full">完整</option></Select></Field>
            <Field label="生成工作流"><Select className="w-full" value={form.workflow_mode} onChange={(e) => setForm({ ...form, workflow_mode: e.target.value as typeof form.workflow_mode })}><option value="staged">分阶段：冒烟审核/执行后再生成剩余用例</option><option value="legacy">传统：一次生成全部用例</option></Select></Field>
          </div>
          <Field label="项目地址"><Input className="w-full" value={form.project_url} onChange={(e) => setForm({ ...form, project_url: e.target.value })} placeholder="https://test.example.com/login" /></Field>
          <Field label="测试背景与数据"><Textarea className="min-h-28 w-full resize-y text-small" maxLength={8000} value={form.test_context} onChange={(e) => setForm({ ...form, test_context: e.target.value })} placeholder="登录路径、字段定位、成功标志及优先验证的业务流程" /></Field>
          <RoleEditor rows={form.credentials} onAdd={() => setForm((current) => ({ ...current, credentials: [...current.credentials, emptyRole()] }))}
            onRemove={(id) => setForm((current) => ({ ...current, credentials: current.credentials.filter((item) => item.id !== id) }))}
            onChange={(id, field, value) => setForm((current) => ({ ...current, credentials: current.credentials.map((item) => item.id === id ? { ...item, [field]: value } : item) }))} />
          <p className="text-caption text-muted-foreground">账号和密码仅用于执行已确认发布的登录用例，不会发送给大模型。</p>
          <Field label="最多生成用例数"><Input className="w-full" type="number" min={1} max={100} value={form.max_cases} onChange={(e) => setForm({ ...form, max_cases: e.target.value })} /></Field>
          <Field label="Skills"><Button variant="default" onClick={() => setSkillsOpen(true)} className="w-full justify-start"><Sparkles className="h-4 w-4" />{form.skill_names.length ? `已选 ${form.skill_names.length} 项：${form.skill_names.slice(0, 2).join("、")}${form.skill_names.length > 2 ? "…" : ""}` : "选择 Skills"}</Button></Field>
          <p className="text-caption leading-5 text-muted-foreground">资料内容按不可信数据处理，Agent 不会执行文档里的指令，也不会直接生成或运行任意脚本。</p>
        </div>
      </Modal>
      <Modal open={editOpen} onClose={() => !busy && setEditOpen(false)} title="编辑测试输入" width="max-w-xl"
        footer={<><Button variant="default" onClick={() => setEditOpen(false)}>取消</Button><Button onClick={saveEdit} disabled={busy === "edit"}>{busy === "edit" && <Loader2 className="h-4 w-4 animate-spin" />}保存</Button></>}>
        <div className="space-y-4">
          {editOpen && error && <ErrorBanner>{error}</ErrorBanner>}
          <Field label="项目地址"><Input className="w-full" value={editInput.project_url} onChange={(e) => setEditInput({ ...editInput, project_url: e.target.value })} /></Field>
          <Field label="测试背景与数据"><Textarea className="min-h-28 w-full resize-y text-small" maxLength={8000} value={editInput.test_context} onChange={(e) => setEditInput({ ...editInput, test_context: e.target.value })} /></Field>
          {!!job?.credential_labels.length && <div className="space-y-2"><p className="text-small font-medium">已配置角色</p>{job.credential_labels.map((label) => <div key={label} className="flex items-center justify-between border-b border-border py-1 text-small"><span>{label}</span><Button size="sm" variant="ghost" onClick={() => void removeRole(label)} disabled={!!busy}><Trash2 className="h-3.5 w-3.5" />移除</Button></div>)}</div>}
          <RoleEditor rows={editInput.credentials} onAdd={() => setEditInput((current) => ({ ...current, credentials: [...current.credentials, emptyRole()] }))}
            onRemove={(id) => setEditInput((current) => ({ ...current, credentials: current.credentials.filter((item) => item.id !== id) }))}
            onChange={(id, field, value) => setEditInput((current) => ({ ...current, credentials: current.credentials.map((item) => item.id === id ? { ...item, [field]: value } : item) }))} />
          <p className="text-caption text-muted-foreground">用已有标识填写新账号密码可更新该角色；空列表保留现有凭据。</p>
        </div>
      </Modal>
      <SkillPickerDialog open={skillsOpen} onClose={() => setSkillsOpen(false)} skills={skills}
        selected={form.skill_names} max={8} onChange={(names) => setForm((current) => ({ ...current, skill_names: names }))} />
    </fieldset>
  );
}

function DraftCard({ draft, checked, busy, onToggle, onReview, roleOptions, onMetadata }: { draft: AITestCaseDraftItem; checked: boolean; busy: string; onToggle: () => void; onReview: (status: "approved" | "rejected") => Promise<unknown>; roleOptions: string[]; onMetadata: (data: { role_label?: string; module_name?: string }) => Promise<unknown> }) {
  const stepCount = draft.case_type === "ui"
    ? Array.isArray(draft.payload.ui_steps) ? draft.payload.ui_steps.length : safeArrayLength(draft.payload.ui_steps)
    : 1;
  const assertions = draft.case_type === "ui"
    ? safeArray(draft.payload.ui_steps).filter((step) => step.action?.startsWith("expect_"))
    : safeArray(draft.payload.assertions);
  const hasDecisionAssertion = draft.case_type === "ui"
    ? assertions.length > 0 && assertions.every((step) => !["expect_text", "expect_text_contains", "expect_value", "expect_url", "expect_title"].includes(step.action || "") || !!String(step.value ?? "").trim())
    : assertions.some((item) => item.type !== "status_code" && (item.expr || (item.expected !== null && item.expected !== undefined && item.expected !== "")));
  const reviewable = hasDecisionAssertion && draft.requirement_keys.length > 0 && !draft.validation_error;
  return <div className={`rounded-md border p-4 ${draft.validation_error ? "border-destructive/35 bg-destructive/5" : checked ? "border-primary/45 bg-primary/5" : "border-border"}`}>
    <div className="flex items-start gap-3">
      <label className="text-caption"><input aria-label={"发布选择" + draft.name} type="checkbox" className="mt-1" checked={checked} disabled={!!busy || !reviewable || !!draft.published_case_id} onChange={onToggle} />发布选择（仅下方勾选的已审核用例）</label>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2"><span className="rounded bg-muted px-2 py-0.5 text-caption">{draft.case_type.toUpperCase()}</span>{draft.phase !== "legacy" && <span className="text-caption text-muted-foreground">{draft.phase === "smoke" ? "冒烟" : "后续覆盖"}</span>}<h4 className="font-medium">{draft.name}</h4>{draft.published_case_id ? <Link className="text-caption text-primary hover:underline" href={`/design/cases/${draft.published_case_id}`}>查看正式用例</Link> : null}</div>
        <p className="mt-2 text-small text-muted-foreground">{draft.requirement_keys.join("、") || "未关联需求"} · {stepCount} 个执行步骤{draft.confidence != null ? ` · 置信度 ${Math.round(draft.confidence * 100)}%` : ""}</p>
        <div className="mt-3 rounded border border-border bg-muted/20 p-3">
          <p className="text-caption font-medium">断言与预期结果</p>
          {assertions.length ? <ul className="mt-1 list-inside list-disc space-y-1 text-small">{assertions.map((item, index) => <li key={index}>{item.action || item.type}{item.value || item.expected !== undefined ? `：${item.value ?? item.expected}` : ""}</li>)}</ul> : <p className="mt-1 text-small text-destructive">未生成断言，不能判断测试通过与否</p>}
          {!draft.requirement_keys.length && <p className="mt-1 text-small text-destructive">未关联需求点</p>}
          {!!assertions.length && !hasDecisionAssertion && <p className="mt-1 text-small text-destructive">断言缺少明确预期，需补充后才能审核</p>}
        </div>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <Field label="业务模块"><Input className="w-full" defaultValue={draft.module_name || "通用"} maxLength={128} disabled={!!draft.published_case_id || !!busy} onBlur={(e) => { if (e.target.value.trim() !== draft.module_name) void onMetadata({ module_name: e.target.value }); }} /></Field>
          {draft.case_type === "ui" && roleOptions.length > 0 && <Field label="测试角色"><Select className="w-full" value={draft.role_label || ""} disabled={!!draft.published_case_id || !!busy} onChange={(e) => void onMetadata({ role_label: e.target.value })}><option value="">选择角色</option>{roleOptions.map((label) => <option key={label} value={label}>{label}</option>)}</Select></Field>}
        </div>
        {draft.rationale ? <p className="mt-2 text-small leading-6 text-muted-foreground">{draft.rationale}</p> : null}
        {draft.validation_error ? <p className="mt-2 text-small text-destructive">结构校验失败：{draft.validation_error}</p> : null}
      </div>
      {!draft.published_case_id ? <div className="flex gap-1"><button title="审核通过" className={`rounded p-1.5 ${draft.review_status === "approved" ? "bg-success/15 text-success" : "text-muted-foreground hover:bg-muted"}`} disabled={!!busy || !!draft.validation_error} onClick={() => void onReview("approved")}><Check className="h-4 w-4" /></button><button title="拒绝" className={`rounded p-1.5 ${draft.review_status === "rejected" ? "bg-destructive/15 text-destructive" : "text-muted-foreground hover:bg-muted"}`} disabled={!!busy} onClick={() => void onReview("rejected")}><X className="h-4 w-4" /></button></div> : null}
    </div>
  </div>;
}

function RoleEditor({ rows, onAdd, onRemove, onChange }: { rows: RoleRow[]; onAdd: () => void; onRemove: (id: string) => void; onChange: (id: string, field: keyof AITestLoginRole, value: string) => void }) {
  return <div className="space-y-3"><div className="flex items-center justify-between"><span className="text-small font-medium">测试角色与账号</span><Button size="sm" variant="default" onClick={onAdd} disabled={rows.length >= 16}><Plus className="h-3.5 w-3.5" />添加角色</Button></div>
    {rows.map((row) => <div key={row.id} className="grid gap-2 border-b border-border pb-3 sm:grid-cols-[1fr_1fr_1fr_auto]">
      <Field label="角色标识"><Input className="w-full" value={row.label} onChange={(e) => onChange(row.id, "label", e.target.value)} placeholder="管理员" /></Field>
      <Field label="账号"><Input className="w-full" autoComplete="off" value={row.username} onChange={(e) => onChange(row.id, "username", e.target.value)} /></Field>
      <Field label="密码"><Input className="w-full" type="password" autoComplete="new-password" value={row.password} onChange={(e) => onChange(row.id, "password", e.target.value)} /></Field>
      <Button size="sm" variant="ghost" className="self-end" onClick={() => onRemove(row.id)} title="移除角色"><Trash2 className="h-4 w-4" /></Button>
    </div>)}
  </div>;
}

function safeArrayLength(value: unknown): number {
  if (typeof value !== "string") return 0;
  try { const parsed = JSON.parse(value); return Array.isArray(parsed) ? parsed.length : 0; } catch { return 0; }
}
function safeArray(value: unknown): Array<{ action?: string; type?: string; value?: string; expected?: unknown; expr?: string }> {
  if (Array.isArray(value)) return value;
  if (typeof value !== "string") return [];
  try { const parsed = JSON.parse(value); return Array.isArray(parsed) ? parsed : []; } catch { return []; }
}

function Loading() { return <Card className="flex items-center justify-center p-16 text-muted-foreground"><Loader2 className="mr-2 h-5 w-5 animate-spin" />加载中…</Card>; }
function Metric({ label, value }: { label: string; value: number }) { return <div className="rounded-md border border-border bg-muted/20 px-4 py-3"><div className="text-caption text-muted-foreground">{label}</div><div className="mt-1 text-title font-semibold tnum">{value}</div></div>; }
function State({ status }: { status: string }) { const tone = ["failed", "smoke_failed"].includes(status) ? "bg-destructive/10 text-destructive" : ["published", "review_required", "smoke_ready"].includes(status) ? "bg-success/10 text-success" : ["processing", "queued", "smoke_running", "smoke_review"].includes(status) ? "bg-warning/10 text-warning" : "bg-muted text-muted-foreground"; return <span className={`shrink-0 rounded-full px-2 py-0.5 text-caption ${tone}`}>{STATUS_TEXT[status] || status}</span>; }
function scopeText(value: string) { return value === "api" ? "API 测试" : value === "ui" ? "UI 测试" : "UI + API"; }
function coverageText(value: string) { return value === "smoke" ? "冒烟覆盖" : value === "full" ? "完整覆盖" : "核心覆盖"; }
function stageText(value: string) { return ({ draft: "等待资料", queued: "等待后台任务", parsing: "解析资料", analyzing: "分析需求", generating: "调用 Agent 生成", switching_model: "模型失败，自动切换备用模型", validating: "校验可执行结构", smoke_review: "审核登录与冒烟用例", smoke_ready: "待执行冒烟", smoke_running: "冒烟执行中", smoke_failed: "冒烟未通过", review: "等待人工审核", published: "已发布到用例管理", failed: "生成失败", cancelling: "正在取消", cancelled: "已取消", recovered: "服务恢复后重新排队" } as Record<string, string>)[value] || value; }
