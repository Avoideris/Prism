"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useEffect, useMemo, useState } from "react";
import {
  Activity, Cable, Cpu, HeartPulse, Loader2, Plus, RefreshCw, RotateCw,
  Server, ShieldAlert, Trash2, Zap,
} from "lucide-react";
import {
  Button, Card, EmptyState, ErrorBanner, Field, Input, MetricCard, Modal,
  PageHeader, SectionLabel, Segmented, Select, StatusBadge, statusLabel, Table,
  type Column,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import {
  createPerfAgentHost, deletePerfAgentHost, deployPerfAgentHost,
  probePerfAgentHost, usePerfAgentHosts, usePerfAgents,
  type PerfAgentHostItem, type PerfAgentItem,
} from "@/lib/hooks";
import { formatDateTime, formatRelativeTime } from "@/lib/utils";

const EMPTY_FORM = { name: "", host: "", port: "22", username: "root", password: "" };

export default function PerfAgentsPage() {
  const agentsQuery = usePerfAgents();
  const hostsQuery = usePerfAgentHosts();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [runFilter, setRunFilter] = useState("all");
  const [now, setNow] = useState(() => Date.now());
  const [modalOpen, setModalOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [formError, setFormError] = useState("");
  const [saving, setSaving] = useState(false);
  const [action, setAction] = useState("");
  const [actionError, setActionError] = useState("");

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS);
    return () => window.clearInterval(timer);
  }, []);

  const agents = useMemo(() => agentsQuery.data ?? [], [agentsQuery.data]);
  const hosts = useMemo(() => hostsQuery.data ?? [], [hostsQuery.data]);
  const counts = useMemo(() => {
    const c = { online: 0, busy: 0, offline: 0 };
    for (const a of agents) {
      if (a.status === "online") c.online += 1;
      else if (a.status === "busy") c.busy += 1;
      else c.offline += 1;
    }
    return c;
  }, [agents]);
  const hostBulk = useBulkSelection<PerfAgentHostItem>(hostsQuery.isLoading || hostsQuery.error ? [] : hosts, "execution-perf-agent-hosts");
  const hostIdle = (host: PerfAgentHostItem) => host.deploy_status !== "provisioning" && host.agent?.status !== "busy" && host.agent?.current_run_id == null;
  const sshOnline = hosts.filter((h) => h.ssh_status === "online").length;
  const totalRequests = agents.reduce((sum, a) => sum + (a.total_requests || 0), 0);

  const statusOptions = useMemo(
    () => [
      { value: "all" as StatusFilter, label: `全部 ${agents.length}` },
      { value: "online" as StatusFilter, label: `在线 ${counts.online}` },
      { value: "busy" as StatusFilter, label: `在跑 ${counts.busy}` },
      { value: "offline" as StatusFilter, label: `掉线 ${counts.offline}` },
    ],
    [agents.length, counts]
  );
  const runOptions = useMemo(() => {
    const ids = Array.from(new Set(
      agents.map((a) => a.current_run_id).filter((v): v is number => typeof v === "number")
    )).sort((a, b) => a - b);
    return [
      { value: "all", label: "全部运行" },
      ...ids.map((id) => ({ value: String(id), label: `运行 #${id}` })),
      { value: "idle", label: "空闲机器" },
    ];
  }, [agents]);
  const rows = useMemo(
    () => agents.filter((a) => {
      if (statusFilter !== "all" && a.status !== statusFilter) return false;
      if (runFilter === "idle") return a.current_run_id == null;
      if (runFilter !== "all") return String(a.current_run_id) === runFilter;
      return true;
    }),
    [agents, statusFilter, runFilter]
  );

  const columns: Column<PerfAgentItem>[] = [
    { key: "name", title: "机器", render: (a) => <span className="font-medium">{a.name || `机器 #${a.id}`}</span> },
    { key: "status", title: "状态", render: (a) => <StatusBadge status={a.status} /> },
    { key: "host", title: "容器", render: (a) => (
      <span className="tnum text-muted-foreground">
        {jsonText(a.host_info, "ip")} · {jsonText(a.host_info, "hostname")} · pid {jsonText(a.host_info, "pid")}
      </span>
    ) },
    { key: "capabilities", title: "能力", render: (a) => (
      <span className="text-muted-foreground">
        {jsonText(a.capabilities, "engine")} · locust {jsonText(a.capabilities, "locust")}
      </span>
    ) },
    { key: "run", title: "当前运行", render: (a) => a.current_run_id == null
      ? <span className="text-muted-foreground">空闲</span>
      : <span className="tnum text-vermilion">运行 #{a.current_run_id}</span> },
    { key: "heartbeat", title: "最近心跳", render: (a) => (
      <span className="tnum text-muted-foreground" title={formatDateTime(a.last_heartbeat_at)}>
        {formatRelativeTime(a.last_heartbeat_at, now)}
      </span>
    ) },
    { key: "total_runs", title: "累计轮次", render: (a) => <span>{a.total_runs ?? 0}</span> },
    { key: "total_requests", title: "累计请求", render: (a) => <span>{(a.total_requests ?? 0).toLocaleString("zh-CN")}</span> },
  ];

  async function refreshAll() {
    await Promise.all([agentsQuery.mutate(), hostsQuery.mutate()]);
  }

  async function submitHost() {
    setFormError("");
    const port = Number(form.port);
    if (!form.name.trim() || !form.host.trim() || !form.username.trim() || !form.password) {
      setFormError("请填完机器名称、IP、账号和密码");
      return;
    }
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      setFormError("SSH 端口必须在 1~65535 之间");
      return;
    }
    setSaving(true);
    try {
      await createPerfAgentHost({ ...form, port });
      setModalOpen(false);
      setForm(EMPTY_FORM);
    } catch (error) {
      setFormError(apiErrorMessage(error, "新增 SSH 施压机失败"));
    } finally {
      setSaving(false);
    }
  }

  async function runAction(key: string, work: () => Promise<unknown>) {
    setAction(key);
    setActionError("");
    try {
      await work();
    } catch (error) {
      setActionError(apiErrorMessage(error, "操作失败"));
    } finally {
      setAction("");
    }
  }

  const loading = agentsQuery.isLoading || hostsQuery.isLoading;
  const refreshing = agentsQuery.isValidating || hostsQuery.isValidating;

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="02 / 执行"
        title="压测机群"
        description="先连接 SSH，确认可达后按需部署施压程序；已部署的机器分担并发并汇总结果"
        actions={<div className="flex items-center gap-2">
          <Button onClick={() => setModalOpen(true)}><Plus className="h-4 w-4" /> SSH 接入</Button>
          <Button variant="default" onClick={refreshAll} disabled={refreshing}>
            {refreshing ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
            刷新
          </Button>
        </div>}
      />

      {agentsQuery.error && <ErrorBanner><span className="inline-flex items-center gap-1.5">
        <ShieldAlert className="h-3.5 w-3.5" />{apiErrorMessage(agentsQuery.error, "读取 agent 名册失败")}
      </span></ErrorBanner>}
      {hostsQuery.error && <ErrorBanner>{apiErrorMessage(hostsQuery.error, "读取 SSH 托管主机失败")}</ErrorBanner>}
      {actionError && <ErrorBanner>{actionError}</ErrorBanner>}

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <MetricCard label="SSH 可达" value={`${sshOnline}/${hosts.length}`} />
        <MetricCard label="在线待命" value={counts.online} />
        <MetricCard label="在跑" value={counts.busy} />
        <MetricCard label="掉线" value={counts.offline} />
        <MetricCard label="累计请求" value={totalRequests.toLocaleString("zh-CN")} />
      </div>

      <section className="space-y-4">
        <SectionLabel index="01" title="SSH 托管节点" />
        <BulkToolbar selection={hostBulk} actions={[{
          label: "批量移除", danger: true, eligible: hostIdle,
          confirm: (rows) => `确定停止所选 ${rows.length} 台机器上的 Agent 并移出机群？部署中和正在参与压测的机器不参与操作，此操作会移除托管配置。`,
          run: (row) => deletePerfAgentHost(row.id),
        }]} />
        {loading && hosts.length === 0 ? <LoadingCard /> : hosts.length === 0 ? (
          <EmptyState title="还没有 SSH 托管节点。点击“SSH 接入”测试连接，部署可稍后手动进行。" />
        ) : <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {hosts.map((host) => <ManagedHostCard
            key={host.id} host={host} now={now} action={action}
            selection={{ checked: hostBulk.selected.has(host.id), toggle: () => hostBulk.toggle(host.id), busy: hostBulk.busy }}
            onProbe={() => void runAction(`probe:${host.id}`, () => probePerfAgentHost(host.id))}
            onDeploy={() => void runAction(`deploy:${host.id}`, () => deployPerfAgentHost(host.id))}
            onDelete={() => {
              if (!window.confirm(`确定停止 ${host.name} 上的 agent 并移出机群？`)) return;
              void runAction(`delete:${host.id}`, () => deletePerfAgentHost(host.id));
            }}
          />)}
        </div>}
      </section>

      <section className="space-y-4">
        <SectionLabel index="02" title="Agent 心跳与调度" />
        {loading && agents.length === 0 ? <LoadingCard /> : agents.length === 0 ? (
          <EmptyState title="暂无已注册 agent。SSH 部署成功后，远程守护进程会自动注册并开始心跳。" />
        ) : <>
          <div className="flex flex-wrap items-center gap-3">
            <Segmented options={statusOptions} value={statusFilter} onChange={setStatusFilter} />
            <Select value={runFilter} onChange={(e) => setRunFilter(e.target.value)} aria-label="运行中选择器">
              {runOptions.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </Select>
            <span className="text-caption text-muted-foreground tnum">显示 {rows.length} / {agents.length} 台</span>
          </div>
          {rows.length === 0 ? <EmptyState title={`当前筛选条件下没有机器（已筛掉 ${agents.length} 台）`} /> : (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {rows.map((agent) => <AgentCard key={agent.id} agent={agent} now={now} />)}
            </div>
          )}
          <Table columns={columns} data={rows} empty="当前筛选条件下没有机器" />
        </>}
      </section>

      {(statusFilter !== "all" || runFilter !== "all") && agents.length > 0 && <p className="text-caption text-muted-foreground">
        已应用筛选：{statusFilter !== "all" && ` 状态=${statusLabel(statusFilter)}`}
        {runFilter !== "all" && ` 运行=${runFilter === "idle" ? "空闲机器" : `#${runFilter}`}`}
      </p>}

      <Modal
        open={modalOpen}
        onClose={() => !saving && setModalOpen(false)}
        title="连接 SSH 施压机"
        footer={<>
          <Button variant="default" onClick={() => setModalOpen(false)} disabled={saving}>取消</Button>
          <Button onClick={submitHost} disabled={saving}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}保存并测试连接
          </Button>
        </>}
      >
        <div className="space-y-4">
          <p className="text-small leading-6 text-muted-foreground">
            先验证 SSH 连接；部署 Agent 时目标机需为 Linux、已安装 Docker，且该账号可执行 docker。密码加密保存，不会在页面回显。
          </p>
          <p className="text-caption leading-6 text-muted-foreground">保存后仅测试 SSH，不会改动远端机器。连接成功后可在节点上点击“部署 Agent”；完成回连和心跳后才能参与压测。</p>
          {formError && <ErrorBanner>{formError}</ErrorBanner>}
          <Field label="机器名称" required>
            <Input autoFocus className="w-full" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如：loadgen-01" />
          </Field>
          <div className="grid grid-cols-[1fr_110px] gap-3">
            <Field label="IP / 主机名" required>
              <Input className="w-full" value={form.host} onChange={(e) => setForm({ ...form, host: e.target.value })} placeholder="192.168.0.21" />
            </Field>
            <Field label="SSH 端口" required>
              <Input type="number" min={1} max={65535} className="w-full" value={form.port} onChange={(e) => setForm({ ...form, port: e.target.value })} />
            </Field>
          </div>
          <Field label="SSH 账号" required>
            <Input className="w-full" autoComplete="username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
          </Field>
          <Field label="SSH 密码" required>
            <Input type="password" className="w-full" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
          </Field>
        </div>
      </Modal>
    </div>
  );
}

