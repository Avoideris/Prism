"use client";

import { useState } from "react";
import Link from "next/link";
import { Plus, Search, Loader2, Trash2, FlaskConical } from "lucide-react";
import { mutate } from "swr";
import { PageHeader, Button, Card, Modal, Input, Select, MethodBadge, EmptyState } from "@/components/ui";
import { useProjects, useCases, createCase, type TestCaseItem } from "@/lib/hooks";
import api from "@/lib/api";

/** 用例管理 —— 对接后端真实 API。 */
export default function CasesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const [keyword, setKeyword] = useState("");
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ name: "", case_type: "api", method: "GET", url: "" });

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
    if (!form.name.trim() || !activePid) return;
    setSaving(true);
    try {
      await createCase({ project_id: activePid, ...form });
      await mutate(cacheKey);
      setOpen(false);
      setForm({ name: "", case_type: "api", method: "GET", url: "" });
    } catch (e) {
      alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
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
                  <th className="px-4 py-3">方法</th>
                  <th className="px-4 py-3">URL</th>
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
                    <td className="px-4 py-3">
                      {c.method ? <MethodBadge method={c.method} /> : <span className="text-muted-foreground">—</span>}
                    </td>
                    <td className="px-4 py-3 font-mono text-small text-muted-foreground">{c.url || "—"}</td>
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
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">用例名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：登录成功用例"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">类型</label>
              <Select
                className="w-full"
                value={form.case_type}
                onChange={(e) => setForm({ ...form, case_type: e.target.value })}
              >
                <option value="api">API</option>
                <option value="ui">UI</option>
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">方法</label>
              <Select
                className="w-full"
                value={form.method}
                onChange={(e) => setForm({ ...form, method: e.target.value })}
              >
                <option>GET</option>
                <option>POST</option>
                <option>PUT</option>
                <option>DELETE</option>
              </Select>
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">URL</label>
            <Input
              className="w-full font-mono"
              value={form.url}
              onChange={(e) => setForm({ ...form, url: e.target.value })}
              placeholder="/api/xxx"
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
