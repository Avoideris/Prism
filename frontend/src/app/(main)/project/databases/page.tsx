"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";
import { Plug, Plus, Trash2, Database, CheckCircle2, XCircle, Pencil } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Field,
  Select,
  Modal,
  Table,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useProjects,
  useDBConnections,
  useDBDialects,
  createDBConnection,
  updateDBConnection,
  deleteDBConnection,
  testDBConnection,
  type DBConnection,
} from "@/lib/hooks";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

// 基线 §3.8：kingdata 系笔误，已合并到人大金仓 kingbase。
// 下拉口径以后端 GET /config/db-dialects 为准（含通用 dialect+driver:// 形态），
// 下表仅用于回填默认端口 + 表格展示回退，不再作为下拉源。
const DIALECT_PORT: Record<string, number> = {
  mysql: 3306,
  dm: 5236,
  kingbase: 54321,
  postgres: 5432,
  sqlite: 0,
  oracle: 1521,
  mssql: 1433,
  clickhouse: 8123,
};

const DIALECT_LABEL: Record<string, string> = {
  mysql: "MySQL",
  dm: "达梦 DM",
  kingbase: "人大金仓 Kingbase",
  postgres: "PostgreSQL",
  sqlite: "SQLite",
  oracle: "Oracle",
  mssql: "SQL Server",
  clickhouse: "ClickHouse",
};

function labelFor(value: string, remoteLabel?: string): string {
  return remoteLabel ?? DIALECT_LABEL[value] ?? value;
}

