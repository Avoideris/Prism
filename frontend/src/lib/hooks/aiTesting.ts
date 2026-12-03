import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

export interface AITestSourceItem {
  id: number;
  source_type: string;
  name: string;
  url: string | null;
  parser: string | null;
  notes: string | null;
  char_count: number;
  created_at: string | null;
}

export interface AITestRequirementItem {
  id: number;
  requirement_key: string;
  title: string;
  description: string | null;
  priority: string;
  source_ref: string | null;
  rules: string[];
}

export interface AITestCaseDraftItem {
  id: number;
  job_id: number;
  name: string;
  case_type: "api" | "ui";
  role_label: string | null;
  module_name: string;
  phase: "legacy" | "smoke" | "remaining";
  review_status: "draft" | "approved" | "rejected" | "published";
  confidence: number | null;
  requirement_keys: string[];
  rationale: string | null;
  payload: Record<string, unknown>;
  source_refs: string[];
  validation_error: string | null;
  published_case_id: number | null;
  created_at: string | null;
}

export interface AITestJobItem {
  id: number;
  project_id: number;
  created_by: number;
  llm_config_id: number | null;
  name: string;
  scope: "api" | "ui" | "all";
  coverage: "smoke" | "core" | "full";
  status: string;
  stage: string;
  progress: number;
  project_url: string | null;
  test_context: string | null;
  workflow_mode: "legacy" | "staged";
  phase: "legacy" | "smoke" | "remaining";
  smoke_record_id: number | null;
  has_credentials: boolean;
  credential_labels: string[];
  skill_names: string[];
  options: { max_cases?: number };
  source_summary: string | null;
  usage: {
    model?: string | null;
    provider?: string;
    diag?: {
      candidate_count?: number;
      succeeded?: string;
      current_model?: { id: number; name: string; model: string };
      attempts?: { id?: number; name: string; model?: string; ok: boolean; error: string; duration_ms?: number }[];
    };
  } | null;
  error: string | null;
  cancel_requested: boolean;
  source_count: number;
  requirement_count: number;
  case_count: number;
  published_count: number;
  started_at: string | null;
  completed_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface AITestJobDetail extends AITestJobItem {
  sources: AITestSourceItem[];
  requirements: AITestRequirementItem[];
  cases: AITestCaseDraftItem[];
  smoke_result?: { record_id: number; status: string; total: number; passed: number; failed: number; skipped: number; error: string | null } | null;
  smoke_suites?: Array<{ id: number; name: string; case_count: number }>;
  execution_records?: Array<{ record_id: number; mode: "run" | "precheck"; status: string; total: number; passed: number; failed: number; skipped: number }>;
}

export interface AITestLoginRole { label: string; username: string; password: string }

const jobKey = (id: number) => `/ai-testing/jobs/${id}`;

export function useAITestJobs(projectId?: number | null) {
  const key = `/ai-testing/jobs${projectId ? `?project_id=${projectId}` : ""}`;
  return useApi<AITestJobItem[]>(key, { refreshInterval: 5000 });
}

export function useAITestJob(id?: number | null) {
  return useApi<AITestJobDetail>(id ? jobKey(id) : null, { refreshInterval: 3000 });
}

export async function createAITestJob(data: {
  project_id: number;
  name: string;
  llm_config_id?: number | null;
  scope: "api" | "ui" | "all";
  coverage: "smoke" | "core" | "full";
  workflow_mode: "staged" | "legacy";
  project_url?: string | null;
  test_context?: string | null;
  login_username?: string | null;
  login_password?: string | null;
  credentials?: AITestLoginRole[];
  skill_names: string[];
  max_cases: number;
}) {
  const res = (await api.post("/ai-testing/jobs", data)) as { data: AITestJobItem };
  await mutate((key) => typeof key === "string" && key.startsWith("/ai-testing/jobs"));
  return res.data;
}

export async function updateAITestJobInput(jobId: number, data: {
  project_url?: string | null;
  test_context?: string | null;
  login_username?: string;
  login_password?: string;
  credentials?: AITestLoginRole[];
}) {
  await api.patch(jobKey(jobId), data);
  await mutate(jobKey(jobId));
}

export async function deleteAITestJobCredential(jobId: number, label: string) {
  await api.delete(`${jobKey(jobId)}/credentials/${encodeURIComponent(label)}`);
  await mutate(jobKey(jobId));
}

export async function uploadAITestSource(jobId: number, file: File) {
  const form = new FormData();
  form.append("file", file);
  await api.post(`/ai-testing/jobs/${jobId}/sources/file`, form, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 120000,
  });
  await mutate(jobKey(jobId));
}

