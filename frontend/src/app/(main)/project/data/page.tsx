"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";
import { Plus, Trash2, Pencil } from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Select,
  Input,
  Field,
  Textarea,
  Table,
  Tabs,
  Modal,
  EmptyState,
  type Column,
} from "@/components/ui";
import {
  useProjects,
  useVariables,
  createVariable,
  updateVariable,
  deleteVariable,
  type Variable,
} from "@/lib/hooks";
import { ParamDatasetPanel } from "@/components/param-data/ParamDatasetPanel";
import { BuiltinsPanel } from "@/components/builtins/BuiltinsPanel";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

/**
 * 数据管理（§3.7）——三个页签：
 *
 * - 全局变量：单值变量，用例里以 ${名} 引用。
 * - 参数化数据：列 + 行的数据集，用例显式绑定后一行 = 一个 pytest 测试项。
 * - 内置函数：`${$uuid}` 这类动态值的速查清单（§5.32）。清单来自后端注册表，
 *   放在这一页是因为「我能写什么」的两半（变量与函数）应当在同一屏里看全。
 *
 * 历史上参数化寄生在 scope="param" 的变量里（值是一个 JSON 文本框）。那条隐式
 * 路径仍然有效（用例里出现 ${键} 即被驱动），但**不再作为新建入口**：新建变量
 * 只给「全局变量」，参数化一律去右边页签建数据集。已存在的 param 变量仍可编辑，
 * 免得老项目改不动自己的数据。
 */
