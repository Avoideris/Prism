"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useEffect, useMemo, useRef, useState } from "react";
import { Database, Download, Loader2, Plus, Save, Table2, Trash2, Upload } from "lucide-react";
import {
  Button,
  Card,
  EmptyState,
  Input,
  Modal,
  Segmented,
  Select,
  Switch,
  Textarea,
} from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import {
  createParamDataset,
  deleteParamDataset,
  parseParamData,
  previewParamSql,
  updateParamDataset,
  useDBConnections,
  useParamDataset,
  useParamDatasets,
  PARAM_MAX_ROWS,
  type ParamColumn,
  type ParamDataset,
  type ParamRow,
} from "@/lib/hooks";

/**
 * 参数化数据集编辑器（§3.7）——左列表右编辑器的主从结构。
 *
 * 不做成弹窗：一个数据集是「列 × 行」的二维表，塞进 Modal 里横竖都不够摆。
 *
 * 两个来源的语义差别必须让用户看见：
 * - 手工表格：库里存的行就是要跑的行，所见即所得。
 * - SQL 取数：库里不存行，**每次执行现连被测库取**，因此本页的取数结果只是预览。
 */

/** 前端侧列名校验，与后端 services.param_data.validate_column_name 同规则。 */
const BAD_COLUMN_CHARS = /[\s${}]/;

function columnErrors(columns: ParamColumn[]): string[] {
  const errors: string[] = [];
  const seen = new Set<string>();
  columns.forEach((c) => {
    const name = (c.name ?? "").trim();
    if (!name) {
      errors.push("列名不能为空");
      return;
    }
    if (BAD_COLUMN_CHARS.test(name)) {
      errors.push(`列名「${name}」不能包含空格或 $ { } —— 用例里要以 \${${name}} 的形式引用它`);
      return;
    }
    if (seen.has(name)) errors.push(`列名「${name}」重复`);
    seen.add(name);
  });
  return errors;
}

/** 新增行的临时 id（负数）：给 React key 用，后端 normalize 会换成正式 id。 */
let tempRowId = -1;
function nextTempRowId() {
  tempRowId -= 1;
  return tempRowId;
}

function emptyRow(columns: ParamColumn[]): ParamRow {
  const values: Record<string, string> = {};
  columns.forEach((c) => (values[c.name] = ""));
  return { id: nextTempRowId(), values, enabled: true, expect_fail: false, note: "" };
}