function LoadingCard() {
  return <Card className="p-8 text-center text-small text-muted-foreground">加载中…</Card>;
}

function ManagedHostCard({ host, now, action, onProbe, onDeploy, onDelete, selection }: {
  host: PerfAgentHostItem; now: number; action: string;
  selection: { checked: boolean; toggle: () => void; busy: boolean };
  onProbe: () => void; onDeploy: () => void; onDelete: () => void;
}) {
  const busy = action.endsWith(`:${host.id}`);
  return <Card lift className="space-y-4 p-5">
    <BulkCheckbox checked={selection.checked} onChange={selection.toggle} label={"选择" + host.name} disabled={selection.busy} />
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex items-center gap-2"><Cable className="h-4 w-4 text-primary" /><h3 className="truncate text-body font-semibold">{host.name}</h3></div>
        <p className="mt-1 tnum text-caption text-muted-foreground">{host.username}@{host.host}:{host.port}</p>
      </div>
      <div className="flex flex-wrap justify-end gap-2">
        <StatePill tone={host.ssh_status === "online" ? "ok" : host.ssh_status === "offline" ? "bad" : "muted"}>
          SSH {host.ssh_status === "online" ? "在线" : host.ssh_status === "offline" ? "离线" : "未检测"}
        </StatePill>
        <StatePill tone={host.deploy_status === "running" ? "ok" : host.deploy_status === "error" ? "bad" : "warn"}>
          {deployLabel(host.deploy_status)}
        </StatePill>
      </div>
    </div>
    <dl className="grid grid-cols-2 gap-x-5 gap-y-3 sm:grid-cols-4">
      <Stat label="SSH 延迟"><span className="tnum">{host.ssh_latency_ms == null ? "—" : `${host.ssh_latency_ms} ms`}</span></Stat>
      <Stat label="SSH 心跳"><span title={formatDateTime(host.last_ssh_check_at)}>{formatRelativeTime(host.last_ssh_check_at, now)}</span></Stat>
      <Stat label="Agent 状态">{host.agent ? <StatusBadge status={host.agent.status} /> : <span className="text-muted-foreground">未注册</span>}</Stat>
      <Stat label="Agent 心跳"><span title={formatDateTime(host.agent?.last_heartbeat_at)}>{formatRelativeTime(host.agent?.last_heartbeat_at ?? null, now)}</span></Stat>
    </dl>
    <p className="text-caption text-muted-foreground">{host.ready_for_load ? "可参与压测：已完成回连和任务轮询" : host.agent?.status === "busy" ? "正在参与压测" : host.deploy_status === "pending" && host.ssh_status === "online" ? "SSH 已连接；未部署 Agent，暂不参与压测" : "暂不可参与压测：等待连接、部署或 Agent 回连"}</p>
    {host.last_error && <div className="rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2 text-caption text-destructive">{host.last_error}</div>}
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
      <span className="text-caption text-muted-foreground">{host.last_deployed_at ? `最近部署 ${formatRelativeTime(host.last_deployed_at, now)}` : "尚未完成部署"}</span>
      <div className="flex items-center gap-2">
        <Button size="sm" variant="default" onClick={onProbe} disabled={busy}>
          {action === `probe:${host.id}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Activity className="h-3.5 w-3.5" />}测试连接
        </Button>
        <Button size="sm" variant="default" onClick={onDeploy} disabled={busy || host.deploy_status === "provisioning" || host.ssh_status !== "online"}>
          {action === `deploy:${host.id}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCw className="h-3.5 w-3.5" />}{host.last_deployed_at ? "重新部署" : "部署 Agent"}
        </Button>
        <Button size="sm" variant="ghost" onClick={onDelete} disabled={busy || host.deploy_status === "provisioning"}>
          {action === `delete:${host.id}` ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}移除
        </Button>
      </div>
    </div>
  </Card>;
}

