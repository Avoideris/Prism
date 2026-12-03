"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useMemo, useState } from "react";
import { Plus, Trash2, FileCode, Loader2, Pencil } from "lucide-react";
import { Button, Input, Modal, Select, Switch, Textarea } from "@/components/ui";
import { CodeEditor } from "@/components/case-editor/CodeEditor";
import { apiErrorMessage } from "@/lib/api";
import {
  useApiFixtures,
  useApis,
  useDBConnections,
  useSuites,
  useTestScripts,
  createApiFixture,
  updateApiFixture,
  deleteApiFixture,
  type ApiFixtureItem,
} from "@/lib/hooks";

/** 编辑态：与后端字段同名，省掉一层映射（漂移最常见的落点就是那层映射）。 */
type Draft = {
  name: string;
  description: string;
  scope: "session" | "case";
  setup_kind: "api" | "script";
  setup_api_id: number | null;
  setup_language: string;
  setup_script: string;
  teardown_kind: "none" | "api" | "script" | "sql";
  teardown_api_id: number | null;
  teardown_language: string;
  teardown_script: string;
  teardown_db_conn_id: number | null;
  apply_to: "project" | "suite";
  suite_ids: number[];
  order_no: number;
  enabled: boolean;
};

const EMPTY: Draft = {
  name: "",
  description: "",
  scope: "session",
  setup_kind: "api",
  setup_api_id: null,
  setup_language: "python",
  setup_script: "",
  teardown_kind: "none",
  teardown_api_id: null,
  teardown_language: "python",
  teardown_script: "",
  teardown_db_conn_id: null,
  apply_to: "project",
  suite_ids: [],
  order_no: 0,
  enabled: true,
};

function toDraft(f: ApiFixtureItem): Draft {
  return {
    name: f.name,
    description: f.description ?? "",
    scope: f.scope,
    setup_kind: f.setup_kind,
    setup_api_id: f.setup_api_id,
    setup_language: f.setup_language || "python",
    setup_script: f.setup_script ?? "",
    teardown_kind: f.teardown_kind,
    teardown_api_id: f.teardown_api_id,
    teardown_language: f.teardown_language || "python",
    teardown_script: f.teardown_script ?? "",
    teardown_db_conn_id: f.teardown_db_conn_id,
    apply_to: f.apply_to,
    suite_ids: f.suite_ids ?? [],
    order_no: f.order_no,
    enabled: f.enabled !== 0,
  };
}

const SCOPE_HINT: Record<Draft["scope"], string> = {
  session: "整次执行只跑一次 setup，全部用例跑完后倒序收尾。登录取 token、建基础数据用这档。",
  case: "每条用例（参数化后是每一行）各跑一次 setup 与收尾。要求用例之间数据互不残留时用这档。",
};

/** 接口夹具管理弹窗 —— 左列表 + 右编辑，conftest 式共享前后置（§5.39）。
 *
 *  管理入口挂在接口管理页而不是新开一级菜单：夹具体只能是接口 / 脚本 / 清理 SQL，
 *  选接口时就在同一个页面里，不用来回切菜单找 id。 */
