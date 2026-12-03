"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useState, useEffect } from "react";
import {
  Plus,
  Trash2,
  Play,
  Layers,
  Loader2,
  ChevronUp,
  ChevronDown,
  Power,
  Pencil,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Input,
  Field,
  Textarea,
  Select,
  Modal,
  EmptyState,
  StatusBadge,
  MethodBadge,
  Segmented,
} from "@/components/ui";
import {
  useProjects,
  useSuites,
  useSuiteCases,
  useCases,
  useEnvironments,
  useDefaultEnv,
  createSuite,
  updateSuite,
  deleteSuite,
  setSuiteCases,
  runTests,
  type SuiteItem,
} from "@/lib/hooks";
import { error as toastError } from "@/lib/toast";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

export default function SuitesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: suites, isLoading } = useSuites(activeProject);
  // 以 id 持有选中态，详情始终读列表最新数据（编辑后无需手动同步副本）
  const [activeSuiteId, setActiveSuiteId] = useState<number | null>(null);
  const activeSuite: SuiteItem | null = suites?.find((s) => s.id === activeSuiteId) ?? null;
  const { data: suiteCases } = useSuiteCases(activeSuite?.id ?? null);
  const { data: allCases } = useCases(activeProject);
  const { data: envs } = useEnvironments(activeProject);

  const [formOpen, setFormOpen] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [pickOpen, setPickOpen] = useState(false);
  const [picked, setPicked] = useState<{ case_id: number; enabled: number }[]>([]);
  const [caseFilter, setCaseFilter] = useState<"api" | "ui">("api");
  const [form, setForm] = useState({ name: "", description: "", on_failure: "continue" });
  const [saving, setSaving] = useState(false);
  const [nameErr, setNameErr] = useState("");

  const [running, setRunning] = useState(false);
  // 默认选第一个环境：默认「不指定环境」时没有 base_url，接口的相对路径拼不出完整地址。
  const [envId, setEnvId] = useDefaultEnv(activeProject, envs);
  const [result, setResult] = useState<{
    status: string;
    total: number;
    passed: number;
    failed: number;
  } | null>(null);

  const bulk = useBulkSelection(suites ?? [], JSON.stringify([activeProject]));
  const memberBulk = useBulkSelection(pickOpen ? picked.flatMap((p) => {
    const c = allCases?.find((c) => c.id === p.case_id);
    return c ? [{ ...p, id: p.case_id, name: c.name }] : [];
  }) : [], JSON.stringify([activeProject, activeSuiteId, pickOpen]));

  // 默认选中首个套件；选中项被删除时回落到首个
  useEffect(() => {
    if (!suites) return;
    if (!suites.find((s) => s.id === activeSuiteId)) {
      setActiveSuiteId(suites[0]?.id ?? null);
    }
  }, [suites, activeSuiteId]);

  // 打开选择器时预填当前套件用例（保留顺序 + 启停状态）
  useEffect(() => {
    if (pickOpen && suiteCases) {
      setPicked(
        [...suiteCases]
          .sort((a, b) => a.order_no - b.order_no)
          .map((c) => ({ case_id: c.case_id, enabled: c.enabled })),
      );
    }
  }, [pickOpen, suiteCases]);

  function openCreate() {
    setEditingId(null);
    setNameErr("");
    setForm({ name: "", description: "", on_failure: "continue" });
    setFormOpen(true);
  }

  function openEdit(s: SuiteItem) {
    setEditingId(s.id);
    setNameErr("");
    setForm({
      name: s.name,
      description: s.description ?? "",
      on_failure: s.on_failure || "continue",
    });
    setFormOpen(true);
  }

  async function handleSubmit() {
    if (saving) return;
    if (!form.name.trim()) {
      setNameErr("请输入套件名称");
      return;
    }
    setSaving(true);
    try {
      if (editingId) {
        await updateSuite(editingId, form);
      } else {
        if (!activeProject) return;
        await createSuite({ project_id: activeProject, ...form });
      }
      setFormOpen(false);
      setEditingId(null);
      setForm({ name: "", description: "", on_failure: "continue" });
    } catch (e) {
      toastError("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleSaveCases() {
    if (!activeSuite) return;
    await setSuiteCases(
      activeSuite.id,
      picked.map((p) => ({ case_id: p.case_id, enabled: p.enabled })),
    );
    setPickOpen(false);
  }

  async function handleRunSuite() {
    if (!activeSuite || running || bulk.busy || memberBulk.busy) return;
    setRunning(true);
    try {
      const res = await runTests({
        name: `套件执行：${activeSuite.name}`,
        suite_id: activeSuite.id,
        env_id: envId ?? undefined,
      });
      setResult(res);
    } catch (e) {
      toastError("执行失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="04 / 设计"
        title="用例套件"
        description="将多个用例组装成套件,一键批量执行"
        actions={
          <div className="flex items-center gap-2">
            <Select
              aria-label="选择项目"
              value={activeProject ?? ""}
              onChange={(e) => {
                setProjectId(Number(e.target.value));
                setActiveSuiteId(null);
                setEnvId(null);
              }}
            >
              {projects?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Button onClick={openCreate} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建套件
            </Button>
          </div>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="用例套件" />
      ) : isLoading ? (
        <Card className="p-8 text-center text-body text-muted-foreground">加载中…</Card>
      ) : !suites || suites.length === 0 ? (
        <EmptyState
          title="还没有用例套件"
          action={
            <Button onClick={openCreate} disabled={!activeProject}>
              <Plus className="h-4 w-4" /> 新建套件
            </Button>
          }
        />
      ) : (
        /* 套件列表 <lg Select; lg+ 双栏 */
        <div className="flex flex-col gap-4 lg:grid lg:grid-cols-[280px_1fr] lg:gap-6">
          {/* 套件列表 */}
          <div>
            <BulkToolbar selection={bulk} actions={[{ label: "批量删除", danger: true, confirm: "删除所选套件？仅删除套件及成员关联，不删除正式用例。", eligible: () => !running, run: (s) => deleteSuite(s.id) }]} />
            <Select
              className="w-full lg:hidden"
              value={String(activeSuite?.id ?? "")}
              onChange={(e) => setActiveSuiteId(e.target.value ? Number(e.target.value) : null)}
            >
              <option value="" disabled>选择套件…</option>
              {suites.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} · {s.case_count}
                </option>
              ))}
            </Select>

            <Card className="p-2">
              {suites.map((s) => (
                <div
                  key={s.id}
                  onClick={() => setActiveSuiteId(s.id)}
                  className={
                    "group flex cursor-pointer items-center gap-2 rounded-md px-3 py-2.5 text-body transition-colors " +
                    (activeSuite?.id === s.id
                      ? "bg-muted font-medium text-foreground"
                      : "text-muted-foreground hover:bg-muted/60")
                  }
                >
                  <span onClick={(e) => e.stopPropagation()}><BulkCheckbox checked={bulk.selected.has(s.id)} onChange={() => bulk.toggle(s.id)} label={"选择" + s.name} disabled={bulk.busy} /></span>
                  <Layers className="h-4 w-4 shrink-0 text-faint-foreground" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate">{s.name}</div>
                    <div className="tnum text-caption text-faint-foreground">{s.case_count} 个用例</div>
                  </div>
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      openEdit(s);
                    }}
                    className="text-faint-foreground opacity-0 transition-opacity hover:text-foreground group-hover:opacity-100"
                    aria-label="编辑套件"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      if (confirm(`删除套件「${s.name}」?`)) deleteSuite(s.id);
                    }}
                    className="text-faint-foreground opacity-0 transition-opacity hover:text-destructive group-hover:opacity-100"
                    aria-label="删除套件"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </Card>
          </div>

          {/* 套件详情 */}
          <Card className="p-5">
            {!activeSuite ? (
              <div className="py-12 text-center text-body text-muted-foreground">请选择套件</div>
            ) : (
              <>
                <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                  <div>
                    <h3 className="text-h3 text-foreground">{activeSuite.name}</h3>
                    <p className="mt-0.5 text-small text-muted-foreground">
                      {activeSuite.description || "暂无描述"}
                    </p>
                    <span className="mt-1.5 inline-flex rounded bg-muted px-2 py-0.5 text-caption text-muted-foreground">
                      失败策略:{activeSuite.on_failure === "stop" ? "中止执行" : "继续执行"}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Select
                      value={envId ?? ""}
                      onChange={(e) => setEnvId(e.target.value ? Number(e.target.value) : null)}
                    >
                      <option value="">不指定环境</option>
                      {envs?.map((en) => (
                        <option key={en.id} value={en.id}>
                          {en.name}
                        </option>
                      ))}
                    </Select>
                    <Button variant="default" onClick={() => openEdit(activeSuite)}>
                      <Pencil className="h-4 w-4" /> 编辑套件
                    </Button>
                    <Button variant="default" onClick={() => setPickOpen(true)}>
                      <Plus className="h-4 w-4" /> 管理用例
                    </Button>
                    <Button
                      onClick={handleRunSuite}
                      disabled={running || bulk.busy || memberBulk.busy || !suiteCases || suiteCases.length === 0}
                    >
                      {running ? (
                        <>
                          <Loader2 className="h-4 w-4 animate-spin" /> 执行中
                        </>
                      ) : (
                        <>
                          <Play className="h-4 w-4" /> 执行套件
                        </>
                      )}
                    </Button>
                  </div>
                </div>

                {/* 结果横幅 —— hairline vital-sign:失败=朱砂、通过=墨、共=muted */}
                {result && (
                  <div className="mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 border-y border-border py-3 text-small">
                    <StatusBadge status={result.status} />
                    <span className="tnum text-foreground">
                      <span className="text-destructive">{result.failed}</span> 失败
                    </span>
                    <span className="tnum text-foreground">{result.passed} 通过</span>
                    <span className="tnum text-muted-foreground">共 {result.total}</span>
                  </div>
                )}

                {!suiteCases || suiteCases.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-border/70 py-10 text-center text-small text-muted-foreground">
                    套件内暂无用例,点击「管理用例」添加
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {suiteCases.map((c, idx) => (
                      <div
                        key={c.item_id}
                        className={`flex items-center gap-3 rounded-md border border-border px-3 py-2 ${
                          c.enabled === 1 ? "" : "opacity-50"
                        }`}
                      >
                        <span className="tnum w-6 text-caption text-faint-foreground">{idx + 1}</span>
                        {c.method && <MethodBadge method={c.method} />}
                        <span className="flex-1 truncate text-body text-foreground">{c.name}</span>
                        <span className="truncate text-caption text-muted-foreground">{c.url}</span>
                        {c.enabled === 0 && (
                          <span className="shrink-0 text-caption text-muted-foreground">
                            已禁用
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </Card>
        </div>
      )}

      {/* 新建 / 编辑套件 */}
      <Modal
        open={formOpen}
        onClose={() => setFormOpen(false)}
        title={editingId ? "编辑用例套件" : "新建用例套件"}
        footer={
          <>
            <Button variant="default" onClick={() => setFormOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmit} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="套件名称" required error={nameErr}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameErr}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameErr) setNameErr("");
              }}
              placeholder="如:登录冒烟套件"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Textarea
              className="w-full"
              rows={2}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">失败策略</label>
            <Select
              className="w-full"
              value={form.on_failure}
              onChange={(e) => setForm({ ...form, on_failure: e.target.value })}
            >
              <option value="continue">继续执行后续用例</option>
              <option value="stop">中止执行</option>
            </Select>
          </div>
        </div>
      </Modal>

      {/* 管理用例 */}
      <Modal
        open={pickOpen}
        onClose={() => setPickOpen(false)}
        title="管理套件用例"
        width="max-w-3xl"
        footer={
          <>
            <Button variant="default" onClick={() => setPickOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSaveCases}>保存(已选 {picked.length})</Button>
          </>
        }
      >
        {!allCases || allCases.length === 0 ? (
          <div className="py-8 text-center text-body text-muted-foreground">该项目暂无用例</div>
        ) : (
          <div className="space-y-5">
            {/* 已选：按执行顺序，可上下移动、启停、移除 */}
            <div>
              <div className="mb-2 text-caption uppercase tracking-wide text-muted-foreground">
                执行顺序（拖动顺序即执行顺序，可禁用单条）
              </div>
              <BulkToolbar selection={memberBulk} actions={[
                { label: "批量启用", run: async (row) => { setPicked((prev) => prev.map((p) => p.case_id === row.id ? { ...p, enabled: 1 } : p)); } },
                { label: "批量禁用", run: async (row) => { setPicked((prev) => prev.map((p) => p.case_id === row.id ? { ...p, enabled: 0 } : p)); } },
                { label: "移出套件", danger: true, confirm: "从当前编辑草稿移出所选成员？不会删除正式用例，点击保存后生效。", run: async (row) => { setPicked((prev) => prev.filter((p) => p.case_id !== row.id)); } },
              ]} />
              <p className="text-caption text-muted-foreground">批量成员变更点击保存后生效，取消将放弃。</p>
              {picked.length === 0 ? (
                <div className="rounded-md border border-border px-3 py-6 text-center text-small text-muted-foreground">
                  尚未选入用例，从下方添加
                </div>
              ) : (
                <div className="max-h-56 space-y-px overflow-y-auto">
                  {picked.map((p, idx) => {
                    const c = allCases.find((x) => x.id === p.case_id);
                    if (!c) return null;
                    const on = p.enabled === 1;
                    return (
                      <div
                        key={p.case_id}
                        className={`flex items-center gap-2 rounded px-2 py-2 transition-colors hover:bg-muted/60 ${
                          on ? "" : "opacity-50"
                        }`}
                      >
                        <BulkCheckbox checked={memberBulk.selected.has(c.id)} onChange={() => memberBulk.toggle(c.id)} label={"选择" + c.name} disabled={memberBulk.busy} />
                        <span className="w-5 shrink-0 text-center text-caption tnum text-faint-foreground">
                          {idx + 1}
                        </span>
                        <div className="flex shrink-0 flex-col">
                          <button
                            type="button"
                            disabled={idx === 0}
                            onClick={() =>
                              setPicked((prev) => {
                                const next = [...prev];
                                [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
                                return next;
                              })
                            }
                            className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-30"
                            title="上移"
                          >
                            <ChevronUp className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            disabled={idx === picked.length - 1}
                            onClick={() =>
                              setPicked((prev) => {
                                const next = [...prev];
                                [next[idx + 1], next[idx]] = [next[idx], next[idx + 1]];
                                return next;
                              })
                            }
                            className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-30"
                            title="下移"
                          >
                            <ChevronDown className="h-3.5 w-3.5" />
                          </button>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setPicked((prev) =>
                              prev.map((it) =>
                                it.case_id === p.case_id
                                  ? { ...it, enabled: it.enabled === 1 ? 0 : 1 }
                                  : it,
                              ),
                            )
                          }
                          className={`shrink-0 rounded p-1 transition-colors ${
                            on
                              ? "text-success hover:bg-success/10"
                              : "text-faint-foreground hover:bg-muted"
                          }`}
                          title={on ? "启用中，点击禁用" : "已禁用，点击启用"}
                        >
                          <Power className="h-3.5 w-3.5" />
                        </button>
                        {c.method && <MethodBadge method={c.method} />}
                        <span className="flex-1 truncate text-body text-foreground">{c.name}</span>
                        <span className="hidden truncate text-caption text-muted-foreground sm:block sm:max-w-[40%]">
                          {c.url}
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            setPicked((prev) => prev.filter((x) => x.case_id !== p.case_id))
                          }
                          className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
                          title="移出套件"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* 未选：按用例类型分桶切换（接口用例 / UI 用例）勾选添加到末尾 */}
            <div>
              <div className="mb-2 text-caption uppercase tracking-wide text-muted-foreground">
                添加用例
              </div>
              <div className="mb-2">
                <Segmented
                  className="w-full"
                  options={[
                    { value: "api", label: "接口用例" },
                    { value: "ui", label: "UI 用例" },
                  ]}
                  value={caseFilter}
                  onChange={(v) => setCaseFilter(v as "api" | "ui")}
                />
              </div>
              <div className="max-h-56 space-y-px overflow-y-auto">
                {(() => {
                  const picks = allCases
                    .filter((c) => !picked.some((p) => p.case_id === c.id))
                    .filter((c) =>
                      caseFilter === "ui" ? c.case_type === "ui" : c.case_type !== "ui",
                    );
                  if (picks.length === 0) {
                    return (
                      <div className="px-2 py-3 text-small text-faint-foreground">
                        无可用{caseFilter === "ui" ? "UI" : "接口"}用例
                      </div>
                    );
                  }
                  return picks.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => setPicked((prev) => [...prev, { case_id: c.id, enabled: 1 }])}
                      className="flex w-full cursor-pointer items-center gap-2 rounded px-2 py-2 text-left transition-colors hover:bg-muted/60"
                    >
                      <Plus className="h-3.5 w-3.5 shrink-0 text-faint-foreground" />
                      {c.method && <MethodBadge method={c.method} />}
                      <span className="flex-1 truncate text-body text-foreground">{c.name}</span>
                      <span className="hidden truncate text-caption text-muted-foreground sm:block sm:max-w-[40%]">
                        {c.url}
                      </span>
                    </button>
                  ));
                })()}
              </div>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
