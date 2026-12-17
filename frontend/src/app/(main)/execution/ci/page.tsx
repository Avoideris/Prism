"use client";

import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";

import { useEffect, useState } from "react";
import { Copy, KeyRound, Plus, Terminal, Trash2, Webhook } from "lucide-react";
import {
  Button,
  Card,
  Column,
  EmptyState,
  Field,
  Input,
  Modal,
  PageHeader,
  Select,
  Switch,
  Table,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import {
  CiTriggerItem,
  createCiTrigger,
  deleteCiTrigger,
  regenerateCiToken,
  updateCiTrigger,
  useCases,
  useCiTriggers,
  usePerfGroups,
  usePerfPlans,
  useProjects,
  useSuites,
} from "@/lib/hooks";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

/** CI 触发：为用例/套件生成 Webhook，供 Jenkins/GitLab CI 等调用。 */
export default function CiPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: triggers, isLoading } = useCiTriggers(activeProject);
  const bulk = useBulkSelection<CiTriggerItem>(!activeProject || isLoading ? [] : triggers ?? [], `execution-ci:${activeProject}`);
  const { data: cases } = useCases(activeProject);
  const { data: suites } = useSuites(activeProject);
  const { data: perfPlans } = usePerfPlans(activeProject);
  const perfPlanId = perfPlans?.[0]?.id ?? null;
  const { data: perfGroups } = usePerfGroups(perfPlanId);

  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ name: "", target_type: "case", target_id: 0, callback_url: "" });
  // perf 目标的下拉项（id→展示名）：plan/group 拼名
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [errs, setErrs] = useState<{ name?: string; target?: string }>({});
  const [copied, setCopied] = useState<number | null>(null);
  const [copiedCurl, setCopiedCurl] = useState<number | null>(null);
  // 服务端渲染时没有 window，地址只能挂载后再补。这一列显示的是**能直接粘去
  // curl 的完整地址**，所以要带上 origin，不能只显示后端给的路径。
  const [origin, setOrigin] = useState("");
  useEffect(() => setOrigin(window.location.origin), []);

  const perfOptions = (perfGroups ?? []).map((g) => ({
    id: g.id,
    name: `${perfPlans?.find((p) => p.id === g.plan_id)?.name ?? "计划"} / ${g.name}（${
      g.users
    } 并发${g.stages.length > 0 ? ` · 阶梯${g.stages.length}段` : ""}）`,
  }));
  const targetOptions: { id: number; name: string }[] =
    form.target_type === "suite" ? suites ?? [] : form.target_type === "perf" ? perfOptions : cases ?? [];

  /** 行内操作统一的失败出口：写不进去必须在页面上说话，不能只留一个 rejected promise。 */
  function fail(what: string, e: unknown) {
    setErr(`${what}失败：${apiErrorMessage(e)}`);
  }

  function fullUrl(t: CiTriggerItem) {
    return `${origin}${t.webhook_url ?? ""}`;
  }

  /** 一条能直接跑的调用命令：token 走请求头，body 至少是 `{}`（缺 body 会 422）。 */
  function curlFor(t: CiTriggerItem) {
    return [
      `curl -X POST "${fullUrl(t)}"`,
      `  -H "X-CI-Token: ${t.token}"`,
      `  -H "Content-Type: application/json"`,
      `  -d '{}'`,
    ].join(" \\\n");
  }

  async function handleCreate() {
    if (!activeProject) return;
    const e: { name?: string; target?: string } = {};
    if (!form.name.trim()) e.name = "请输入触发器名称";
    if (!form.target_id) e.target = "请选择执行目标";
    setErrs(e);
    if (Object.keys(e).length) return;
    setSaving(true);
    setErr("");
    try {
      await createCiTrigger({
        project_id: activeProject,
        name: form.name.trim(),
        target_type: form.target_type,
        target_id: form.target_id,
        // 空串在后端归一成 null（= 不回调）；不传的话新建的触发器也没差别，
        // 但显式给出去，页面上的表单和库里的值才是同一件事。
        callback_url: form.callback_url.trim(),
      });
      setOpen(false);
      setForm({ name: "", target_type: "case", target_id: 0, callback_url: "" });
    } catch (e) {
      // 这里以前取的是 `(e as {detail}).detail`——拦截器早就把传输层错误归一成
      // `Error(人话)` 了，`detail` 一律 undefined，于是后端说什么都显示「创建失败」。
      setErr(apiErrorMessage(e, "创建失败"));
    } finally {
      setSaving(false);
    }
  }

  async function copyUrl(t: CiTriggerItem) {
    try {
      await navigator.clipboard.writeText(fullUrl(t));
      setCopied(t.id);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      setErr("复制失败，请手动复制");
    }
  }

  async function copyCurl(t: CiTriggerItem) {
    try {
      await navigator.clipboard.writeText(curlFor(t));
      setCopiedCurl(t.id);
      setTimeout(() => setCopiedCurl(null), 1500);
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
              : "inline-flex rounded px-2 py-0.5 text-small font-medium text-foreground"
          }
        >
          {r.target_type === "suite" ? "套件" : r.target_type === "perf" ? "压测" : "用例"} #{r.target_id}
        </span>
      ),
    },
    {
      key: "webhook_url",
      title: "Webhook 地址",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <code
            data-ci-url
            className="truncate rounded bg-muted px-1.5 py-0.5 font-mono text-small text-muted-foreground"
          >
            {fullUrl(r) || r.webhook_url}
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
      key: "callback_url",
      title: "状态回调",
      render: (r) =>
        r.callback_url ? (
          // 回调是异步链，失败只写在接口响应的 data.callback 里；列表里至少要让用户
          // 看见"这条触发器跑完会往外推"。悬停给完整地址（列里放不下长 URL）。
          <code
            title={r.callback_url}
            className="block max-w-[16rem] truncate font-mono text-small text-muted-foreground"
          >
            {r.callback_url}
          </code>
        ) : (
          <span className="text-small text-faint-foreground">不回调</span>
        ),
    },
    {
      key: "enabled",
      title: "状态",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <Switch
            label={r.enabled ? "已启用" : "已停用"}
            checked={!!r.enabled}
            onChange={async (v) => {
              if (!activeProject) return;
              setErr("");
              try {
                await updateCiTrigger(activeProject, r.id, { enabled: v });
              } catch (e) {
                // 这条以前是裸 await：后端没有 PUT 路由，405 的 rejection 没人接，
                // 开关弹回原位、页面上一个字都没有（§5.47）。
                fail(v ? "启用" : "停用", e);
              }
            }}
          />
          <span data-ci-state className="text-small text-muted-foreground">
            {r.enabled ? "已启用" : "已停用"}
          </span>
        </div>
      ),
    },
    {
      key: "actions",
      title: "操作",
      render: (r) => (
        <div className="flex items-center gap-3">
          <button
            onClick={() => copyCurl(r)}
            className="shrink-0 text-muted-foreground transition-colors hover:text-foreground"
            aria-label="复制调用命令"
            title="复制调用命令（含 X-CI-Token 请求头）"
          >
            {copiedCurl === r.id ? (
              <span className="text-small text-success">已复制</span>
            ) : (
              <Terminal className="h-4 w-4" />
            )}
          </button>
          <button
            onClick={async () => {
              if (
                activeProject &&
                confirm("重置 Token 后旧的 Webhook 地址将失效，确认？")
              ) {
                setErr("");
                try {
                  await regenerateCiToken(activeProject, r.id);
                } catch (e) {
                  fail("重置 Token", e);
                }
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
                setErr("");
                try {
                  await deleteCiTrigger(activeProject, r.id);
                } catch (e) {
                  fail("删除", e);
                }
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
              setErrs({});
              setOpen(true);
            }}
            disabled={!activeProject}
          >
            <Plus className="h-4 w-4" />
            新建触发器
          </Button>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="CI 触发" />
      ) : (
      <>
      <div className="flex items-center gap-3">
        <span className="text-small text-muted-foreground">项目</span>
        <Select
          className="w-56"
          aria-label="选择项目"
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
            {/* 这段以前印的是 `?token=YOUR_TOKEN`，而端点要的是 X-CI-Token 请求头——
                照抄必得 422（真机验过）。每行操作里的「复制调用命令」直接给这一份、
                并带上该触发器自己的 token。 */}
            <code
              data-ci-howto
              className="block whitespace-pre rounded bg-muted px-2 py-1.5 font-mono text-small text-foreground"
            >
              {`curl -X POST "${origin || "http://your-host"}/api/v1/ci/trigger" \\
  -H "X-CI-Token: <触发器 token>" \\
  -H "Content-Type: application/json" \\
  -d '{}'`}
            </code>
            <p className="mt-2 text-caption text-muted-foreground">
              无需登录认证，凭 token 触发；token 走
              <code className="text-foreground"> X-CI-Token </code>
              请求头，不是 query 参数。请求体可给
              <code className="text-foreground"> env_id </code>
              指定执行环境（不给则不指定环境，接口步骤可能因缺 base_url 拼不出完整 URL）；
              没有请求体会被判成参数缺失，最少也要发
              <code className="text-foreground"> {"{}"} </code>。
            </p>
          </div>
        </div>
      </Card>

      {err && (
        <div
          data-ci-error
          className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive"
        >
          {err}
        </div>
      )}

      <BulkToolbar selection={bulk} actions={[
        { label: "批量启用", eligible: (row) => !row.enabled,
          confirm: (rows) => `确定启用所选 ${rows.length} 个触发器？`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await updateCiTrigger(activeProject, row.id, { enabled: true }); } },
        { label: "批量停用", eligible: (row) => row.enabled,
          confirm: (rows) => `确定停用所选 ${rows.length} 个触发器？已开始的执行不会因此中止。`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await updateCiTrigger(activeProject, row.id, { enabled: false }); } },
        { label: "批量删除", danger: true,
          confirm: (rows) => `确定永久删除所选 ${rows.length} 个触发器？此操作无法撤销。`,
          run: async (row) => { if (!activeProject) throw new Error("请先选择项目"); await deleteCiTrigger(activeProject, row.id); } },
      ]} />

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !triggers || triggers.length === 0 ? (
        <EmptyState title="暂无 CI 触发器，点击右上角新建" />
      ) : (
        <Table columns={columns} data={triggers} selection={bulk} />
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
          <Field label="触发器名称" required error={errs.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!errs.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (errs.name) setErrs((p) => ({ ...p, name: undefined }));
              }}
              placeholder="如：主干冒烟测试"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">目标类型</label>
            <Select
              className="w-full"
              value={form.target_type}
              onChange={(e) => setForm({ ...form, target_type: e.target.value, target_id: 0 })}
            >
              <option value="case">单个用例</option>
              <option value="suite">用例套件</option>
              <option value="perf">性能压测</option>
            </Select>
          </div>
          <div>
            <label className="mb-1.5 flex items-center gap-1 text-small text-muted-foreground">
              选择{form.target_type === "suite" ? "套件" : form.target_type === "perf" ? "性能线程组" : "用例"}
              <span className="text-destructive">*</span>
            </label>
            <Select
              className="w-full"
              value={String(form.target_id || "")}
              error={!!errs.target}
              onChange={(e) => {
                setForm({ ...form, target_id: Number(e.target.value) });
                if (errs.target) setErrs((p) => ({ ...p, target: undefined }));
              }}
            >
              <option value="">请选择…</option>
              {targetOptions.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </Select>
            {errs.target && (
              <p role="alert" className="mt-1 text-caption text-destructive">
                {errs.target}
              </p>
            )}
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              状态回调地址（可选）
            </label>
            <Input
              className="w-full"
              value={form.callback_url}
              onChange={(e) => setForm({ ...form, callback_url: e.target.value })}
              placeholder="https://ci.example.com/hook"
            />
            <p className="mt-1.5 text-caption text-faint-foreground">
              填了之后，执行完成平台会主动 POST 一份终态 JSON 到这个地址（含
              status / record_id / 通过失败数 / 报告路径）。压测那种要跑几分钟的场景，
              比让 CI 挂长连接等响应更稳。必须是 http / https 开头的完整地址。
            </p>
          </div>
        </div>
      </Modal>
      </>
      )}
    </div>
  );
}