export function ApiFixtureModal({
  open,
  onClose,
  projectId,
}: {
  open: boolean;
  onClose: () => void;
  projectId: number | null;
}) {
  const { data: fixtures, isLoading } = useApiFixtures(projectId);
  const { data: apis } = useApis(projectId);
  const { data: conns } = useDBConnections(projectId);
  const { data: suites } = useSuites(projectId);
  const { data: scripts } = useTestScripts(projectId);

  /** null=没在编辑，0=新建，正数=改这条 */
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [nameErr, setNameErr] = useState("");

  const list = useMemo(() => fixtures ?? [], [fixtures]);
  const bulk = useBulkSelection(open ? list : [], JSON.stringify([projectId, open]));
  const apiName = (id: number | null) =>
    (apis ?? []).find((a) => a.id === id)?.name ?? (id ? `接口 #${id}` : "未选择");

  function patch(p: Partial<Draft>) {
    setDraft((d) => ({ ...d, ...p }));
  }

  function startNew() {
    setError("");
    setDraft({ ...EMPTY, order_no: list.length });
    setEditing(0);
  }

  function startEdit(f: ApiFixtureItem) {
    setError("");
    setDraft(toDraft(f));
    setEditing(f.id);
  }

  /** 引入脚本模板：复制内容，从此与模板脱钩（与接口前置同口径）。 */
  function importScript(target: "setup" | "teardown", content: string, name: string) {
    const current = target === "setup" ? draft.setup_script : draft.teardown_script;
    if (current.trim() && !confirm(`将覆盖当前${target === "setup" ? "前置" : "收尾"}代码，确认引入「${name}」？`)) {
      return;
    }
    patch(target === "setup" ? { setup_script: content } : { teardown_script: content });
  }

  async function save() {
    if (saving || bulk.busy) return;
    if (!projectId) return;
    if (!draft.name.trim()) {
      setNameErr("请输入夹具名称");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const body = {
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        scope: draft.scope,
        setup_kind: draft.setup_kind,
        setup_api_id: draft.setup_kind === "api" ? draft.setup_api_id : null,
        setup_language: draft.setup_language,
        setup_script: draft.setup_kind === "script" ? draft.setup_script : null,
        teardown_kind: draft.teardown_kind,
        teardown_api_id: draft.teardown_kind === "api" ? draft.teardown_api_id : null,
        teardown_language: draft.teardown_language,
        teardown_script:
          draft.teardown_kind === "script" || draft.teardown_kind === "sql"
            ? draft.teardown_script
            : null,
        teardown_db_conn_id: draft.teardown_kind === "sql" ? draft.teardown_db_conn_id : null,
        apply_to: draft.apply_to,
        suite_ids: draft.apply_to === "suite" ? draft.suite_ids : null,
        order_no: draft.order_no,
        enabled: draft.enabled ? 1 : 0,
      };
      if (editing) {
        await updateApiFixture(editing, body);
      } else {
        await createApiFixture({ project_id: projectId, ...body });
      }
      setEditing(null);
    } catch (e) {
      // 走 apiErrorMessage：拦截器 reject 的是响应体而非 Error，
      // 用 `e instanceof Error` 会把后端写好的校验原因整条丢掉（隐式生效的东西配错了不会自己现形）
      setError(apiErrorMessage(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  }

  async function remove(f: ApiFixtureItem) {
    if (!confirm(`删除夹具「${f.name}」？范围内的用例将不再自动执行它的前后置。`)) return;
    await deleteApiFixture(f.id);
    if (editing === f.id) setEditing(null);
  }

  const scriptPicker = (target: "setup" | "teardown") =>
    !scripts || scripts.length === 0 ? null : (
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="inline-flex items-center gap-1 text-small text-faint-foreground">
          <FileCode className="h-3.5 w-3.5" /> 引入模板
        </span>
        {scripts.map((s) => (
          <Button
            key={s.id}
            variant="default"
            size="sm"
            onClick={() => importScript(target, s.content, s.name)}
          >
            {s.name}
          </Button>
        ))}
      </div>
    );

  return (
    <Modal open={open} onClose={onClose} title="接口夹具（conftest 式共享前后置）" width="max-w-5xl">
      <fieldset disabled={bulk.busy} className="flex min-w-0 flex-col gap-5 lg:flex-row">
        {/* 左：夹具列表 */}
        <div className="w-full shrink-0 space-y-2 lg:w-64">
          <div className="flex items-center justify-between">
            <span className="text-small font-medium text-foreground">
              已装载 {list.filter((f) => f.enabled !== 0).length} / {list.length} 个
            </span>
            <Button size="sm" onClick={startNew} disabled={!projectId}>
              <Plus className="h-3.5 w-3.5" />
              新建
            </Button>
          </div>

          {editing !== null && <p className="text-caption text-muted-foreground">请先保存或取消编辑，再执行批量操作。</p>}
          <BulkToolbar selection={bulk} actions={[
            { label: "批量启用", eligible: () => !saving && editing === null, confirm: "启用所选夹具？它们将在范围内自动执行前后置。", run: (f) => updateApiFixture(f.id, { enabled: 1 }) },
            { label: "批量禁用", eligible: () => !saving && editing === null, confirm: "禁用所选夹具？范围内用例将不再自动执行它们。", run: (f) => updateApiFixture(f.id, { enabled: 0 }) },
            { label: "批量删除", eligible: () => !saving && editing === null, danger: true, confirm: "删除所选夹具？范围内用例将不再自动执行这些前后置。", run: async (f) => { await deleteApiFixture(f.id); if (editing === f.id) setEditing(null); } },
          ]} />
          {isLoading ? (
            <div className="flex items-center gap-2 py-6 text-small text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              加载中…
            </div>
          ) : list.length === 0 ? (
            <p className="rounded-md border border-dashed border-border px-3 py-6 text-center text-small text-faint-foreground">
              还没有夹具
            </p>
          ) : (
            <div className="space-y-1.5">
              {list.map((f) => (
                <div
                  key={f.id}
                  className={
                    "rounded-md border px-2.5 py-2 transition-colors " +
                    (editing === f.id
                      ? "border-primary/50 bg-primary/5"
                      : "border-border hover:bg-muted/40")
                  }
                >
                  <div className="flex items-center gap-1.5">
                    <BulkCheckbox checked={bulk.selected.has(f.id)} onChange={() => bulk.toggle(f.id)} label={"选择" + f.name} disabled={bulk.busy} />
                    <button
                      onClick={() => startEdit(f)}
                      className="min-w-0 flex-1 truncate text-left text-small font-medium text-foreground"
                      title={f.name}
                    >
                      {f.name}
                    </button>
                    <button
                      onClick={() => startEdit(f)}
                      className="shrink-0 text-faint-foreground transition-colors hover:text-foreground"
                      aria-label="编辑"
                    >
                      <Pencil className="h-3.5 w-3.5" />
                    </button>
                    <button
                      onClick={() => remove(f)}
                      className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
                      aria-label="删除"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1 text-caption text-muted-foreground">
                    <span className="rounded bg-muted px-1.5 py-0.5">
                      {f.scope === "session" ? "会话级" : "用例级"}
                    </span>
                    {f.apply_to === "suite" && (
                      <span className="rounded bg-muted px-1.5 py-0.5">
                        限 {f.suite_ids?.length ?? 0} 个套件
                      </span>
                    )}
                    {f.enabled === 0 && (
                      <span className="rounded bg-muted px-1.5 py-0.5 text-faint-foreground">
                        已停用
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          <p className="text-small text-faint-foreground">
            夹具对范围内<span className="text-foreground">所有</span>用例隐式生效，用例里不用引用。
            setup 按顺序号正序、收尾倒序。
          </p>
        </div>

        {/* 右：编辑区 */}
        <div className="min-w-0 flex-1">
          {editing === null ? (
            <div className="flex h-full min-h-[280px] items-center justify-center rounded-md border border-dashed border-border px-6 text-center text-small text-faint-foreground">
              左侧选一个夹具编辑，或新建一个。
            </div>
          ) : (
            <div className="space-y-4">
              {error && (
                <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
                  {error}
                </p>
              )}

              <div className="grid gap-3 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 flex items-center gap-1 text-small text-muted-foreground">
                    夹具名称<span className="text-destructive">*</span>
                  </label>
                  <Input
                    className="w-full"
                    value={draft.name}
                    error={!!nameErr}
                    onChange={(e) => {
                      patch({ name: e.target.value });
                      if (nameErr) setNameErr("");
                    }}
                    placeholder="如：登录取 token"
                  />
                  {nameErr && (
                    <p role="alert" className="mt-1 text-caption text-destructive">
                      {nameErr}
                    </p>
                  )}
                </div>
                <div>
                  <label className="mb-1.5 block text-small text-muted-foreground">作用域</label>
                  <Select
                    className="w-full"
                    aria-label="夹具作用域"
                    value={draft.scope}
                    onChange={(e) => patch({ scope: e.target.value as Draft["scope"] })}
                  >
                    <option value="session">会话级 —— 整次执行一次</option>
                    <option value="case">用例级 —— 每条用例一次</option>
                  </Select>
                </div>
              </div>
              <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-small text-muted-foreground">
                {SCOPE_HINT[draft.scope]}
              </p>

              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">说明（选填）</label>
                <Textarea
                  className="w-full"
                  rows={2}
                  value={draft.description}
                  onChange={(e) => patch({ description: e.target.value })}
                  placeholder="这个夹具准备了什么、给谁用"
                />
              </div>

              {/* ---- setup ---- */}
              <div className="space-y-2 rounded-md border border-border p-3">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="text-small font-medium text-foreground">前置 setup</span>
                  <Select
                    className="w-32"
                    aria-label="前置类型"
                    value={draft.setup_kind}
                    onChange={(e) => patch({ setup_kind: e.target.value as Draft["setup_kind"] })}
                  >
                    <option value="api">调接口</option>
                    <option value="script">跑脚本</option>
                  </Select>
                  {draft.setup_kind === "script" && (
                    <Select
                      className="w-32"
                      aria-label="前置脚本语言"
                      value={draft.setup_language}
                      onChange={(e) => patch({ setup_language: e.target.value })}
                    >
                      <option value="python">Python</option>
                      <option value="javascript">JavaScript</option>
                    </Select>
                  )}
                </div>

                {draft.setup_kind === "api" ? (
                  <>
                    <Select
                      className="w-full"
                      aria-label="前置接口"
                      value={draft.setup_api_id ?? ""}
                      onChange={(e) =>
                        patch({ setup_api_id: e.target.value ? Number(e.target.value) : null })
                      }
                    >
                      <option value="">选择接口…</option>
                      {(apis ?? []).map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.method} {a.path} —— {a.name}
                        </option>
                      ))}
                    </Select>
                    <p className="text-small text-faint-foreground">
                      该接口自身的断言与
                      <span className="text-foreground">响应提取器</span>照常生效，提取出来的变量后续用例可直接用{" "}
                      <code className="font-mono">{"${var}"}</code> 引用。
                    </p>
                  </>
                ) : (
                  <>
                    {scriptPicker("setup")}
                    <CodeEditor
                      value={draft.setup_script}
                      onChange={(setup_script) => patch({ setup_script })}
                      language={draft.setup_language === "python" ? "python" : "javascript"}
                      height="180px"
                    />
                    <p className="text-small text-faint-foreground">
                      用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code> 写入变量；
                      <code className="font-mono">print</code> 的内容会记进执行明细。
                    </p>
                  </>
                )}
              </div>

              {/* ---- teardown ---- */}
              <div className="space-y-2 rounded-md border border-border p-3">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="text-small font-medium text-foreground">收尾 teardown</span>
                  <Select
                    className="w-36"
                    aria-label="收尾类型"
                    value={draft.teardown_kind}
                    onChange={(e) =>
                      patch({ teardown_kind: e.target.value as Draft["teardown_kind"] })
                    }
                  >
                    <option value="none">不收尾</option>
                    <option value="api">调接口</option>
                    <option value="script">跑脚本</option>
                    <option value="sql">清理 SQL</option>
                  </Select>
                  {draft.teardown_kind === "script" && (
                    <Select
                      className="w-32"
                      aria-label="收尾脚本语言"
                      value={draft.teardown_language}
                      onChange={(e) => patch({ teardown_language: e.target.value })}
                    >
                      <option value="python">Python</option>
                      <option value="javascript">JavaScript</option>
                    </Select>
                  )}
                </div>

                {draft.teardown_kind === "api" && (
                  <Select
                    className="w-full"
                    aria-label="收尾接口"
                    value={draft.teardown_api_id ?? ""}
                    onChange={(e) =>
                      patch({ teardown_api_id: e.target.value ? Number(e.target.value) : null })
                    }
                  >
                    <option value="">选择接口…</option>
                    {(apis ?? []).map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.method} {a.path} —— {a.name}
                      </option>
                    ))}
                  </Select>
                )}

                {draft.teardown_kind === "script" && (
                  <>
                    {scriptPicker("teardown")}
                    <CodeEditor
                      value={draft.teardown_script}
                      onChange={(teardown_script) => patch({ teardown_script })}
                      language={draft.teardown_language === "python" ? "python" : "javascript"}
                      height="160px"
                    />
                  </>
                )}

                {draft.teardown_kind === "sql" && (
                  <>
                    <Select
                      className="w-full"
                      aria-label="清理目标库连接"
                      value={draft.teardown_db_conn_id ?? ""}
                      onChange={(e) =>
                        patch({
                          teardown_db_conn_id: e.target.value ? Number(e.target.value) : null,
                        })
                      }
                    >
                      <option value="">选择目标库连接…</option>
                      {(conns ?? []).map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}（{c.dialect}）
                        </option>
                      ))}
                    </Select>
                    <CodeEditor
                      value={draft.teardown_script}
                      onChange={(teardown_script) => patch({ teardown_script })}
                      language="sql"
                      height="140px"
                    />
                    <p className="text-small text-faint-foreground">
                      多条语句用 <code className="font-mono">;</code> 分隔。SQL 里可以写{" "}
                      <code className="font-mono">{"${变量名}"}</code>
                      （含本夹具刚提取的变量）；变量名写错时<span className="text-foreground">不执行</span>
                      并记一条告警，不会把字面量送进库。
                    </p>
                  </>
                )}

                {draft.teardown_kind !== "none" && (
                  <p className="text-small text-faint-foreground">
                    收尾失败只记提示，<span className="text-foreground">不改用例状态</span>；用例失败时收尾照样执行。
                  </p>
                )}
              </div>

              {/* ---- 生效范围 / 顺序 / 开关 ---- */}
              <div className="space-y-3 rounded-md border border-border p-3">
                <div className="flex flex-wrap items-center gap-3">
                  <span className="text-small font-medium text-foreground">生效范围</span>
                  <Select
                    className="w-40"
                    aria-label="夹具生效范围"
                    value={draft.apply_to}
                    onChange={(e) => patch({ apply_to: e.target.value as Draft["apply_to"] })}
                  >
                    <option value="project">整个项目</option>
                    <option value="suite">指定套件</option>
                  </Select>
                  <span className="ml-auto inline-flex items-center gap-2 text-small text-muted-foreground">
                    顺序号
                    <Input
                      className="w-16"
                      type="number"
                      value={draft.order_no}
                      onChange={(e) => patch({ order_no: Number(e.target.value) || 0 })}
                    />
                  </span>
                  <Switch
                    checked={draft.enabled}
                    onChange={(enabled) => patch({ enabled })}
                    label="启用"
                  />
                </div>

                {draft.apply_to === "suite" && (
                  <div className="space-y-1.5">
                    {(suites ?? []).length === 0 ? (
                      <p className="text-small text-faint-foreground">该项目还没有套件</p>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {(suites ?? []).map((s) => {
                          const on = draft.suite_ids.includes(s.id);
                          return (
                            <button
                              key={s.id}
                              onClick={() =>
                                patch({
                                  suite_ids: on
                                    ? draft.suite_ids.filter((i) => i !== s.id)
                                    : [...draft.suite_ids, s.id],
                                })
                              }
                              className={
                                "rounded-md border px-2 py-1 text-small transition-colors " +
                                (on
                                  ? "border-primary bg-primary/10 text-foreground"
                                  : "border-border text-muted-foreground hover:text-foreground")
                              }
                            >
                              {s.name}
                            </button>
                          );
                        })}
                      </div>
                    )}
                    <p className="text-small text-faint-foreground">
                      只在勾中的套件执行时装载；散跑用例（不走套件）一律不装载。
                    </p>
                  </div>
                )}
              </div>

              <div className="flex items-center justify-end gap-2 border-t border-border pt-3">
                <span className="mr-auto text-small text-faint-foreground">
                  {draft.setup_kind === "api"
                    ? `前置：${apiName(draft.setup_api_id)}`
                    : "前置：脚本"}
                </span>
                <Button variant="default" onClick={() => setEditing(null)}>
                  取消
                </Button>
                <Button onClick={save} disabled={saving || !draft.name.trim()}>
                  {saving ? "保存中…" : "保存"}
                </Button>
              </div>
            </div>
          )}
        </div>
      </fieldset>
    </Modal>
  );
}
