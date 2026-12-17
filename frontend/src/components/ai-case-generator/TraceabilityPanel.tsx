"use client";
import { useEffect, useMemo, useState } from "react";
import { Button, Card, Select, Textarea } from "@/components/ui";
import {
  getAiCaseTraceability,
  saveAiCaseFeedback,
  type AiCaseFeedback,
  type AiFeedbackVerdict,
  type AiTraceCase,
  type AiTraceRequirement,
  type AiUnlinkedCase,
  type AiDuplicateGroup,
} from "@/lib/hooks/aiCaseGeneration";
import { runTestsAsync } from "@/lib/hooks/execution";
import { useEnvironments, useDefaultEnv } from "@/lib/hooks/project";
import type { Environment } from "@/lib/hooks/types";

type FeedbackDraft = AiCaseFeedback;
const EMPTY_FEEDBACK: FeedbackDraft = {
  verdict: "accepted", covered_acceptance: [], note: "", duplicate_of_case_id: null,
};
const verdictLabels: Record<AiFeedbackVerdict, string> = {
  accepted: "内容可用",
  needs_revision: "需要修订",
  duplicate: "重复用例",
};

export function TraceabilityPanel({ projectId }: { projectId: number }) {
  const { data: environments } = useEnvironments(projectId);
  const [requirements, setRequirements] = useState<AiTraceRequirement[]>([]);
  const [unlinked, setUnlinked] = useState<AiUnlinkedCase[]>([]);
  const [duplicates, setDuplicates] = useState<AiDuplicateGroup[]>([]);
  const [envId, setEnvId] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [drafts, setDrafts] = useState<Record<number, FeedbackDraft>>({});
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState<number | null>(null);
  const [reload, setReload] = useState(0);
  const [defaultEnvId, setDefaultEnvId] = useDefaultEnv(projectId, environments);
  const selectedEnvId = envId ?? defaultEnvId;
  const caseCount = useMemo(() => requirements.reduce((n, r) => n + r.cases.length, 0), [requirements]);

  useEffect(() => {
    let live = true;
    getAiCaseTraceability(projectId).then((result) => {
      if (!live) return;
      setRequirements(result.requirements);
      setUnlinked(result.unlinked_cases);
      setDuplicates(result.possible_duplicates);
      const next: Record<number, FeedbackDraft> = {};
      for (const req of result.requirements) {
        for (const item of req.cases) next[item.id] = item.my_feedback ?? { ...EMPTY_FEEDBACK };
      }
      setDrafts(next);
      setError("");
    }).catch((cause: unknown) => {
      if (live) setError(cause instanceof Error ? cause.message : "需求追溯加载失败");
    });
    return () => { live = false; };
  }, [projectId, reload]);

  function changeDraft(caseId: number, change: Partial<FeedbackDraft>) {
    setDrafts((current) => {
      const old = current[caseId] ?? { ...EMPTY_FEEDBACK };
      const next = { ...old, ...change };
      if (change.verdict && change.verdict !== "accepted") next.covered_acceptance = [];
      return { ...current, [caseId]: next };
    });
  }

  async function runSelected() {
    if (!selected.size) return;
    setError(""); setMessage("");
    try {
      const result = await runTestsAsync({ case_ids: [...selected], env_id: selectedEnvId ?? undefined });
      setMessage(`已提交执行记录 #${result.record_id}（${result.total} 条），追溯中的最近结果稍后刷新。`);
      setReload((value) => value + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "提交执行失败");
    }
  }

  async function submitFeedback(item: AiTraceCase) {
    const draft = drafts[item.id] ?? { ...EMPTY_FEEDBACK };
    setSaving(item.id); setError(""); setMessage("");
    try {
      await saveAiCaseFeedback(item.id, { project_id: projectId, ...draft });
      setMessage(`已保存「${item.name}」的质量反馈；覆盖统计只计入你确认可用的用例。`);
      setReload((value) => value + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存反馈失败");
    } finally {
      setSaving(null);
    }
  }

  function duplicateGroup(caseId: number) {
    return duplicates.find((group) => group.case_ids.includes(caseId));
  }

  return <Card className="space-y-4 p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 className="text-h3">需求覆盖与执行</h2>
        <p className="text-small text-muted-foreground">发布时保存的需求与用例关联；覆盖仅统计人工确认，不会根据文本猜测。未关联历史用例不会推测补齐。已关联 {requirements.length} 个需求点、{caseCount} 条用例。</p>
      </div>
      <label className="min-w-48 space-y-1 text-caption text-muted-foreground">执行环境<Select aria-label="执行环境" value={selectedEnvId?String(selectedEnvId):""} onChange={e=>{const id=Number(e.target.value)||null;setEnvId(id);setDefaultEnvId(id);}}><option value="">默认环境（不指定）</option>{((environments??[]) as Environment[]).map(env=><option key={env.id} value={env.id}>{env.name} · {env.base_url}</option>)}</Select></label><Button onClick={runSelected} disabled={!selected.size}>执行选中用例（{selected.size}）</Button>
    </div>
    {error && <p role="alert" className="text-small text-destructive">{error}</p>}
    {message && <p role="status" className="text-small">{message}</p>}
    {duplicates.length > 0 && <section className="rounded border border-amber-500/40 bg-amber-500/5 p-3" aria-label="疑似重复用例提醒">
      <h3 className="font-semibold">疑似完全重复 · {duplicates.length} 组</h3>
      <p className="text-caption text-muted-foreground">按名称、类型和步骤完全一致进行提示；仅供人工核对，不会自动删除或合并。</p>
      {duplicates.map((group) => <p key={group.case_ids.join(":")} className="mt-1 text-small">{group.case_ids.map((id, index) => `${group.case_names[index]} (#${id})`).join(" ↔ ")}</p>)}
    </section>}
    {!requirements.length && !error && !unlinked.length ? <p className="text-small text-muted-foreground">暂无已发布的 AI 用例。</p> : <div className="space-y-3">
      {unlinked.length > 0 && <section className="rounded border border-border p-3"><h3 className="font-semibold">历史未关联 · {unlinked.length}</h3><p className="text-caption text-muted-foreground">需求正文未留存，无法可靠回填。</p>{unlinked.map((item) => <p key={item.id} className="mt-2 text-small">{item.name} <span className="text-caption text-muted-foreground">#{item.id} · {item.case_type.toUpperCase()}</span></p>)}</section>}
      {requirements.map((req) => <section key={req.id} className="rounded border border-border p-3">
        <h3 className="font-semibold">{req.module} · {req.title}</h3>
        <p className="mt-1 text-small text-muted-foreground">{req.description}</p>
        <ul className="my-2 list-inside list-disc text-caption">{req.acceptance_coverage.map((item) => <li key={item.text}><span className={item.confirmed ? "text-emerald-700 dark:text-emerald-300" : "text-amber-700 dark:text-amber-300"}>{item.confirmed ? "已确认覆盖" : "尚未确认覆盖"}</span> · {item.text}{item.confirmed && <span className="text-muted-foreground">（{item.confirmed_case_count} 条）</span>}</li>)}</ul>
        <p className="border-l-2 border-primary/40 pl-2 text-caption text-muted-foreground">原文证据：{req.evidence}</p>
        {req.cases.length ? <div className="mt-3 space-y-2">{req.cases.map((item) => {
          const draft = drafts[item.id] ?? { ...EMPTY_FEEDBACK };
          const group = duplicateGroup(item.id);
          const feedbackCounts = item.feedback_summary;
          return <article key={item.id} className="rounded bg-muted/30 p-3">
            <div className="flex flex-wrap items-start gap-2">
              <input aria-label={`选择执行用例 ${item.name}`} type="checkbox" checked={selected.has(item.id)} onChange={(event) => setSelected((current) => { const next = new Set(current); event.target.checked ? next.add(item.id) : next.delete(item.id); return next; })}/>
              <div className="min-w-0 flex-1"><b>{item.name}</b><span className="ml-2 text-caption text-muted-foreground">{item.case_type.toUpperCase()} · #{item.id}</span>
                {item.latest_run ? <p className="text-caption text-muted-foreground">最近执行：{item.latest_run.status}（{item.latest_run.passed}/{item.latest_run.total} 通过，失败 {item.latest_run.failed}）</p> : <p className="text-caption text-muted-foreground">未执行</p>}
                <p className="text-caption text-muted-foreground">反馈：可用 {feedbackCounts.accepted} · 需修订 {feedbackCounts.needs_revision} · 重复 {feedbackCounts.duplicate}</p>
                {group && <p className="text-caption text-amber-700 dark:text-amber-300">疑似与 {group.case_ids.filter((id) => id !== item.id).map((id) => `#${id}`).join(", ")} 完全重复，请人工核对</p>}
              </div>
            </div>
            <details className="mt-3 border-t border-border pt-2">
              <summary className="cursor-pointer text-small font-medium">提交质量反馈与验收覆盖确认</summary>
              <div className="mt-3 grid gap-3 md:grid-cols-2">
                <label className="space-y-1 text-small">质量判断
                  <select aria-label={`质量判断 ${item.name}`} className="w-full rounded-md border border-border bg-background px-3 py-2" value={draft.verdict} onChange={(event) => changeDraft(item.id, { verdict: event.target.value as AiFeedbackVerdict })}>
                    {Object.entries(verdictLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </label>
                {draft.verdict === "duplicate" && <label className="space-y-1 text-small">重复目标
                  <select aria-label={`重复目标 ${item.name}`} className="w-full rounded-md border border-border bg-background px-3 py-2" value={draft.duplicate_of_case_id ?? ""} onChange={(event) => changeDraft(item.id, { duplicate_of_case_id: event.target.value ? Number(event.target.value) : null })}>
                    <option value="">仅标记为重复（暂不指定目标）</option>
                    {group?.case_ids.filter((id) => id !== item.id).map((id, index) => <option key={id} value={id}>{group.case_names[group.case_ids.indexOf(id)]} · #{id}</option>)}
                  </select>
                </label>}
              </div>
              {draft.verdict === "accepted" && <fieldset className="mt-3 rounded border border-border p-3"><legend className="px-1 text-small font-medium">此用例确认覆盖的验收条件</legend>
                <div className="space-y-2">{req.acceptance.map((criterion) => <label key={criterion} className="flex items-start gap-2 text-small"><input type="checkbox" checked={draft.covered_acceptance.includes(criterion)} onChange={(event) => changeDraft(item.id, { covered_acceptance: event.target.checked ? [...draft.covered_acceptance, criterion] : draft.covered_acceptance.filter((value) => value !== criterion) })}/><span>{criterion}</span></label>)}</div>
              </fieldset>}
              <label className="mt-3 block space-y-1 text-small">备注（可选）<Textarea aria-label={`反馈备注 ${item.name}`} rows={2} maxLength={2000} className="w-full" value={draft.note} onChange={(event) => changeDraft(item.id, { note: event.target.value })} placeholder="说明需要调整的地方或重复依据"/></label>
              <Button className="mt-3" onClick={() => submitFeedback(item)} disabled={saving === item.id}>{saving === item.id ? "保存中…" : "保存反馈"}</Button>
            </details>
          </article>;
        })}</div> : <p className="mt-2 text-caption text-muted-foreground">尚无关联用例</p>}
      </section>)}
    </div>}
  </Card>;
}
