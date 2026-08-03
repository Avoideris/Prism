"use client";

import { useState } from "react";
import { Copy, KeyRound, Plus, Trash2, Webhook } from "lucide-react";
import {
  Button,
  Card,
  Column,
  EmptyState,
  Input,
  Modal,
  PageHeader,
  Select,
  Table,
} from "@/components/ui";
import {
  CiTriggerItem,
  createCiTrigger,
  deleteCiTrigger,
  regenerateCiToken,
  updateCiTrigger,
  useCases,
  useCiTriggers,
  useProjects,
  useSuites,
} from "@/lib/hooks";

/** CI 触发：为用例/套件生成 Webhook，供 Jenkins/GitLab CI 等调用。 */
export default function CiPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: triggers, isLoading } = useCiTriggers(activeProject);
  const { data: cases } = useCases(activeProject);
  const { data: suites } = useSuites(activeProject);

  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ name: "", target_type: "case", target_id: 0 });
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [copied, setCopied] = useState<number | null>(null);

  const targetOptions = form.target_type === "suite" ? suites ?? [] : cases ?? [];

  async function handleCreate() {
    if (!activeProject || !form.name.trim() || !form.target_id) return;
    setSaving(true);
    setErr("");
    try {
      await createCiTrigger({
        project_id: activeProject,
        name: form.name.trim(),
        target_type: form.target_type,
        target_id: form.target_id,
      });
      setOpen(false);
      setForm({ name: "", target_type: "case", target_id: 0 });
    } catch (e) {
      setErr((e as { detail?: string })?.detail ?? "创建失败");
    } finally {
      setSaving(false);
    }
  }

  async function copyUrl(t: CiTriggerItem) {
    const url = `${window.location.origin}${t.webhook_url}`;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(t.id);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      setErr("复制失败，请手动复制");
    }
  }

  const columns: Column<CiTriggerItem>[] = [
    {
      key: "name",
      title: "触发器名称",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "target_type",
      title: "执行目标",
      render: (r) => (
        <span
          className={
            r.target_type === "suite"
              ? "inline-flex rounded px-2 py-0.5 text-small font-medium text-warning"
              : "inline-flex rounded px-2 py-0.5 text-small font-medium text-accent"
          }
        >
          {r.target_type === "suite" ? "套件" : "用例"} #{r.target_id}
        </span>
      ),
    },
    {
      key: "webhook_url",
      title: "Webhook 地址",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <code className="truncate rounded bg-muted px-1.5 py-0.5 font-mono text-small text-muted-foreground">
            {r.webhook_url}
          </code>
          <button
            onClick={() => copyUrl(r)}
            className="shrink-0 text-muted-foreground transition-colors hover:text-foreground"
            aria-label="复制地址"
          >
            {copied === r.id ? (
              <span className="text-small text-success">已复制</span>
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
          </button>
        </div>
      ),
    },
    {
      key: "enabled",
      title: "状态",
      render: (r) => (
        <button
          onClick={async () => {
            if (activeProject) {
              await updateCiTrigger(activeProject, r.id, { enabled: !r.enabled });
            }
          }}
          className={
            r.enabled
              ? "inline-flex rounded px-2 py-0.5 text-small font-medium text-success transition-colors hover:bg-success/10"
              : "inline-flex rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground transition-colors hover:bg-muted/80"
          }
        >
          {r.enabled ? "已启用" : "已停用"}
        </button>
      ),
    },
    {
      key: "actions",
      title: "操作",
      render: (r) => (
        <div className="flex items-center gap-3">
          <button
            onClick={async () => {
              if (
                activeProject &&
                confirm("重置 Token 后旧的 Webhook 地址将失效，确认？")
              ) {
                await regenerateCiToken(activeProject, r.id);
              }
            }}
            className="text-muted-foreground transition-colors hover:text-warning"
            aria-label="重置 Token"
            title="重置 Token"
          >
            <KeyRound className="h-4 w-4" />
          </button>
          <button
            onClick={async () => {
              if (activeProject && confirm(`删除触发器「${r.name}」？`)) {
                await deleteCiTrigger(activeProject, r.id);
              }
            }}
            className="text-muted-foreground transition-colors hover:text-destructive"
            aria-label="删除"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-10 lg:space-y-14">
      <PageHeader
        eyebrow="02 / 执行"
        title="CI 触发"
        description="生成 Webhook 地址，供 Jenkins / GitLab CI / GitHub Actions 调用触发测试"
        actions={
          <Button
            onClick={() => {
              setErr("");
              setOpen(true);
            }}
            disabled={!activeProject}
          >
            <Plus className="h-4 w-4" />
            新建触发器
          </Button>
        }
      />

      <div className="flex items-center gap-3">
        <span className="text-small text-muted-foreground">项目</span>
        <Select
          className="w-56"
          value={String(activeProject ?? "")}
          onChange={(e) => setProjectId(Number(e.target.value))}
        >
          {(projects ?? []).map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </Select>
      </div>

      {/* 使用说明 —— Minimal：发丝边框 + muted 图标，无渐变 */}
      <Card className="p-4">
        <div className="flex items-start gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-muted text-foreground">
            <Webhook className="h-4 w-4" />
          </div>
          <div className="text-body text-muted-foreground">
            <p className="mb-1.5 font-medium text-foreground">调用方式</p>
            <code className="block rounded bg-muted px-2 py-1.5 font-mono text-small text-foreground">
              curl -X POST "http://your-host/api/v1/ci/trigger?token=YOUR_TOKEN"
            </code>
            <p className="mt-2 text-caption text-muted-foreground">
              无需登录认证，凭 token 触发。可选参数：<code className="text-foreground">env_id</code> 指定执行环境。
            </p>
          </div>
        </div>
      </Card>

      {err && (
        <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
          {err}
        </div>
      )}

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !triggers || triggers.length === 0 ? (
        <EmptyState title="暂无 CI 触发器，点击右上角新建" />
      ) : (
        <Table columns={columns} data={triggers} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="新建 CI 触发器"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button
              onClick={handleCreate}
              disabled={saving || !form.name.trim() || !form.target_id}
            >
              {saving ? "创建中…" : "创建"}
            </Button>
          </>
        }
      >
        {err && (
          <div className="mb-3 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
            {err}
          </div>
        )}
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">触发器名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：主干冒烟测试"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">目标类型</label>
            <Select
              className="w-full"
              value={form.target_type}
              onChange={(e) => setForm({ ...form, target_type: e.target.value, target_id: 0 })}
            >
              <option value="case">单个用例</option>
              <option value="suite">用例套件</option>
            </Select>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              选择{form.target_type === "suite" ? "套件" : "用例"}
            </label>
            <Select
              className="w-full"
              value={String(form.target_id || "")}
              onChange={(e) => setForm({ ...form, target_id: Number(e.target.value) })}
            >
              <option value="">请选择…</option>
              {targetOptions.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
      </Modal>
    </div>
  );
}
