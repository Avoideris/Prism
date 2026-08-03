"use client";

import { useState } from "react";
import { Plug, Plus, Trash2, Database, CheckCircle2, XCircle } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Select,
  Modal,
  Table,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useProjects,
  useDBConnections,
  createDBConnection,
  deleteDBConnection,
  testDBConnection,
  type DBConnection,
} from "@/lib/hooks";

const DIALECTS = [
  { value: "mysql", label: "MySQL", port: 3306 },
  { value: "dm", label: "达梦 DM", port: 5236 },
  { value: "kingbase", label: "人大金仓 Kingbase", port: 54321 },
  { value: "kingdata", label: "KingData", port: 3306 },
];

export default function DatabasesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: conns, isLoading } = useDBConnections(activeProject);
  const [open, setOpen] = useState(false);
  const [testing, setTesting] = useState<number | null>(null);
  const [testResult, setTestResult] = useState<Record<number, boolean>>({});
  const [form, setForm] = useState({
    name: "",
    dialect: "mysql",
    host: "localhost",
    port: 3306,
    username: "",
    password: "",
    database: "",
  });

  async function handleCreate() {
    if (!activeProject || !form.name.trim() || !form.host.trim()) return;
    await createDBConnection({ project_id: activeProject, ...form });
    setOpen(false);
    setForm({
      name: "",
      dialect: "mysql",
      host: "localhost",
      port: 3306,
      username: "",
      password: "",
      database: "",
    });
  }

  async function handleTest(id: number) {
    setTesting(id);
    try {
      const res = await testDBConnection(id);
      setTestResult((prev) => ({ ...prev, [id]: res.data.reachable }));
    } catch {
      setTestResult((prev) => ({ ...prev, [id]: false }));
    } finally {
      setTesting(null);
    }
  }

  const columns: Column<DBConnection>[] = [
    {
      key: "name",
      title: "连接名称",
      render: (r) => (
        <div className="flex items-center gap-2.5">
          <Database className="h-4 w-4 text-muted-foreground" />
          <span className="font-medium text-foreground">{r.name}</span>
        </div>
      ),
    },
    {
      key: "dialect",
      title: "数据库类型",
      render: (r) => (
        <span className="inline-flex rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground">
          {DIALECTS.find((d) => d.value === r.dialect)?.label ?? r.dialect}
        </span>
      ),
    },
    { key: "host", title: "主机", render: (r) => <span className="text-muted-foreground tnum">{r.host}:{r.port}</span> },
    { key: "database", title: "数据库", render: (r) => <span className="text-muted-foreground">{r.database || "—"}</span> },
    { key: "username", title: "用户名", render: (r) => <span className="text-muted-foreground">{r.username || "—"}</span> },
    {
      key: "test",
      title: "连通性",
      render: (r) =>
        testResult[r.id] === undefined ? (
          <span className="text-small text-muted-foreground">未测试</span>
        ) : testResult[r.id] ? (
          <span className="inline-flex items-center gap-1 text-small text-success">
            <CheckCircle2 className="h-3.5 w-3.5" /> 可连接
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-small text-destructive">
            <XCircle className="h-3.5 w-3.5" /> 不可达
          </span>
        ),
    },
    {
      key: "actions",
      title: "操作",
      width: "180px",
      render: (r) => (
        <div className="flex gap-1.5">
          <Button
            size="sm"
            variant="default"
            onClick={() => handleTest(r.id)}
            disabled={testing === r.id}
          >
            <Plug className="h-3.5 w-3.5" />
            {testing === r.id ? "测试中" : "测试"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => activeProject && deleteDBConnection(activeProject, r.id)}
          >
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="04 / 项目"
        title="数据库连接"
        description="管理项目的数据库连接，支持 MySQL、达梦、人大金仓、KingData"
        actions={
          <div className="flex items-center gap-2.5">
            <Select
              value={activeProject ?? ""}
              onChange={(e) => setProjectId(Number(e.target.value))}
            >
              {projects?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Button onClick={() => setOpen(true)} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建连接
            </Button>
          </div>
        }
      />

      {isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !conns || conns.length === 0 ? (
        <EmptyState
          title="还没有数据库连接"
          action={
            <Button onClick={() => setOpen(true)} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建连接
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={conns} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="新建数据库连接"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreate}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">连接名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：测试库主节点"
            />
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">数据库类型</label>
              <Select
                className="w-full"
                value={form.dialect}
                onChange={(e) => {
                  const d = DIALECTS.find((x) => x.value === e.target.value);
                  setForm({ ...form, dialect: e.target.value, port: d?.port ?? form.port });
                }}
              >
                {DIALECTS.map((d) => (
                  <option key={d.value} value={d.value}>
                    {d.label}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">端口</label>
              <Input
                type="number"
                className="w-full"
                value={form.port}
                onChange={(e) => setForm({ ...form, port: Number(e.target.value) })}
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">主机地址</label>
            <Input
              className="w-full"
              value={form.host}
              onChange={(e) => setForm({ ...form, host: e.target.value })}
              placeholder="localhost / IP"
            />
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">用户名</label>
              <Input
                className="w-full"
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
              />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">密码</label>
              <Input
                type="password"
                className="w-full"
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.target.value })}
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">数据库名</label>
            <Input
              className="w-full"
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.target.value })}
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
