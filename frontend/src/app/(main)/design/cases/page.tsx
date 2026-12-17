"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import dynamic from "next/dynamic";
import { Plus, Search, Loader2, Trash2, FlaskConical, FileCode, Video, Folder, FolderOpen, FolderPlus, ChevronRight, Pencil } from "lucide-react";
import { mutate } from "swr";
import { PageHeader, Button, Card, Field, Modal, Input, Select, EmptyState } from "@/components/ui";
import { useProjects, useCases, useCaseFolders, createCase, createCaseFolder, updateCaseFolder, deleteCaseFolder, updateCase, type TestCaseItem } from "@/lib/hooks";
import { folderCounts, folderPath, isDescendant, type CaseFolderItem } from "@/lib/caseTree";
import { formatDateTime } from "@/lib/utils";
import api from "@/lib/api";
import { error as toastError, apiError } from "@/lib/toast";
import { BrowserRecorderModal } from "@/components/case-editor/BrowserRecorderModal";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

const loadScriptLibraryModal = () =>
  import("@/components/case-editor/ScriptLibraryModal");
const ScriptLibraryModal = dynamic(
  () => loadScriptLibraryModal().then((module) => module.ScriptLibraryModal),
  { ssr: false }
);

function getStepCount(item: TestCaseItem): number {
  const raw = item.case_type === "ui" ? item.ui_steps : item.api_steps;
  if (!raw) return 0;
  try {
    const steps = JSON.parse(raw) as Array<{ api_id?: number; api_ids?: number[] }>;
    if (!Array.isArray(steps)) return 0;
    return item.case_type === "api"
      ? steps.reduce(
          (count, step) => count + (step.api_ids?.length ?? (step.api_id ? 1 : 0)),
          0
        )
      : steps.length;
  } catch {
    return 0;
  }
}