export async function addAITestUrl(jobId: number, url: string, name?: string) {
  await api.post(`/ai-testing/jobs/${jobId}/sources/url`, { url, name: name || null });
  await mutate(jobKey(jobId));
}

export async function deleteAITestSource(jobId: number, sourceId: number) {
  await api.delete(`/ai-testing/jobs/${jobId}/sources/${sourceId}`);
  await mutate(jobKey(jobId));
}

export async function startAITestJob(jobId: number) {
  await api.post(`/ai-testing/jobs/${jobId}/start`, {});
  await Promise.all([
    mutate(jobKey(jobId)),
    mutate((key) => typeof key === "string" && key.startsWith("/ai-testing/jobs?")),
  ]);
}

export async function runAITestSmoke(jobId: number) {
  const res = (await api.post(`/ai-testing/jobs/${jobId}/run-smoke`, {})) as { data: { record_id: number } };
  await mutate(jobKey(jobId));
  return res.data;
}

export async function runAITestCases(jobId: number) {
  const res = (await api.post(`/ai-testing/jobs/${jobId}/run-cases`, {})) as { data: { record_id: number } };
  await mutate(jobKey(jobId));
  return res.data;
}

export async function runAITestPrecheck(jobId: number) {
  const res = (await api.post(`/ai-testing/jobs/${jobId}/precheck`, {})) as { data: { record_id: number } };
  await mutate(jobKey(jobId));
  return res.data;
}

export async function continueAITestAfterSmoke(jobId: number) {
  await api.post(`/ai-testing/jobs/${jobId}/continue`, {});
  await mutate(jobKey(jobId));
}

export async function cancelAITestJob(jobId: number) {
  await api.post(`/ai-testing/jobs/${jobId}/cancel`, {});
  await mutate(jobKey(jobId));
}

export async function updateAITestDraft(
  jobId: number,
  draftId: number,
  data: { review_status?: "draft" | "approved" | "rejected"; name?: string; payload?: Record<string, unknown>; role_label?: string; module_name?: string },
) {
  await api.patch(`/ai-testing/jobs/${jobId}/cases/${draftId}`, data);
  await mutate(jobKey(jobId));
}

export async function approveAllAITestDrafts(jobId: number): Promise<{
  ids: number[]; reviewed: number; skipped: number;
}> {
  const res = (await api.post(`${jobKey(jobId)}/cases/approve-all`, {})) as {
    data: { ids: number[]; reviewed: number; skipped: number };
  };
  await mutate(jobKey(jobId));
  return res.data;
}

export async function publishAITestCases(jobId: number, draftIds: number[]) {
  const res = (await api.post(`/ai-testing/jobs/${jobId}/publish`, { draft_ids: draftIds })) as {
    message: string;
    data: Array<{ draft_id: number; case_id: number; name: string }>;
  };
  await Promise.all([
    mutate(jobKey(jobId)),
    mutate((key) => typeof key === "string" && key.startsWith("/design/cases")),
    mutate((key) => typeof key === "string" && key.startsWith("/design/case-folders?")),
  ]);
  return res;
}

export async function deleteAITestJob(jobId: number) {
  await api.delete(`/ai-testing/jobs/${jobId}`);
  await mutate((key) => typeof key === "string" && key.startsWith("/ai-testing/jobs"));
}
