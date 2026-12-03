"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { Plus, Server, Trash2, Pencil, Loader2 } from "lucide-react";
import { PageHeader, Button, Card, Field, Modal, Input, Select, EmptyState } from "@/components/ui";
import {
  useProjects,
  useEnvironments,
  createEnvironment,
  updateEnvironment,
  deleteEnvironment,
  type Environment,
} from "@/lib/hooks";
import { error as toastError } from "@/lib/toast";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

/** 环境管理：选择项目 + 环境名称 + base_url —— 对接后端真实 API。 */
export default function EnvironmentsPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activePid = projectId ?? projects?.[0]?.id ?? null;
  const { data: envs, isLoading } = useEnvironments(activePid);
  const bulk = useBulkSelection<Environment>(activePid && !isLoading ? envs ?? [] : [], `project-environments:${activePid}`);

  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<Environment | null>(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ name: "", base_url: "", headers: "" });
  const [formErrors, setFormErrors] = useState<{ name?: string; base_url?: string }>({});

  function openCreate() {
    setEditing(null);
    setForm({ name: "", base_url: "", headers: "" });
    setFormErrors({});
    setOpen(true);
  }

  function openEdit(env: Environment) {
    setEditing(env);
    setForm({
      name: env.name,
      base_url: env.base_url,
      headers: env.headers ?? "",
    });
    setFormErrors({});
    setOpen(true);
  }

  async function handleSave() {
    // 必填校验前置：缺哪项就在哪个字段下方出红字
    const errs: { name?: string; base_url?: string } = {};
    if (!form.name.trim()) errs.name = "请输入环境名称";
    if (!form.base_url.trim()) errs.base_url = "请输入 Base URL";
    setFormErrors(errs);
    if (Object.keys(errs).length > 0 || !activePid) {
      if (!activePid) toastError("请先选择一个项目");
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await updateEnvironment(activePid, editing.id, {
          name: form.name,
          base_url: form.base_url,
          headers: form.headers.trim() || null,
        });
      } else {
        await createEnvironment(activePid, {
          name: form.name,
          base_url: form.base_url,
          headers: form.headers.trim() || undefined,
        });
      }
      setOpen(false);
      setForm({ name: "", base_url: "", headers: "" });
    } catch (e) {
      toastError("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(env: Environment) {
    if (!activePid) return;
    if (!confirm(`删除环境「${env.name}」？`)) return;
    try {
      await deleteEnvironment(activePid, env.id);
    } catch {
      toastError("删除失败");
    }
  }

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="02 / 项目"
        title="环境管理"
        description="为项目配置多套运行环境与 base_url"
        actions={
          <>
            <Select
              aria-label="选择项目"
              value={String(activePid ?? "")}
              onChange={(e) => setProjectId(Number(e.target.value))}
            >
              {(projects ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Button onClick={openCreate} disabled={!activePid}>
              <Plus className="h-4 w-4" />
              新增环境
            </Button>
          </>
        }
      />

      <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        confirm: (rows) => `确定删除所选 ${rows.length} 个环境？此操作无法撤销。`,
        run: async (row) => {
          if (!activePid) throw new Error("请先选择项目");
          await deleteEnvironment(activePid, row.id);
        },
      }]} />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="环境管理" />
      ) : isLoading ? (
        <div className="flex items-center justify-center py-20 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" />
          加载中…
        </div>
      ) : !envs || envs.length === 0 ? (
        <EmptyState
          title="该项目下暂无环境"
          action={
            <Button onClick={openCreate} disabled={!activePid}>
              <Plus className="h-4 w-4" /> 新增环境
            </Button>
          }
        />
      ) : (
        <Card className="overflow-hidden p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  <th className="w-12 px-4 py-3"><BulkCheckbox checked={bulk.all} onChange={bulk.toggleAll} label="选择当前可见环境" disabled={bulk.busy} /></th>
                  <th className="px-4 py-3">环境名称</th>
                  <th className="px-4 py-3">Base URL</th>
                  <th className="px-4 py-3">默认 Headers</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {envs.map((e) => (
                  <tr
                    key={e.id}
                    className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-4 py-3"><BulkCheckbox checked={bulk.selected.has(e.id)} onChange={() => bulk.toggle(e.id)} label={"选择" + e.name} disabled={bulk.busy} /></td>
                    <td className="px-4 py-3">
                      <span className="flex items-center gap-2.5 font-medium text-foreground">
                        <Server className="h-4 w-4 text-muted-foreground" />
                        {e.name}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-small text-muted-foreground">{e.base_url}</td>
                    <td className="px-4 py-3 text-muted-foreground">
                      {e.headers ? (
                        <span className="font-mono text-small">
                          {e.headers.length > 60 ? e.headers.slice(0, 60) + "…" : e.headers}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex items-center justify-end gap-1">
                        <button
                          onClick={() => openEdit(e)}
                          className="text-muted-foreground transition-colors hover:text-foreground"
                          aria-label="编辑"
                        >
                          <Pencil className="h-4 w-4" />
                        </button>
                        <button
                          onClick={() => handleDelete(e)}
                          className="text-muted-foreground transition-colors hover:text-destructive"
                          aria-label="删除"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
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
        title={editing ? "编辑环境" : "新增环境"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button
              onClick={handleSave}
              disabled={saving || !form.name.trim() || !form.base_url.trim()}
            >
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">所属项目</label>
            <Input className="w-full" value={projects?.find((p) => p.id === activePid)?.name ?? ""} disabled />
          </div>
          <Field label="环境名称" required error={formErrors.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!formErrors.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (formErrors.name) setFormErrors((p) => ({ ...p, name: undefined }));
              }}
              placeholder="如：测试环境"
            />
          </Field>
          <Field label="Base URL" required error={formErrors.base_url}>
            <Input
              className="w-full font-mono"
              value={form.base_url}
              error={!!formErrors.base_url}
              onChange={(e) => {
                setForm({ ...form, base_url: e.target.value });
                if (formErrors.base_url) setFormErrors((p) => ({ ...p, base_url: undefined }));
              }}
              placeholder="http://test-api.example.com"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">默认 Headers（可选，JSON）</label>
            <Input
              className="w-full font-mono"
              value={form.headers}
              onChange={(e) => setForm({ ...form, headers: e.target.value })}
              placeholder='{"Authorization":"Bearer xxx"}'
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