/** 用例管理 —— 对接后端真实 API。 */
export default function CasesPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());
  const [keyword, setKeyword] = useState("");
  const [open, setOpen] = useState(false);
  const [newCaseFolder, setNewCaseFolder] = useState<number | null>(null);
  const [folderOpen, setFolderOpen] = useState(false);
  const [folderEdit, setFolderEdit] = useState<CaseFolderItem | null>(null);
  const [folderName, setFolderName] = useState("");
  const [folderKeywords, setFolderKeywords] = useState("");
  const [folderParent, setFolderParent] = useState<number | null>(null);
  const [folderSaving, setFolderSaving] = useState(false);
  const [saving, setSaving] = useState(false);
  const [scriptLibOpen, setScriptLibOpen] = useState(false);
  const [recorderOpen, setRecorderOpen] = useState(false);
  const [form, setForm] = useState({ name: "", case_type: "api" });
  const [nameError, setNameError] = useState("");
  const router = useRouter();

  const activePid = projectId ?? projects?.[0]?.id ?? null;
  const { data: folders } = useCaseFolders(activePid);
  const { data: allCases } = useCases(activePid);
  const { data: cases, isLoading } = useCases(activePid, keyword || undefined, keyword ? null : selected);
  const counts = useMemo(() => folderCounts(folders ?? [], allCases ?? []), [folders, allCases]);
  const byParent = useMemo(() => {
    const nodes = new Map<number | null, CaseFolderItem[]>();
    for (const folder of folders ?? []) {
      const siblings = nodes.get(folder.parent_id) ?? [];
      siblings.push(folder);
      nodes.set(folder.parent_id, siblings);
    }
    return nodes;
  }, [folders]);

  const bulk = useBulkSelection(cases ?? [], JSON.stringify([activePid, selected, keyword]));
  const [bulkFolderId, setBulkFolderId] = useState(0);
  const shownFolders = (folders ?? []).filter((folder) => {
    let parent = folder.parent_id; const seen = new Set<number>();
    while (parent != null && !seen.has(parent)) {
      if (collapsed.has(parent)) return false;
      seen.add(parent); parent = folders?.find((n) => n.id === parent)?.parent_id ?? null;
    }
    return true;
  });
  const folderBulk = useBulkSelection(shownFolders, JSON.stringify([activePid, [...collapsed].sort()]));
  function openFolderModal(edit: CaseFolderItem | null, parentId: number | null) {
    setFolderEdit(edit);
    setFolderName(edit?.name ?? "");
    setFolderKeywords(edit?.keywords.join("、") ?? "");
    setFolderParent(edit?.parent_id ?? parentId);
    setFolderOpen(true);
  }

  async function saveFolder() {
    if (!activePid || !folderName.trim()) return;
    const keywords = folderKeywords.split(/[,，、\n]/).map((word) => word.trim()).filter(Boolean);
    setFolderSaving(true);
    try {
      if (folderEdit) {
        await updateCaseFolder(folderEdit.id, { name: folderName.trim(), parent_id: folderParent, keywords });
      } else {
        const created = await createCaseFolder({ project_id: activePid, parent_id: folderParent, name: folderName.trim(), keywords });
        setSelected(created.id);
      }
      setFolderOpen(false);
    } catch (e) {
      apiError(e, "保存目录失败");
    } finally {
      setFolderSaving(false);
    }
  }

  async function removeFolder(folder: CaseFolderItem) {
    if (!confirm(`删除目录「${folder.name}」？目录须先清空。`)) return;
    try {
      await deleteCaseFolder(folder.id);
      if (selected === folder.id) setSelected(folder.parent_id);
    } catch (e) {
      apiError(e, "删除目录失败");
    }
  }

  function renderFolder(folder: CaseFolderItem, depth = 0): ReactNode {
    const children = byParent.get(folder.id) ?? [];
    const expanded = !collapsed.has(folder.id);
    return (
      <div key={folder.id}>
        <div className={`group flex min-h-9 items-center gap-1 rounded px-1 ${selected === folder.id && !keyword ? "bg-muted text-foreground" : "text-muted-foreground hover:bg-muted/50"}`} style={{ paddingLeft: `${depth * 14 + 4}px` }}>
          <BulkCheckbox checked={folderBulk.selected.has(folder.id)} onChange={() => folderBulk.toggle(folder.id)} label={"选择" + folder.name} disabled={folderBulk.busy} />
          <button data-ui-control="button" type="button" title={expanded ? "折叠目录" : "展开目录"} aria-label={expanded ? "折叠目录" : "展开目录"} className="flex h-7 w-6 shrink-0 items-center justify-center" onClick={() => setCollapsed((prev) => { const next = new Set(prev); if (next.has(folder.id)) next.delete(folder.id); else next.add(folder.id); return next; })}>
            {children.length ? <ChevronRight className={`h-3.5 w-3.5 ${expanded ? "rotate-90" : ""}`} /> : null}
          </button>
          <button data-ui-control="button" type="button" className="flex min-w-0 flex-1 items-center gap-2 text-left text-small" onClick={() => { setKeyword(""); setSelected(folder.id); }}>
            {expanded ? <FolderOpen className="h-4 w-4 shrink-0" /> : <Folder className="h-4 w-4 shrink-0" />}
            <span className="truncate" title={folder.name}>{folder.name}</span>
            <span className="ml-auto text-caption tnum">{counts.get(folder.id) ?? 0}</span>
          </button>
          <div className="flex shrink-0 items-center lg:hidden lg:group-hover:flex lg:group-focus-within:flex">
            <button data-ui-control="button" type="button" title="新建子目录" aria-label={`在${folder.name}下新建子目录`} className="p-1" onClick={() => openFolderModal(null, folder.id)}><FolderPlus className="h-3.5 w-3.5" /></button>
            <button data-ui-control="button" type="button" title="编辑目录" aria-label={`编辑${folder.name}`} className="p-1" onClick={() => openFolderModal(folder, folder.parent_id)}><Pencil className="h-3.5 w-3.5" /></button>
            <button data-ui-control="button" type="button" title="删除目录" aria-label={`删除${folder.name}`} className="p-1 hover:text-destructive" onClick={() => void removeFolder(folder)}><Trash2 className="h-3.5 w-3.5" /></button>
          </div>
        </div>
        {expanded ? children.map((child) => renderFolder(child, depth + 1)) : null}
      </div>
    );
  }

  async function handleSave() {
    if (!form.name.trim()) {
      setNameError("请输入用例名称");
      return;
    }
    if (!activePid) {
      toastError("请先选择一个项目");
      return;
    }
    setNameError("");
    setSaving(true);
    try {
      const created = await createCase({ project_id: activePid, ...form, folder_id: newCaseFolder === null ? undefined : newCaseFolder });
      setOpen(false);
      setForm({ name: "", case_type: "api" });
      router.push(`/design/cases/${created.id}`);
    } catch (e) {
      apiError(e, "保存失败");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(item: TestCaseItem) {
    if (!confirm(`删除用例「${item.name}」？`)) return;
    try {
      await api.delete(`/design/cases/${item.id}`);
      await mutate((key) => typeof key === "string" && key.startsWith("/design/cases?"));
    } catch {
      toastError("删除失败");
    }
  }

  async function moveCase(caseId: number, folderId: number) {
    try {
      await updateCase(caseId, { folder_id: folderId || null });
    } catch (e) {
      apiError(e, "移动用例失败");
    }
  }

  function folderOptions() {
    return <>
      <option value={0}>未分类</option>
      {(folders ?? []).map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder.id, folders ?? [])}</option>)}
    </>;
  }

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="02 / 设计"
        title="用例管理"
        description="项目用例"
        actions={
          <>
            <Select
              aria-label="选择项目"
              value={activePid ?? ""}
              onChange={(e) => { setProjectId(Number(e.target.value)); setSelected(null); setKeyword(""); setCollapsed(new Set()); }}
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
                data-ui-control="field"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索用例"
                className="h-9 w-52 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button onClick={() => { setNewCaseFolder(keyword ? null : selected); setOpen(true); }} disabled={!activePid}>
              <Plus className="h-4 w-4" />
              新增用例
            </Button>
            <Button variant="default" onClick={() => setRecorderOpen(true)} disabled={!activePid}>
              <Video className="h-4 w-4" />
              脚本录入
            </Button>
            <Button
              variant="default"
              onClick={() => setScriptLibOpen(true)}
              onMouseEnter={() => void loadScriptLibraryModal()}
              onFocus={() => void loadScriptLibraryModal()}
              disabled={!activePid}
            >
              <FileCode className="h-4 w-4" />
              前置脚本库
            </Button>
          </>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="用例管理" />
      ) : (
        <div className="grid min-h-[460px] grid-cols-1 gap-0 border-t border-border lg:grid-cols-[260px_minmax(0,1fr)]">
          <aside className="max-h-64 overflow-y-auto border-b border-border py-4 pr-3 lg:max-h-[70vh] lg:border-b-0 lg:border-r" aria-label="用例目录">
            <div className="mb-3 flex items-center justify-between px-2">
              <span className="text-small font-semibold text-foreground">页面目录</span>
              <button data-ui-control="button" type="button" title="新建根目录" aria-label="新建根目录" disabled={!activePid} className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-50" onClick={() => openFolderModal(null, null)}><FolderPlus className="h-4 w-4" /></button>
            </div>
            <button data-ui-control="button" type="button" onClick={() => { setSelected(null); setKeyword(""); }} className={`flex h-9 w-full items-center gap-2 rounded px-3 text-left text-small ${selected === null && !keyword ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:bg-muted/50"}`}>
              <FlaskConical className="h-4 w-4" />全部用例<span className="ml-auto tnum text-caption">{allCases?.length ?? 0}</span>
            </button>
            <button data-ui-control="button" type="button" onClick={() => { setSelected(0); setKeyword(""); }} className={`flex h-9 w-full items-center gap-2 rounded px-3 text-left text-small ${selected === 0 && !keyword ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:bg-muted/50"}`}>
              <Folder className="h-4 w-4" />未分类<span className="ml-auto tnum text-caption">{counts.get(0) ?? 0}</span>
            </button>
            <BulkToolbar selection={folderBulk} actions={[{ label: "删除目录", danger: true, confirm: "删除所选目录？目录须先清空，包含用例或子目录的目录将由服务端拒绝。", run: async (folder) => {
              await deleteCaseFolder(folder.id); if (selected === folder.id) setSelected(folder.parent_id);
            } }]} />
            <div className="mt-2 space-y-0.5">{(byParent.get(null) ?? []).map((folder) => renderFolder(folder))}</div>
          </aside>
          <section className="min-w-0 py-4 lg:pl-5">
            <Select aria-label="批量移动到目录" value={bulkFolderId} onChange={(e) => setBulkFolderId(Number(e.target.value))} disabled={bulk.busy}>{folderOptions()}</Select>
            <BulkToolbar selection={bulk} actions={[
              { label: "移动到目录", confirm: () => `将所选用例移动到「${bulkFolderId ? folderPath(bulkFolderId, folders ?? []) : "未分类"}」？`, run: (c) => {
                if (bulkFolderId && !folders?.some((f) => f.id === bulkFolderId)) return Promise.reject(new Error("目标目录已失效，请重新选择"));
                return updateCase(c.id, { folder_id: bulkFolderId || null });
              } },
              { label: "批量删除", danger: true, confirm: "删除所选用例？引用错误将显示在失败回执中。", run: async (c) => {
                await api.delete(`/design/cases/${c.id}`);
                await mutate((key) => typeof key === "string" && (key.startsWith("/design/cases?") || key.startsWith("/design/case-folders?")));
              } },
            ]} />
            <div className="mb-3 flex items-center justify-between gap-2 text-small font-medium text-foreground">
              <span className="truncate">{keyword ? `搜索结果：${keyword}` : selected === null ? "全部用例" : selected === 0 ? "未分类" : folderPath(selected, folders ?? [])}</span>
              <span className="shrink-0 text-caption font-normal text-muted-foreground">{cases?.length ?? 0} 条用例</span>
            </div>
            {isLoading ? (
              <div className="flex items-center justify-center py-20 text-muted-foreground"><Loader2 className="mr-2 h-5 w-5 animate-spin" />加载中…</div>
            ) : (cases ?? []).length === 0 ? (
              <EmptyState title={keyword ? "没有匹配的用例" : "此目录暂无用例"} />
            ) : (
          <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border md:hidden">
            {(cases ?? []).map((c) => (
              <div key={c.id} className="space-y-3 p-3">
                <div className="flex items-start gap-2">
                  <BulkCheckbox checked={bulk.selected.has(c.id)} onChange={() => bulk.toggle(c.id)} label={"选择" + c.name} disabled={bulk.busy} />
                  <Link href={`/design/cases/${c.id}`} className="min-w-0 flex-1 break-words font-medium text-foreground hover:text-primary">{c.name}</Link>
                  {c.source === "ai" ? <span className="rounded bg-primary/10 px-1.5 py-0.5 text-caption text-primary">AI</span> : null}
                  <button data-ui-control="button" type="button" title="删除用例" aria-label={`删除${c.name}`} className="shrink-0 p-1 text-muted-foreground hover:text-destructive" onClick={() => void handleDelete(c)}><Trash2 className="h-4 w-4" /></button>
                </div>
                <div className="flex items-center gap-3 text-caption text-muted-foreground">
                  <span>{c.case_type === "ui" ? "UI" : "API"}</span>
                  <span>{getStepCount(c)} 步</span>
                  <span>{formatDateTime(c.created_at)}</span>
                </div>
                <Select aria-label={`移动${c.name}到目录`} title="移动到目录" className="w-full text-small" value={c.folder_id ?? 0} onChange={(event) => void moveCase(c.id, Number(event.target.value))}>
                  {folderOptions()}
                </Select>
              </div>
            ))}
          </div>
          <div className="hidden overflow-x-auto md:block">
            <table className="min-w-[720px] w-full text-body">
              <thead>
                <tr className="border-b border-border text-left text-caption font-medium uppercase tracking-wide text-muted-foreground">
                  <th className="px-4 py-3">选择</th>
                  <th className="px-4 py-3">用例名称</th>
                  <th className="px-4 py-3">类型</th>
                  <th className="px-4 py-3">所属页面</th>
                  <th className="px-4 py-3">步骤数</th>
                  <th className="px-4 py-3">创建时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {(cases ?? []).map((c) => (
                  <tr
                    key={c.id}
                    className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                  >
                    <td className="px-4 py-3"><BulkCheckbox checked={bulk.selected.has(c.id)} onChange={() => bulk.toggle(c.id)} label={"选择" + c.name} disabled={bulk.busy} /></td>
                    <td className="px-4 py-3">
                      <Link
                        href={`/design/cases/${c.id}`}
                        className="flex items-center gap-2.5 font-medium text-foreground transition-colors hover:text-primary"
                      >
                        <FlaskConical className="h-4 w-4 text-muted-foreground" />
                        {c.name}
                        {c.source === "ai" ? (
                          <span className="rounded bg-primary/10 px-1.5 py-0.5 text-caption font-medium text-primary">
                            AI
                          </span>
                        ) : null}
                      </Link>
                    </td>
                    <td className="px-4 py-3">
                      <span className="rounded bg-muted px-2 py-0.5 text-small text-muted-foreground">
                        {c.case_type === "ui" ? "UI" : "API"}
                      </span>
                    </td>
                    <td className="min-w-36 px-4 py-3">
                      <Select aria-label={`移动${c.name}到目录`} title="移动到目录" className="max-w-48 text-small" value={c.folder_id ?? 0} onChange={(event) => void moveCase(c.id, Number(event.target.value))}>
                        {folderOptions()}
                      </Select>
                    </td>
                    <td className="px-4 py-3 tnum text-muted-foreground">{getStepCount(c)}</td>
                    <td className="px-4 py-3 text-small text-muted-foreground">
                      {formatDateTime(c.created_at)}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <button data-ui-control="button"
                        onClick={() => handleDelete(c)}
                        title="删除用例"
                        aria-label={`删除${c.name}`}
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
          </section>
        </div>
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
          <Field label="用例名称" required error={nameError}>
            <Input
              className="w-full"
              value={form.name}
              error={!!nameError}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (nameError) setNameError("");
              }}
              placeholder="如：登录成功用例"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">自动化类型</label>
            <Select
              className="w-full"
              value={form.case_type}
              onChange={(e) => setForm({ ...form, case_type: e.target.value })}
            >
              <option value="api">接口自动化</option>
              <option value="ui">UI 自动化</option>
            </Select>
            <p className="mt-2 text-caption text-muted-foreground">
              创建后进入步骤编排页面，再批量选择接口或添加 UI 操作步骤。
            </p>
          </div>
          <Field label="所属页面">
            <Select className="w-full" value={newCaseFolder ?? "auto"} onChange={(e) => setNewCaseFolder(e.target.value === "auto" ? null : Number(e.target.value))}>
              <option value="auto">按名称自动归类</option>
              <option value={0}>未分类</option>
              {(folders ?? []).map((folder) => <option key={folder.id} value={folder.id}>{folderPath(folder.id, folders ?? [])}</option>)}
            </Select>
          </Field>
        </div>
      </Modal>

      <Modal
        open={folderOpen}
        onClose={() => setFolderOpen(false)}
        title={folderEdit ? "编辑目录" : "新建目录"}
        footer={
          <>
            <Button variant="default" onClick={() => setFolderOpen(false)}>取消</Button>
            <Button onClick={() => void saveFolder()} disabled={folderSaving || !folderName.trim()}>{folderSaving ? "保存中…" : "保存"}</Button>
          </>
        }
      >
        <div className="space-y-4">
          <Field label="目录名称" required><Input className="w-full" value={folderName} onChange={(e) => setFolderName(e.target.value)} /></Field>
          <Field label="上级目录">
            <Select className="w-full" value={folderParent ?? 0} onChange={(e) => setFolderParent(Number(e.target.value) || null)}>
              <option value={0}>项目根目录</option>
              {(folders ?? []).filter((folder) => !folderEdit || !isDescendant(folder.id, folderEdit.id, folders ?? [])).map((folder) => (
                <option key={folder.id} value={folder.id}>{folderPath(folder.id, folders ?? [])}</option>
              ))}
            </Select>
          </Field>
          <Field label="自动归类关键词">
            <Input className="w-full" value={folderKeywords} onChange={(e) => setFolderKeywords(e.target.value)} placeholder="例如：订单、下单、退款" />
          </Field>
        </div>
      </Modal>

      {scriptLibOpen ? (
        <ScriptLibraryModal
          open
          onClose={() => setScriptLibOpen(false)}
          projectId={activePid}
        />
      ) : null}
      <BrowserRecorderModal
        open={recorderOpen}
        projectId={activePid}
        onClose={() => setRecorderOpen(false)}
        onStarted={(recordingId) => {
          setRecorderOpen(false);
          // 进入全屏录制页（本页签内跳转，不另开 tab）：那页在 (main) 之外、不套侧边栏，
          // 画面按 16:9 等比铺满整屏。
          router.push(`/record/${recordingId}`);
        }}
      />
    </div>
  );
}