export default function DatabasesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: conns, isLoading } = useDBConnections(activeProject);
  const bulk = useBulkSelection<DBConnection>(activeProject && !isLoading ? conns ?? [] : [], `project-databases:${activeProject}`);
  // 下拉方言以后端为准（含通用 dialect+driver:// 形态）；
  // 后端未返回时回退本地已知枚举，保证页面始终可用。
  const { dialects } = useDBDialects();
  const dialectOptions =
    dialects.length > 0
      ? dialects.map((d) => ({ value: d.value, label: d.label ?? d.value }))
      : Object.keys(DIALECT_PORT).map((value) => ({
          value,
          label: DIALECT_LABEL[value] ?? value,
        }));
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<DBConnection | null>(null);
  const [saving, setSaving] = useState(false);
  const [errs, setErrs] = useState<{ name?: string; host?: string }>({});
  const [testing, setTesting] = useState<number | null>(null);
  const [testResult, setTestResult] = useState<
    Record<
      number,
      {
        reachable: boolean;
        message: string;
        driver?: string | null;
        stage?: string | null;
        note?: string | null;
      }
    >
  >({});
  const [form, setForm] = useState({
    name: "",
    dialect: "mysql",
    host: "localhost",
    port: 3306,
    username: "",
    password: "",
    database: "",
  });

  function openCreate() {
    setEditing(null);
    setErrs({});
    setForm({
      name: "",
      dialect: "mysql",
      host: "localhost",
      port: 3306,
      username: "",
      password: "",
      database: "",
    });
    setOpen(true);
  }

  function openEdit(c: DBConnection) {
    setEditing(c);
    setErrs({});
    setForm({
      name: c.name,
      dialect: c.dialect,
      host: c.host,
      port: c.port,
      username: c.username ?? "",
      password: "",
      database: c.database ?? "",
    });
    setOpen(true);
  }

  async function handleSave() {
    if (!activeProject) return;
    const e: { name?: string; host?: string } = {};
    if (!form.name.trim()) e.name = "请输入连接名称";
    if (!form.host.trim()) e.host = "请输入主机地址";
    setErrs(e);
    if (Object.keys(e).length) return;
    setSaving(true);
    try {
      if (editing) {
        // 编辑时密码留空表示不变
        const payload: Record<string, unknown> = {
          name: form.name,
          dialect: form.dialect,
          host: form.host,
          port: form.port,
          username: form.username,
          database: form.database,
        };
        if (form.password) payload.password = form.password;
        await updateDBConnection(activeProject, editing.id, payload as Parameters<typeof updateDBConnection>[2]);
        setOpen(false);
      } else {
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
    } finally {
      setSaving(false);
    }
  }

  async function handleTest(id: number) {
    setTesting(id);
    try {
      const res = await testDBConnection(id);
      setTestResult((prev) => ({
        ...prev,
        [id]: {
          reachable: res.data.reachable,
          message: res.message,
          driver: res.data.driver,
          stage: res.data.stage,
          note: res.data.note,
        },
      }));
    } catch (error) {
      const message =
        typeof error === "object" && error && "message" in error
          ? String((error as { message?: unknown }).message ?? "测试请求失败")
          : "测试请求失败";
      setTestResult((prev) => ({ ...prev, [id]: { reachable: false, message } }));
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
          {labelFor(r.dialect)}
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
        ) : testResult[r.id].reachable ? (
          <div className="max-w-md text-small text-success" title={testResult[r.id].message}>
            <span className="inline-flex items-center gap-1 font-medium">
              <CheckCircle2 className="h-3.5 w-3.5" /> 可连接
            </span>
            {/* 与失败分支同为 3 行。量过：库名留空那条结论（末尾是「请填写实际库名后再测一次」）
                在实测 316px 列宽下正好占 2 行，clamp-2 也剪不到它——这一行是余量，不是修 Bug。
                留余量的理由是**被剪掉的恰好是末尾那句祈使句**：列再窄一点、文案再长半句就没了。
                （clamp 在这页是真会裁的：同款 clamp-2 把下面那条 note 从 108px 裁到 36px。） */}
            <p className="mt-0.5 line-clamp-3 text-caption text-muted-foreground">
              {testResult[r.id].message}
            </p>
            {/* note 讲的是验证范围或本机环境，不是结论本身，弱化一档展示 */}
            {testResult[r.id].note ? (
              <p className="mt-0.5 line-clamp-2 text-caption text-muted-foreground/70">
                {testResult[r.id].note}
              </p>
            ) : null}
          </div>
        ) : (
          <div className="max-w-md text-small text-destructive" title={testResult[r.id].message}>
            <span className="inline-flex items-center gap-1 font-medium">
              <XCircle className="h-3.5 w-3.5" /> 连接失败
            </span>
            <p className="mt-0.5 line-clamp-3 text-caption text-destructive/90">
              {testResult[r.id].message}
            </p>
            {/* 环境提示不能和失败原因同权并列，否则会把排查引向驱动 */}
            {testResult[r.id].note ? (
              <p className="mt-0.5 line-clamp-2 text-caption text-muted-foreground/70">
                {testResult[r.id].note}
              </p>
            ) : null}
          </div>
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
          <Button size="sm" variant="ghost" onClick={() => openEdit(r)}>
            <Pencil className="h-3.5 w-3.5" />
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
        description="管理项目的数据库连接，支持 MySQL、达梦、人大金仓 Kingbase 及其它主流数据库"
        actions={
          <div className="flex items-center gap-2.5">
            <Select
              aria-label="选择项目"
              value={activeProject ?? ""}
              onChange={(e) => setProjectId(Number(e.target.value))}
            >
              {projects?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Button onClick={openCreate} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建连接
            </Button>
          </div>
        }
      />

      <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        confirm: (rows) => `确定删除所选 ${rows.length} 个数据库连接配置？仅删除连接配置，不会删除远程数据库；此操作无法撤销。`,
        run: async (row) => {
          if (!activeProject) throw new Error("请先选择项目");
          await deleteDBConnection(activeProject, row.id);
        },
      }]} />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="数据库连接" />
      ) : isLoading ? (
        <Card className="p-10 text-center text-small text-muted-foreground">加载中…</Card>
      ) : !conns || conns.length === 0 ? (
        <EmptyState
          title="还没有数据库连接"
          action={
            <Button onClick={openCreate} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建连接
            </Button>
          }
        />
      ) : (
        <Table columns={columns} data={conns} selection={bulk} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑数据库连接" : "新建数据库连接"}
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
          <Field label="连接名称" required error={errs.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!errs.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (errs.name) setErrs((p) => ({ ...p, name: undefined }));
              }}
              placeholder="如：测试库主节点"
            />
          </Field>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">数据库类型</label>
              <Select
                className="w-full"
                value={form.dialect}
                onChange={(e) => {
                  const p = DIALECT_PORT[e.target.value];
                  setForm({ ...form, dialect: e.target.value, port: p ?? form.port });
                }}
              >
                {dialectOptions.map((d) => (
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
          <Field label="主机地址" required error={errs.host}>
            <Input
              className="w-full"
              value={form.host}
              error={!!errs.host}
              onChange={(e) => {
                setForm({ ...form, host: e.target.value });
                if (errs.host) setErrs((p) => ({ ...p, host: undefined }));
              }}
              placeholder="localhost / IP"
            />
          </Field>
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
                placeholder={editing ? "留空则不修改" : ""}
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              数据库名 <span className="text-muted-foreground/60">（选填）</span>
            </label>
            <Input
              className="w-full"
              value={form.database}
              onChange={(e) => setForm({ ...form, database: e.target.value })}
              placeholder="留空则测连默认库，仅验证主机/端口/账号"
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