export default function DataManagementPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;
  const { data: variables, isLoading } = useVariables(activeProject);

  const [tab, setTab] = useState("variables");
  const bulk = useBulkSelection<Variable>(activeProject && tab === "variables" && !isLoading ? variables ?? [] : [], `project-data:${activeProject}:${tab}`);
  const [modalOpen, setModalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [nameErr, setNameErr] = useState("");
  const [editing, setEditing] = useState<Variable | null>(null);
  const [form, setForm] = useState({
    name: "",
    value: "",
    scope: "global",
    description: "",
  });

  function openCreate() {
    setEditing(null);
    setNameErr("");
    setForm({ name: "", value: "", scope: "global", description: "" });
    setModalOpen(true);
  }

  function openEdit(v: Variable) {
    setEditing(v);
    setNameErr("");
    setForm({
      name: v.name,
      value: v.value ?? "",
      scope: v.scope,
      description: v.description ?? "",
    });
    setModalOpen(true);
  }

  async function handleSave() {
    if (!activeProject) return;
    if (!form.name.trim()) {
      setNameErr("请输入变量名");
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await updateVariable(activeProject, editing.id, {
          name: form.name,
          value: form.value,
          scope: form.scope,
          description: form.description,
        });
      } else {
        await createVariable({ project_id: activeProject, ...form });
      }
      setModalOpen(false);
      setForm({ name: "", value: "", scope: "global", description: "" });
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(id: number) {
    if (!activeProject) return;
    if (!confirm("确认删除该变量？")) return;
    await deleteVariable(activeProject, id);
  }

  const columns: Column<Variable>[] = [
    {
      key: "name",
      title: "变量名",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "scope",
      title: "类型",
      width: "120px",
      render: (r) => (
        <span
          className={
            r.scope === "param"
              ? "inline-flex rounded bg-accent/10 px-2 py-0.5 text-small font-medium text-foreground"
              : "inline-flex rounded bg-muted px-2 py-0.5 text-small font-medium text-muted-foreground"
          }
          title={
            r.scope === "param"
              ? "旧式参数化（值是 JSON 文本）。执行时仍按 ${键} 隐式驱动；新数据建议改用「参数化数据」页签"
              : undefined
          }
        >
          {r.scope === "param" ? "参数化（旧式）" : "全局变量"}
        </span>
      ),
    },
    {
      key: "value",
      title: "值",
      render: (r) => (
        <span className="font-mono text-small text-muted-foreground">
          {r.value ? (r.value.length > 60 ? r.value.slice(0, 60) + "…" : r.value) : "—"}
        </span>
      ),
    },
    { key: "description", title: "描述", render: (r) => <span className="text-muted-foreground">{r.description || "—"}</span> },
    {
      key: "actions",
      title: "操作",
      width: "100px",
      render: (r) => (
        <div className="flex items-center gap-1">
          <button
            onClick={() => openEdit(r)}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="编辑"
          >
            <Pencil className="h-4 w-4" />
          </button>
          <button
            onClick={() => handleDelete(r.id)}
            className="text-muted-foreground transition-colors hover:text-destructive"
            aria-label="删除"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  const isLegacyParam = form.scope === "param";

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / 项目"
        title="数据管理"
        description="按项目维护全局变量与参数化数据集（数据集被用例绑定后，一行数据 = 一个 pytest 测试项）"
        actions={
          tab === "variables" ? (
            <Button onClick={openCreate} disabled={!activeProject}>
              <Plus className="h-4 w-4" />
              新建变量
            </Button>
          ) : undefined
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="数据管理" />
      ) : (
      <>
      <div className="flex items-center gap-3">
        <span className="text-small text-muted-foreground">项目</span>
        <div className="w-64">
          <Select
            className="w-full"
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
      </div>

      <Card className="p-4">
        <Tabs
          tabs={[
            { key: "variables", label: "全局变量" },
            { key: "datasets", label: "参数化数据" },
            { key: "builtins", label: "内置函数" },
          ]}
          active={tab}
          onChange={setTab}
        />
        <div className="pt-5">
          {tab === "variables" && <BulkToolbar selection={bulk} actions={[{
            label: "批量删除", danger: true,
            confirm: (rows) => `确定删除所选 ${rows.length} 个变量？引用这些变量的用例可能受到影响，删除无法撤销。`,
            run: async (row) => {
              if (!activeProject) throw new Error("请先选择项目");
              await deleteVariable(activeProject, row.id);
            },
          }]} />}
          {tab === "variables" &&
            (isLoading ? (
              <div className="py-12 text-center text-small text-muted-foreground">加载中…</div>
            ) : !variables || variables.length === 0 ? (
              <EmptyState title="暂无变量，点击右上角新建全局变量" />
            ) : (
              <Table columns={columns} data={variables} selection={bulk} />
            ))}
          {tab === "datasets" && <ParamDatasetPanel projectId={activeProject} />}
          {/* 常驻的那份速查清单：变量就在同一页，参数化与内置函数同源同页（§5.32） */}
          {tab === "builtins" && <BuiltinsPanel projectId={activeProject} />}
        </div>
      </Card>
      </>
      )}

      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? "编辑变量" : "新建变量"}
        footer={
          <>
            <Button variant="ghost" onClick={() => setModalOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="变量名" required error={nameErr}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameErr}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameErr) setNameErr("");
              }}
              placeholder="如 base_token"
            />
          </Field>
          {/* 类型下拉只在编辑旧式 param 变量时出现：新建一律是全局变量，
              参数化去「参数化数据」页签建结构化数据集。 */}
          {isLegacyParam && (
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">类型</label>
              <Select
                className="w-full"
                value={form.scope}
                onChange={(e) => setForm({ ...form, scope: e.target.value })}
              >
                <option value="param">参数化数据集（旧式 JSON）</option>
                <option value="global">全局变量</option>
              </Select>
            </div>
          )}
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">值</label>
            <Textarea
              className="w-full"
              value={form.value}
              onChange={(e) => setForm({ ...form, value: e.target.value })}
              placeholder={
                isLegacyParam
                  ? '对象数组：[{"username":"a","pwd":"1"},{"username":"b","pwd":"2"}]\n标量数组：["a","b"]'
                  : "变量值"
              }
              rows={isLegacyParam ? 5 : 3}
            />
            {isLegacyParam && (
              /* 旧式参数化的执行语义（§3.7 隐式兜底）——不写在这儿用户无从得知何时会被展开 */
              <div className="mt-2 space-y-1 rounded-lg border border-border bg-muted/30 p-3 text-caption text-muted-foreground">
                <p>
                  <span className="font-medium text-foreground">对象数组</span>
                  ：每个对象是一行数据，对象的键就是变量名（一行可带多个变量）。
                </p>
                <p>
                  <span className="font-medium text-foreground">标量数组</span>
                  ：每个元素是一行，变量名取上方「变量名」。
                </p>
                <p>
                  用例里任意位置（URL / Body / Params / 断言期望值）写{" "}
                  <code className="font-mono">{"${变量名}"}</code>{" "}
                  即被该数据集驱动：执行时按数据行展开成多次执行，未引用的用例不受影响。
                </p>
                <p>单个数据集最多驱动 200 行，超出部分会在执行结果里提示并截断。</p>
                <p className="text-warning">
                  这是旧式隐式路径，仍然有效但不再新增入口。新数据请到「参数化数据」页签建数据集：
                  能勾选行、能标注不启用与预期失败，并直接落成 pytest 参数化。
                </p>
              </div>
            )}
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Input
              className="w-full"
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="可选"
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}