function AgentCard({ agent: a, now }: { agent: PerfAgentItem; now: number }) {
  return <Card lift className="flex flex-col gap-4 p-5">
    <div className="flex items-start justify-between gap-3">
      <div className="flex min-w-0 items-center gap-2"><Server className="h-4 w-4 shrink-0 text-muted-foreground" /><span className="truncate text-body font-semibold">{a.name || `机器 #${a.id}`}</span></div>
      <StatusBadge status={a.status} />
    </div>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
      <Stat label="最近心跳"><span title={formatDateTime(a.last_heartbeat_at)}>{formatRelativeTime(a.last_heartbeat_at, now)}</span></Stat>
      <Stat label="当前运行">{a.current_run_id == null ? <span className="text-muted-foreground">空闲</span> : <span className="text-vermilion">运行 #{a.current_run_id}</span>}</Stat>
      <Stat label="容器"><span className="tnum">{jsonText(a.host_info, "ip")}</span></Stat>
      <Stat label="能力"><span>locust {jsonText(a.capabilities, "locust")}</span></Stat>
      <Stat label="累计轮次"><span>{a.total_runs ?? 0}</span></Stat>
      <Stat label="累计请求"><span>{(a.total_requests ?? 0).toLocaleString("zh-CN")}</span></Stat>
    </dl>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-border pt-3 text-caption text-muted-foreground">
      <span className="inline-flex items-center gap-1.5"><Cpu className="h-3.5 w-3.5" />{jsonText(a.capabilities, "engine")}</span>
      <span className="inline-flex items-center gap-1.5"><Zap className="h-3.5 w-3.5" />py {jsonText(a.capabilities, "python")}</span>
      <span className="inline-flex items-center gap-1.5"><HeartPulse className="h-3.5 w-3.5" />{a.status === "offline" ? "已失联" : "心跳正常"}</span>
    </div>
  </Card>;
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="flex min-w-0 flex-col gap-0.5"><dt className="text-caption uppercase tracking-wide text-muted-foreground">{label}</dt><dd className="truncate text-small text-foreground">{children}</dd></div>;
}

function StatePill({ children, tone }: { children: React.ReactNode; tone: "ok" | "bad" | "warn" | "muted" }) {
  const classes = {
    ok: "border-success/25 bg-success/10 text-success",
    bad: "border-destructive/25 bg-destructive/10 text-destructive",
    warn: "border-warning/25 bg-warning/10 text-warning",
    muted: "border-border bg-muted text-muted-foreground",
  };
  return <span className={`rounded-full border px-2 py-0.5 text-caption ${classes[tone]}`}>{children}</span>;
}

function deployLabel(status: PerfAgentHostItem["deploy_status"]): string {
  return { pending: "待部署", provisioning: "部署并验证回连", running: "部署完成", error: "部署失败" }[status];
}

type StatusFilter = "all" | "online" | "busy" | "offline";
const TICK_MS = 10_000;

function jsonText(obj: Record<string, unknown>, key: string): string {
  const value = obj?.[key];
  if (value === null || value === undefined || value === "") return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}
