"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import dynamic from "next/dynamic";
import { Plus, Search, Loader2, Trash2, FlaskConical, FileCode, Video } from "lucide-react";
import { mutate } from "swr";
import { PageHeader, Button, Card, Field, Modal, Input, Select, EmptyState } from "@/components/ui";
import { useProjects, useCases, createCase, type TestCaseItem } from "@/lib/hooks";
import { formatDateTime } from "@/lib/utils";
import api, { apiErrorMessage } from "@/lib/api";
import { BrowserRecorderModal } from "@/components/case-editor/BrowserRecorderModal";

const loadScriptLibraryModal = () =>
  import("@/components/case-editor/ScriptLibraryModal");
const ScriptLibraryModal = dynamic(
  () => loadScriptLibraryModal().then((module) => module.ScriptLibraryModal),
  { ssr: false }
);

function getStepCount(item: TestCaseItem): number {
  const raw = item.case_type === "ui" ? item.ui_steps : item.api_steps;
  if (!raw) return 0;
  try {
    const steps = JSON.parse(raw) as Array<{ api_id?: number; api_ids?: number[] }>;
    if (!Array.isArray(steps)) return 0;
    return item.case_type === "api"
      ? steps.reduce(
          (count, step) => count + (step.api_ids?.length ?? (step.api_id ? 1 : 0)),
          0
        )
      : steps.length;
  } catch {
    return 0;
  }
}

/** 用例管理 —— 对接后端真实 API。 */
export default function CasesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const [keyword, setKeyword] = useState("");
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [scriptLibOpen, setScriptLibOpen] = useState(false);
  const [recorderOpen, setRecorderOpen] = useState(false);
  const [form, setForm] = useState({ name: "", case_type: "api" });
  const [nameError, setNameError] = useState("");
  const router = useRouter();

  const activePid = projectId ?? projects?.[0]?.id ?? null;
  const { data: cases, isLoading } = useCases(activePid, keyword || undefined);

  const cacheKey = (() => {
    const p = new URLSearchParams();
    if (activePid) p.set("project_id", String(activePid));
    if (keyword) p.set("keyword", keyword);
    const qs = p.toString();
    return `/design/cases${qs ? `?${qs}` : ""}`;
  })();

  async function handleSave() {
    if (!form.name.trim()) {
      setNameError("请输入用例名称");
      return;
    }
    if (!activePid) {
      alert("请先选择一个项目");
      return;
    }
    setNameError("");
    setSaving(true);
    try {
      const created = await createCase({ project_id: activePid, ...form });
      await mutate(cacheKey);
      setOpen(false);
      setForm({ name: "", case_type: "api" });
      router.push(`/design/cases/${created.id}`);
    } catch (e) {
      alert("保存失败：" + apiErrorMessage(e, "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(item: TestCaseItem) {
    if (!confirm(`删除用例「${item.name}」？`)) return;
    try {
      await api.delete(`/design/cases/${item.id}`);
      await mutate(cacheKey);
    } catch {
      alert("删除失败");
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="02 / 设计"
        title="用例管理"
        description="管理测试用例（数据来自后端 API）"
        actions={
          <>
            <Select
              value={activePid ?? ""}
              onChange={(e) => setProjectId(Number(e.target.value))}
            >
              {(projects ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <div className="relative">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint-foreground" />
              <input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索用例"
                className="h-9 w-52 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button onClick={() => setOpen(true)} disabled={!activePid}>
              <Plus className="h-4 w-4" />
              新增用例
            </Button>
            <Button variant="default" onClick={() => setRecorderOpen(true)} disabled={!activePid}>
              <Video className="h-4 w-4" />
              脚本录入
            </Button>
            <Button
              variant="default"
              onClick={() => setScriptLibOpen(true)}
              onMouseEnter={() => void loadScriptLibraryModal()}
              onFocus={() => void loadScriptLibraryModal()}
              disabled={!activePid}
            >
              <FileCode className="h-4 w-4" />
              前置脚本库
            </Button>
          </>
        }
      />

      {isLoading ? (
        <div className="flex items-center justify-center py-20 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" />
          加载中…
        </div>
      ) : (cases ?? []).length === 0 ? (
        <EmptyState title="该项目下暂无用例" />
      ) : (
        <Card className="overflow-hidden p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  <th className="px-4 py-3">用例名称</th>
                  <th className="px-4 py-3">类型</th>
                  <th className="px-4 py-3">步骤数</th>
                  <th className="px-4 py-3">创建时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {(cases ?? []).map((c) => (
                  <tr
                    key={c.id}
                    className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-4 py-3">
                      <Link
                        href={`/design/cases/${c.id}`}
                        className="flex items-center gap-2.5 font-medium text-foreground transition-colors hover:text-accent"
                      >
                        <FlaskConical className="h-4 w-4 text-muted-foreground" />
                        {c.name}
                      </Link>
                    </td>
                    <td className="px-4 py-3">
                      <span className="rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
                        {c.case_type === "ui" ? "UI" : "API"}
                      </span>
                    </td>
                    <td className="px-4 py-3 tnum text-muted-foreground">{getStepCount(c)}</td>
                    <td className="px-4 py-3 text-small text-muted-foreground">
                      {formatDateTime(c.created_at)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <button
                        onClick={() => handleDelete(c)}
                        className="text-muted-foreground transition-colors hover:text-destructive"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="新增用例"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="用例名称" required error={nameError}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameError}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameError) setNameError("");
              }}
              placeholder="如：登录成功用例"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">自动化类型</label>
            <Select
              className="w-full"
              value={form.case_type}
              onChange={(e) => setForm({ ...form, case_type: e.target.value })}
            >
              <option value="api">接口自动化</option>
              <option value="ui">UI 自动化</option>
            </Select>
            <p className="mt-2 text-caption text-muted-foreground">
              创建后进入步骤编排页面，再批量选择接口或添加 UI 操作步骤。
            </p>
          </div>
        </div>
      </Modal>

      {scriptLibOpen ? (
        <ScriptLibraryModal
          open
          onClose={() => setScriptLibOpen(false)}
          projectId={activePid}
        />
      ) : null}
      <BrowserRecorderModal
        open={recorderOpen}
        projectId={activePid}
        onClose={() => setRecorderOpen(false)}
        onCreated={(caseId) => {
          setRecorderOpen(false);
          router.push(`/design/cases/${caseId}`);
        }}
      />
    </div>
  );
}