/** CSV 单元格转义：含逗号/引号/换行的值必须包引号，引号自身翻倍。 */
function csvCell(value: string): string {
  return /[",\n\r]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
}

function exportCsv(ds: ParamDataset) {
  const header = ds.columns.map((c) => csvCell(c.name)).join(",");
  const lines = ds.rows.map((r) =>
    ds.columns.map((c) => csvCell(r.values?.[c.name] ?? "")).join(",")
  );
  // 带 BOM：Excel 不认无 BOM 的 UTF-8，中文列名会变乱码
  const blob = new Blob(["﻿" + [header, ...lines].join("\r\n")], {
    type: "text/csv;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${ds.name || "param-dataset"}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

export function ParamDatasetPanel({ projectId }: { projectId: number | null }) {
  const { data: datasets, isLoading } = useParamDatasets(projectId);
  const { data: dbConns } = useDBConnections(projectId);

  const [selectedId, setSelectedId] = useState<number | null>(null);
  const { data: detail } = useParamDataset(selectedId);

  const [draft, setDraft] = useState<ParamDataset | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const mutationLock = useRef(false);
  const viewRef = useRef({ projectId, selectedId });
  viewRef.current = { projectId, selectedId };
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  // 新建
  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState("");
  const [creating, setCreating] = useState(false);

  // 导入
  const [importOpen, setImportOpen] = useState(false);
  const [importFormat, setImportFormat] = useState<"csv" | "json">("csv");
  const [importText, setImportText] = useState("");
  const [importBusy, setImportBusy] = useState(false);
  const [preview, setPreview] = useState<{
    columns: ParamColumn[];
    rows: ParamRow[];
    notes: string[];
  } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // SQL 取数预览
  const [sqlBusy, setSqlBusy] = useState(false);
  const [sqlPreview, setSqlPreview] = useState<{
    columns: ParamColumn[];
    rows: ParamRow[];
    error: string;
  } | null>(null);

  // 切项目：清空选中与草稿，否则会拿上个项目的数据集接着编辑
  useEffect(() => {
    setSelectedId(null);
    setDraft(null);
    setDirty(false);
  }, [projectId]);

  // 列表到手时默认选第一个
  useEffect(() => {
    if (selectedId === null && datasets && datasets.length > 0) setSelectedId(datasets[0].id);
  }, [datasets, selectedId]);

  // 详情到手时初始化草稿。只在「换了数据集」时覆盖——SWR 后台 revalidate
  // 不该把用户正在编辑的行冲掉。
  useEffect(() => {
    if (detail && detail.id === selectedId && detail.project_id === projectId && detail.id !== draft?.id) {
      setDraft(structuredClone(detail));
      setDirty(false);
      setSqlPreview(null);
      setMessage(null);
    }
  }, [detail, draft?.id, selectedId, projectId]);

  const errors = useMemo(() => (draft ? columnErrors(draft.columns) : []), [draft]);
  const isSql = (draft?.source ?? "manual") === "sql";

  const bulk = useBulkSelection(datasets ?? [], `param-datasets:${projectId}`);
  // Stable backend/temporary ids, never indexes: deleting a row must not retarget selection.
  const selectableRows = isSql ? [] : (draft?.rows ?? []).filter((row): row is ParamRow & { id: number } => row.id !== null);
  const rowBulk = useBulkSelection(selectableRows, `param-rows:${projectId}:${selectedId}:${isSql}`);
  const editorLocked = saving || creating || bulk.busy || rowBulk.busy;
  async function changeBulkRow(row: ParamRow & { id: number }, changes: Partial<ParamRow> | null) {
    if (mutationLock.current || bulk.busy) throw new Error("正在保存或删除数据集，请稍后重试");
    setDraft((current) => current ? { ...current, rows: changes === null ? current.rows.filter((r) => r.id !== row.id) : current.rows.map((r) => r.id === row.id ? { ...r, ...changes } : r) } : current);
    setDirty(true); setMessage(null);
  }

  function patch(p: Partial<ParamDataset>) {
    if (mutationLock.current || bulk.busy || rowBulk.busy) return;
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
    setMessage(null);
  }

  function selectDataset(id: number) {
    if (mutationLock.current || bulk.busy || rowBulk.busy) return;
    if (dirty && !confirm("当前数据集有未保存的修改，确认切换？")) return;
    setSelectedId(id);
    setDraft(null);
    setDirty(false);
  }

  /** 改列名时同步迁移每行的键，否则行里的值会变成没人引用的孤儿键。 */
  function renameColumn(index: number, name: string) {
    if (!draft) return;
    const old = draft.columns[index]?.name;
    const columns = draft.columns.map((c, i) => (i === index ? { ...c, name } : c));
    const rows =
      old === undefined || old === name
        ? draft.rows
        : draft.rows.map((r) => {
            const values: Record<string, string> = {};
            Object.entries(r.values ?? {}).forEach(([k, v]) => {
              values[k === old ? name : k] = v;
            });
            if (!(name in values)) values[name] = "";
            return { ...r, values };
          });
    patch({ columns, rows });
  }

  function addColumn() {
    if (!draft) return;
    const used = new Set(draft.columns.map((c) => c.name));
    let n = draft.columns.length + 1;
    while (used.has(`col${n}`)) n += 1;
    const name = `col${n}`;
    patch({
      columns: [...draft.columns, { name, description: "" }],
      rows: draft.rows.map((r) => ({ ...r, values: { ...r.values, [name]: "" } })),
    });
  }

  function removeColumn(index: number) {
    if (!draft) return;
    const name = draft.columns[index]?.name;
    patch({
      columns: draft.columns.filter((_, i) => i !== index),
      rows: draft.rows.map((r) => {
        const values = { ...r.values };
        if (name !== undefined) delete values[name];
        return { ...r, values };
      }),
    });
  }

  function patchRow(index: number, p: Partial<ParamRow>) {
    if (!draft) return;
    patch({ rows: draft.rows.map((r, i) => (i === index ? { ...r, ...p } : r)) });
  }

  async function handleSave() {
    if (!draft || errors.length > 0 || mutationLock.current || bulk.busy || rowBulk.busy) return;
    mutationLock.current = true;
    setSaving(true);
    setMessage(null);
    try {
      const saved = await updateParamDataset(
        draft.id,
        {
          name: draft.name,
          description: draft.description,
          source: draft.source,
          columns: draft.columns.map((c) => ({ ...c, name: c.name.trim() })),
          rows: draft.rows,
          db_conn_id: draft.db_conn_id,
          sql: draft.sql,
          max_rows: draft.max_rows,
        },
        projectId ?? undefined
      );
      if (viewRef.current.projectId !== projectId || viewRef.current.selectedId !== draft.id) return;
      setDraft(structuredClone(saved));
      setDirty(false);
      setMessage({ ok: true, text: `已保存，共 ${saved.rows.length} 行` });
    } catch (e) {
      setMessage({ ok: false, text: apiErrorMessage(e, "保存失败") });
    } finally {
      mutationLock.current = false;
      setSaving(false);
    }
  }

  async function handleCreate() {
    if (!projectId || !createName.trim() || mutationLock.current || bulk.busy || rowBulk.busy) return;
    mutationLock.current = true;
    setCreating(true);
    try {
      const created = await createParamDataset({
        project_id: projectId,
        name: createName.trim(),
        columns: [{ name: "col1", description: "" }],
      });
      if (viewRef.current.projectId !== projectId) return;
      setCreateOpen(false);
      setCreateName("");
      setSelectedId(created.id);
      setDraft(structuredClone(created));
      setDirty(false);
    } catch (e) {
      setMessage({ ok: false, text: apiErrorMessage(e, "新建失败") });
    } finally {
      mutationLock.current = false;
      setCreating(false);
    }
  }

  async function deleteBulkDataset(d: { id: number }) {
    if (mutationLock.current || rowBulk.busy) throw new Error("正在保存或编辑行，请稍后删除");
    mutationLock.current = true;
    try {
      await deleteParamDataset(d.id, projectId ?? undefined);
      if (viewRef.current.projectId === projectId && viewRef.current.selectedId === d.id) { setSelectedId(null); setDraft(null); setDirty(false); }
    } finally { mutationLock.current = false; }
  }

  async function handleDelete(id: number, name: string) {
    if (mutationLock.current || bulk.busy || rowBulk.busy) return;
    if (!confirm(`确认删除数据集「${name}」？`)) return;
    try {
      await deleteBulkDataset({ id });
    } catch (e) {
      // 被用例绑定时后端回 409 并列出用例名，原样透出比"删除失败"有用
      setMessage({ ok: false, text: apiErrorMessage(e, "删除失败") });
    }
  }

  async function handleParse() {
    setImportBusy(true);
    try {
      setPreview(await parseParamData(importFormat, importText));
    } catch (e) {
      setMessage({ ok: false, text: apiErrorMessage(e, "解析失败") });
    } finally {
      setImportBusy(false);
    }
  }

  function readFile(file: File) {
    const reader = new FileReader();
    reader.onload = () => {
      setImportText(String(reader.result ?? ""));
      setImportFormat(file.name.toLowerCase().endsWith(".json") ? "json" : "csv");
      setPreview(null);
    };
    reader.readAsText(file, "utf-8");
  }

  /** 应用导入结果：替换 = 列与行都换掉；追加 = 只加行（列取两边并集）。 */
  function applyImport(mode: "replace" | "append") {
    if (!draft || !preview) return;
    if (mode === "replace") {
      patch({ columns: preview.columns, rows: preview.rows });
    } else {
      const names = new Set(draft.columns.map((c) => c.name));
      const columns = [...draft.columns, ...preview.columns.filter((c) => !names.has(c.name))];
      // 导入行的 id 全部作废：与现有行撞号会让用例的行勾选指向错的行
      const rows = [
        ...draft.rows,
        ...preview.rows.map((r) => ({ ...r, id: nextTempRowId() })),
      ];
      patch({ columns, rows });
    }
    setImportOpen(false);
    setPreview(null);
    setImportText("");
  }

  async function handleSqlPreview() {
    if (!draft?.db_conn_id) {
      setSqlPreview({ columns: [], rows: [], error: "请先选择取数用的数据库连接" });
      return;
    }
    setSqlBusy(true);
    try {
      setSqlPreview(
        await previewParamSql({ db_conn_id: draft.db_conn_id, sql: draft.sql ?? "" })
      );
    } catch (e) {
      setSqlPreview({ columns: [], rows: [], error: apiErrorMessage(e, "取数失败") });
    } finally {
      setSqlBusy(false);
    }
  }

  if (!projectId) {
    return <EmptyState title="请先选择项目" />;
  }

  return (
    <fieldset disabled={editorLocked} className="flex min-w-0 flex-col gap-4 border-0 p-0 lg:flex-row">
      {/* 左：数据集列表 */}
      <Card className="w-full shrink-0 p-3 lg:w-64">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-small font-medium text-foreground">数据集</span>
          <Button variant="ghost" size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建
          </Button>
        </div>

        <BulkToolbar selection={bulk} actions={[
          { label: "批量删除数据集", danger: true, confirm: (rows) => `删除所选 ${rows.length} 个数据集？${dirty && rows.some((d) => d.id === selectedId) ? "当前数据集未保存的修改也将丢失。" : ""}被用例引用的数据集会保留并显示失败原因。`, eligible: () => !saving && !rowBulk.busy && !creating, run: deleteBulkDataset },
        ]} />
        {isLoading ? (
          <p className="py-6 text-center text-small text-muted-foreground">加载中…</p>
        ) : !datasets || datasets.length === 0 ? (
          <p className="py-6 text-center text-small text-faint-foreground">
            还没有数据集，点「新建」开始
          </p>
        ) : (
          <div className="space-y-1">
            {datasets.map((d) => (
              <div
                key={d.id}
                className={
                  d.id === selectedId
                    ? "flex items-center justify-between gap-1 rounded-md border border-primary/40 bg-primary/5 px-2 py-1.5"
                    : "flex items-center justify-between gap-1 rounded-md border border-transparent px-2 py-1.5 hover:bg-muted/50"
                }
              >
                <BulkCheckbox checked={bulk.selected.has(d.id)} onChange={() => bulk.toggle(d.id)} label={"选择" + d.name} disabled={bulk.busy} />
                <button
                  type="button"
                  onClick={() => selectDataset(d.id)}
                  className="min-w-0 flex-1 text-left"
                >
                  <div className="flex items-center gap-1.5">
                    {d.source === "sql" ? (
                      <Database className="h-3.5 w-3.5 shrink-0 text-foreground" />
                    ) : (
                      <Table2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                    )}
                    <span className="truncate text-body text-foreground" title={d.name}>
                      {d.name}
                    </span>
                  </div>
                  <span className="text-caption text-muted-foreground">
                    {d.column_names.length} 列 ·{" "}
                    {d.source === "sql"
                      ? "执行时取数"
                      : `${d.row_count} 行（启用 ${d.enabled_row_count}）`}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => handleDelete(d.id, d.name)}
                  className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除数据集"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        )}
      </Card>

      {/* 右：编辑器 */}
      <div className="min-w-0 flex-1 space-y-4">
        {!draft ? (
          <EmptyState title="从左侧选择一个数据集，或新建一个" />
        ) : (
          <>
            {/* 基本信息 */}
            <Card className="space-y-3 p-4">
              <div className="flex flex-wrap items-center gap-3">
                <Input
                  className="w-56 font-medium"
                  value={draft.name}
                  onChange={(e) => patch({ name: e.target.value })}
                  placeholder="数据集名称"
                />
                <Input
                  className="min-w-0 flex-1"
                  value={draft.description ?? ""}
                  onChange={(e) => patch({ description: e.target.value })}
                  placeholder="描述（可选）"
                />
                {dirty && <span className="text-small text-warning">未保存</span>}
                <Button variant="primary" onClick={handleSave} disabled={editorLocked || errors.length > 0}>
                  {saving ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Save className="h-4 w-4" />
                  )}
                  {saving ? "保存中…" : "保存"}
                </Button>
              </div>

              <div className="flex flex-wrap items-center gap-4">
                <div className="flex items-center gap-2">
                  <span className="text-small text-muted-foreground">数据来源</span>
                  <Segmented
                    options={[
                      { value: "manual", label: "手工表格" },
                      { value: "sql", label: "SQL 取数" },
                    ]}
                    value={isSql ? "sql" : "manual"}
                    onChange={(source) => patch({ source })}
                  />
                </div>
                <div className="flex items-center gap-2">
                  <span className="text-small text-muted-foreground">行数上限</span>
                  <Input
                    className="w-24"
                    type="number"
                    min={1}
                    max={PARAM_MAX_ROWS}
                    value={draft.max_rows ?? ""}
                    onChange={(e) =>
                      patch({ max_rows: e.target.value ? Number(e.target.value) : null })
                    }
                    placeholder={String(PARAM_MAX_ROWS)}
                  />
                  <span className="text-caption text-faint-foreground">
                    留空 = {PARAM_MAX_ROWS}；全局硬上限 {PARAM_MAX_ROWS} 行，只能往小调
                  </span>
                </div>
              </div>

              {errors.length > 0 && (
                <ul className="space-y-0.5 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
                  {errors.map((err, i) => (
                    <li key={i}>{err}</li>
                  ))}
                </ul>
              )}
              {message && (
                <p
                  className={
                    message.ok
                      ? "rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-foreground"
                      : "rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive"
                  }
                >
                  {message.text}
                </p>
              )}
            </Card>

            {/* 列管理 */}
            <Card className="space-y-3 p-4">
              <div className="flex items-center justify-between">
                <span className="text-small font-medium text-foreground">
                  列定义（用例里以 <code className="font-mono">{"${列名}"}</code> 引用）
                </span>
                <Button variant="ghost" size="sm" onClick={addColumn}>
                  <Plus className="h-3.5 w-3.5" />
                  加列
                </Button>
              </div>
              {draft.columns.length === 0 ? (
                <p className="text-small text-faint-foreground">还没有列，点「加列」开始</p>
              ) : (
                <div className="flex flex-wrap gap-2">
                  {draft.columns.map((c, i) => (
                    <div
                      key={i}
                      className="flex items-center gap-1.5 rounded-md border border-border bg-muted/30 px-2 py-1.5"
                    >
                      <Input
                        className="w-28 font-mono"
                        value={c.name}
                        onChange={(e) => renameColumn(i, e.target.value)}
                        placeholder="列名"
                      />
                      <Input
                        className="w-32"
                        value={c.description}
                        onChange={(e) =>
                          patch({
                            columns: draft.columns.map((x, j) =>
                              j === i ? { ...x, description: e.target.value } : x
                            ),
                          })
                        }
                        placeholder="说明"
                      />
                      <button
                        type="button"
                        onClick={() => removeColumn(i)}
                        className="text-faint-foreground transition-colors hover:text-destructive"
                        aria-label="删除列"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            {/* SQL 取数 */}
            {isSql && (
              <Card className="space-y-3 p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <Database className="h-4 w-4 text-muted-foreground" />
                  <Select
                    className="w-56"
                    value={String(draft.db_conn_id ?? "")}
                    onChange={(e) =>
                      patch({ db_conn_id: e.target.value ? Number(e.target.value) : null })
                    }
                  >
                    <option value="">未选择取数库</option>
                    {(dbConns ?? []).map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}（{c.dialect}）
                      </option>
                    ))}
                  </Select>
                  <Button variant="default" onClick={handleSqlPreview} disabled={sqlBusy}>
                    {sqlBusy && <Loader2 className="h-4 w-4 animate-spin" />}
                    取数预览
                  </Button>
                </div>
                <Textarea
                  className="w-full font-mono"
                  rows={4}
                  value={draft.sql ?? ""}
                  onChange={(e) => patch({ sql: e.target.value })}
                  placeholder="SELECT username, pwd FROM t_test_account WHERE env='qa'"
                />
                <p className="text-small text-faint-foreground">
                  只允许单条 <code className="font-mono">SELECT</code> /{" "}
                  <code className="font-mono">WITH</code> 查询，写操作会被拒绝（要写库请用用例的「后置处理」）。
                  <span className="text-warning">
                    {" "}
                    SQL 来源的行不落库，每次执行都现取——下方表格仅为预览。
                  </span>
                </p>

                {sqlPreview &&
                  (sqlPreview.error ? (
                    <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
                      {sqlPreview.error}
                    </p>
                  ) : (
                    <div className="scrollbar-hover max-h-64 overflow-auto rounded-lg border border-border">
                      <table className="w-full text-small">
                        <thead>
                          <tr className="border-b border-border bg-muted/60 text-left">
                            {sqlPreview.columns.map((c) => (
                              <th key={c.name} className="px-3 py-2 font-mono font-medium">
                                {c.name}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {sqlPreview.rows.map((r, i) => (
                            <tr key={i} className="border-b border-border last:border-0">
                              {sqlPreview.columns.map((c) => (
                                <td key={c.name} className="px-3 py-1.5 text-muted-foreground">
                                  {r.values?.[c.name] ?? ""}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      <p className="px-3 py-2 text-caption text-muted-foreground">
                        取到 {sqlPreview.rows.length} 行
                      </p>
                    </div>
                  ))}
              </Card>
            )}

            {/* 行表格（手工来源） */}
            {!isSql && (
              <Card className="space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-small font-medium text-foreground">
                    数据行 · 共 {draft.rows.length} 行（启用{" "}
                    {draft.rows.filter((r) => r.enabled).length} 行）
                  </span>
                  <div className="flex items-center gap-1.5">
                    <Button variant="ghost" size="sm" onClick={() => setImportOpen(true)}>
                      <Upload className="h-3.5 w-3.5" />
                      导入 CSV / JSON
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => exportCsv(draft)}
                      disabled={draft.rows.length === 0}
                    >
                      <Download className="h-3.5 w-3.5" />
                      导出 CSV
                    </Button>
                  </div>
                </div>

                <p className="text-caption text-muted-foreground">批量行操作仅修改草稿，点击保存后生效。</p>
                <BulkToolbar selection={rowBulk} actions={[
                  { label: "批量启用行", run: (row) => changeBulkRow(row, { enabled: true }) },
                  { label: "批量停用行", run: (row) => changeBulkRow(row, { enabled: false }) },
                  { label: "批量预期失败", run: (row) => changeBulkRow(row, { expect_fail: true }) },
                  { label: "批量取消预期失败", run: (row) => changeBulkRow(row, { expect_fail: false }) },
                  { label: "批量删除行", danger: true, confirm: "从当前草稿删除所选行？保存后生效。", run: (row) => changeBulkRow(row, null) },
                ]} />
                <div className="scrollbar-hover overflow-x-auto rounded-lg border border-border">
                  <table className="w-full text-small">
                    <thead>
                      <tr className="border-b border-border bg-muted/60 text-left">
                        <th className="w-10 px-2 py-2">选择</th>
                        <th className="w-10 px-2 py-2 text-center">#</th>
                        {draft.columns.map((c) => (
                          <th key={c.name} className="px-2 py-2 font-mono font-medium">
                            {c.name}
                          </th>
                        ))}
                        <th className="w-32 px-2 py-2">备注</th>
                        <th className="w-16 px-2 py-2" title="不启用的行编译成 pytest.mark.skip">
                          启用
                        </th>
                        <th
                          className="w-20 px-2 py-2"
                          title="预期失败的行编译成 pytest.mark.xfail(strict=False)"
                        >
                          预期失败
                        </th>
                        <th className="w-10 px-2 py-2" />
                      </tr>
                    </thead>
                    <tbody>
                      {draft.rows.length === 0 ? (
                        <tr>
                          <td
                            colSpan={draft.columns.length + 6}
                            className="px-3 py-10 text-center text-muted-foreground"
                          >
                            还没有数据行，点下方「加一行」或导入 CSV / JSON
                          </td>
                        </tr>
                      ) : (
                        draft.rows.map((row, i) => (
                          <tr key={row.id ?? i} className="border-b border-border last:border-0">
                            <td className="px-2 py-1.5"><BulkCheckbox checked={row.id !== null && rowBulk.selected.has(row.id)} onChange={() => { if (row.id !== null) rowBulk.toggle(row.id); }} label={`选择第 ${i + 1} 行`} disabled={rowBulk.busy || row.id === null} /></td>
                            <td className="px-2 py-1.5 text-center text-caption text-faint-foreground">
                              {i + 1}
                            </td>
                            {draft.columns.map((c) => (
                              <td key={c.name} className="px-2 py-1.5">
                                <Input
                                  className="w-full min-w-24 font-mono"
                                  value={row.values?.[c.name] ?? ""}
                                  onChange={(e) =>
                                    patchRow(i, {
                                      values: { ...row.values, [c.name]: e.target.value },
                                    })
                                  }
                                />
                              </td>
                            ))}
                            <td className="px-2 py-1.5">
                              <Input
                                className="w-full"
                                value={row.note}
                                onChange={(e) => patchRow(i, { note: e.target.value })}
                                placeholder="行标签"
                              />
                            </td>
                            <td className="px-2 py-1.5">
                              <Switch
                                checked={row.enabled}
                                onChange={(enabled) => patchRow(i, { enabled })}
                                label={`第 ${i + 1} 行启用`}
                              />
                            </td>
                            <td className="px-2 py-1.5">
                              <Switch
                                checked={row.expect_fail}
                                onChange={(expect_fail) => patchRow(i, { expect_fail })}
                                label={`第 ${i + 1} 行预期失败`}
                              />
                            </td>
                            <td className="px-2 py-1.5">
                              <button
                                type="button"
                                onClick={() =>
                                  patch({ rows: draft.rows.filter((_, j) => j !== i) })
                                }
                                className="text-faint-foreground transition-colors hover:text-destructive"
                                aria-label="删除行"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </button>
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>

                <div className="flex items-center justify-between">
                  <Button
                    variant="default"
                    size="sm"
                    onClick={() => patch({ rows: [...draft.rows, emptyRow(draft.columns)] })}
                    disabled={draft.columns.length === 0}
                  >
                    <Plus className="h-3.5 w-3.5" />
                    加一行
                  </Button>
                  <p className="text-caption text-faint-foreground">
                    备注即行标签，会出现在 pytest 测试项 id 与执行结果里；留空则取首列值。
                  </p>
                </div>
              </Card>
            )}
          </>
        )}
      </div>

      {/* 新建数据集 */}
      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="新建参数化数据集"
        footer={
          <>
            <Button variant="ghost" onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreate} disabled={creating || !createName.trim()}>
              {creating ? "创建中…" : "创建"}
            </Button>
          </>
        }
      >
        <label className="mb-1.5 block text-small text-muted-foreground">数据集名称</label>
        <Input
          className="w-full"
          value={createName}
          onChange={(e) => setCreateName(e.target.value)}
          placeholder="如 login_accounts"
        />
        <p className="mt-2 text-small text-faint-foreground">
          创建后可加列、加行，或直接导入 CSV / JSON。名称在项目内唯一。
        </p>
      </Modal>

      {/* 导入 */}
      <Modal
        open={importOpen}
        onClose={() => {
          setImportOpen(false);
          setPreview(null);
        }}
        title="导入 CSV / JSON"
        width="max-w-3xl"
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => {
                setImportOpen(false);
                setPreview(null);
              }}
            >
              取消
            </Button>
            <Button variant="default" onClick={handleParse} disabled={importBusy || !importText.trim()}>
              {importBusy ? "解析中…" : "解析预览"}
            </Button>
            <Button
              variant="default"
              onClick={() => applyImport("append")}
              disabled={!preview || preview.rows.length === 0}
            >
              追加到现有行
            </Button>
            <Button
              onClick={() => applyImport("replace")}
              disabled={!preview || preview.rows.length === 0}
            >
              替换现有列与行
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="flex items-center gap-3">
            <Segmented
              options={[
                { value: "csv", label: "CSV" },
                { value: "json", label: "JSON" },
              ]}
              value={importFormat}
              onChange={(f) => {
                setImportFormat(f);
                setPreview(null);
              }}
            />
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.json,.txt"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) readFile(file);
                e.target.value = "";
              }}
            />
            <Button variant="default" size="sm" onClick={() => fileRef.current?.click()}>
              <Upload className="h-3.5 w-3.5" />
              选择文件
            </Button>
            <span className="text-caption text-faint-foreground">
              {importFormat === "csv"
                ? "首行表头即列名"
                : "对象数组（键即列名）或平台导出的 {columns, rows}"}
            </span>
          </div>

          <Textarea
            className="w-full font-mono"
            rows={8}
            value={importText}
            onChange={(e) => {
              setImportText(e.target.value);
              setPreview(null);
            }}
            placeholder={
              importFormat === "csv"
                ? "username,pwd\nalice,123456\nbob,abcdef"
                : '[{"username":"alice","pwd":"123456"}]'
            }
          />

          {preview && (
            <div className="space-y-2">
              {preview.notes.length > 0 && (
                <ul className="space-y-0.5 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
                  {preview.notes.map((n, i) => (
                    <li key={i}>{n}</li>
                  ))}
                </ul>
              )}
              <div className="scrollbar-hover max-h-64 overflow-auto rounded-lg border border-border">
                <table className="w-full text-small">
                  <thead>
                    <tr className="border-b border-border bg-muted/60 text-left">
                      {preview.columns.map((c) => (
                        <th key={c.name} className="px-3 py-2 font-mono font-medium">
                          {c.name}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {preview.rows.map((r, i) => (
                      <tr key={i} className="border-b border-border last:border-0">
                        {preview.columns.map((c) => (
                          <td key={c.name} className="px-3 py-1.5 text-muted-foreground">
                            {r.values?.[c.name] ?? ""}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="text-caption text-muted-foreground">
                解析出 {preview.columns.length} 列 / {preview.rows.length} 行。
                「替换」会丢弃当前列与行；「追加」只加行，列取两边并集。
              </p>
            </div>
          )}
        </div>
      </Modal>
    </fieldset>
  );
}
