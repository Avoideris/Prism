"use client";

import { useMemo, useState } from "react";
import {
  Plus,
  Search,
  Loader2,
  Trash2,
  Download,
  FolderTree,
  Folder,
  FolderOpen,
  Pencil,
  ChevronRight,
  Inbox,
  Layers,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Modal,
  Input,
  Select,
  MethodBadge,
  EmptyState,
  ContextMenu,
  useContextMenu,
} from "@/components/ui";
import {
  useProjects,
  useApis,
  useApiModules,
  createApi,
  updateApi,
  deleteApiItem,
  createApiModule,
  updateApiModule,
  deleteApiModule,
  importApis,
  type ApiItem,
  type ApiModuleItem,
} from "@/lib/hooks";

/** 左树选中项：null=全部接口，0=未分组，正数=模块 id */
type Selection = number | null;

/** 接口管理 —— 左侧模块树 + 右侧接口列表，树与行右键可就地增删改。 */
export default function ApiManagementPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activePid = projectId ?? projects?.[0]?.id ?? null;

  const [keyword, setKeyword] = useState("");
  const [sel, setSel] = useState<Selection>(null);
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());

  const { data: modules } = useApiModules(activePid);
  // 选中模块后走后端 module_id 过滤；全部视图不传
  const { data: apis, isLoading } = useApis(activePid, keyword || undefined, sel);
  // 全量列表仅用于树上的接口计数（SWR 缓存，切模块不会重复请求）
  const { data: allApis } = useApis(activePid);

  const menu = useContextMenu();

  // 弹窗
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [editApi, setEditApi] = useState<ApiItem | null>(null);
  const [form, setForm] = useState({
    name: "",
    method: "GET",
    path: "",
    module_id: "" as string,
  });

  const [modModal, setModModal] = useState(false);
  const [modSaving, setModSaving] = useState(false);
  /** 模块弹窗上下文：edit=改名目标，parent=新建时的父模块 */
  const [modCtx, setModCtx] = useState<{
    edit?: ApiModuleItem;
    parent?: number | null;
  }>({});
  const [modName, setModName] = useState("");

  // 导入
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importSrc, setImportSrc] = useState<
    "auto" | "curl" | "openapi" | "postman" | "yapi" | "apifox"
  >("auto");
  const [importContent, setImportContent] = useState("");

  /** 按 parent_id 组装模块树 */
  const tree = useMemo(() => {
    const list = modules ?? [];
    const byParent = new Map<number | null, ApiModuleItem[]>();
    for (const m of list) {
      const key = m.parent_id ?? null;
      const arr = byParent.get(key);
      if (arr) arr.push(m);
      else byParent.set(key, [m]);
    }
    return byParent;
  }, [modules]);

  /** 每个模块下的接口数（不含子模块） */
  const counts = useMemo(() => {
    const map = new Map<number, number>();
    let ungrouped = 0;
    for (const a of allApis ?? []) {
      if (a.module_id == null) ungrouped++;
      else map.set(a.module_id, (map.get(a.module_id) ?? 0) + 1);
    }
    return { map, ungrouped, total: (allApis ?? []).length };
  }, [allApis]);

  function toggle(id: number) {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function openApiModal(item?: ApiItem) {
    setEditApi(item ?? null);
    setForm({
      name: item?.name ?? "",
      method: item?.method ?? "GET",
      path: item?.path ?? "",
      module_id:
        item?.module_id != null
          ? String(item.module_id)
          : typeof sel === "number" && sel > 0
          ? String(sel)
          : "",
    });
    setOpen(true);
  }

  function openModuleModal(ctx: { edit?: ApiModuleItem; parent?: number | null }) {
    setModCtx(ctx);
    setModName(ctx.edit?.name ?? "");
    setModModal(true);
  }

  async function handleSave() {
    if (!form.name.trim() || !activePid) return;
    setSaving(true);
    try {
      const moduleId = form.module_id ? Number(form.module_id) : null;
      if (editApi) {
        await updateApi(editApi.id, {
          name: form.name.trim(),
          method: form.method,
          path: form.path,
          module_id: moduleId,
        });
      } else {
        await createApi({
          project_id: activePid,
          name: form.name.trim(),
          method: form.method,
          path: form.path,
          module_id: moduleId,
        });
      }
      setOpen(false);
      setEditApi(null);
      setForm({ name: "", method: "GET", path: "", module_id: "" });
    } catch (e) {
      alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(item: ApiItem) {
    if (!confirm(`删除接口「${item.name}」？`)) return;
    try {
      await deleteApiItem(item.id);
    } catch {
      alert("删除失败");
    }
  }

  async function handleSaveModule() {
    if (!activePid || !modName.trim()) return;
    setModSaving(true);
    try {
      if (modCtx.edit) {
        await updateApiModule(modCtx.edit.id, modName.trim());
      } else {
        await createApiModule(activePid, modName.trim(), modCtx.parent ?? undefined);
      }
      setModModal(false);
      setModName("");
      setModCtx({});
    } catch (e) {
      alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setModSaving(false);
    }
  }

  async function handleDeleteModule(m: ApiModuleItem) {
    if (!confirm(`删除模块「${m.name}」？其下接口会移到「未分组」，不会被删除。`)) return;
    try {
      await deleteApiModule(m.id);
      if (sel === m.id) setSel(null);
    } catch {
      alert("删除失败");
    }
  }

  async function handleImport() {
    if (!activePid || !importContent.trim()) return;
    setImporting(true);
    try {
      const res = await importApis(activePid, importContent, importSrc);
      alert(res.message);
      if (res.code === 200) {
        setImportOpen(false);
        setImportContent("");
        setImportSrc("auto");
      }
    } catch (e) {
      alert("导入失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setImporting(false);
    }
  }

  /** 模块节点右键菜单项 */
  function moduleMenu(m: ApiModuleItem) {
    return menu.open([
      {
        label: "新建子模块",
        icon: <Plus className="h-3.5 w-3.5" />,
        onSelect: () => openModuleModal({ parent: m.id }),
      },
      {
        label: "在此新建接口",
        icon: <Plus className="h-3.5 w-3.5" />,
        onSelect: () => {
          setSel(m.id);
          setEditApi(null);
          setForm({ name: "", method: "GET", path: "", module_id: String(m.id) });
          setOpen(true);
        },
      },
      {
        label: "重命名",
        icon: <Pencil className="h-3.5 w-3.5" />,
        separatorBefore: true,
        onSelect: () => openModuleModal({ edit: m }),
      },
      {
        label: "删除模块",
        icon: <Trash2 className="h-3.5 w-3.5" />,
        destructive: true,
        onSelect: () => handleDeleteModule(m),
      },
    ]);
  }

  /** 递归渲染模块子树 */
  function renderNodes(parent: number | null, depth: number): React.ReactNode {
    const children = tree.get(parent) ?? [];
    return children.map((m) => {
      const kids = tree.get(m.id) ?? [];
      const isOpen = !collapsed.has(m.id);
      const active = sel === m.id;
      return (
        <div key={m.id}>
          <div
            role="treeitem"
            aria-expanded={kids.length ? isOpen : undefined}
            aria-selected={active}
            tabIndex={0}
            style={{ paddingLeft: 8 + depth * 14 }}
            className={`group mb-px flex cursor-pointer items-center gap-1.5 rounded-md py-2 pr-2 text-small transition-colors ${
              active
                ? "bg-muted font-medium text-foreground"
                : "text-muted-foreground hover:bg-muted/60"
            }`}
            onClick={() => setSel(m.id)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                setSel(m.id);
              }
            }}
            onContextMenu={(e) => {
              setSel(m.id);
              moduleMenu(m)(e);
            }}
          >
            {kids.length > 0 ? (
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  toggle(m.id);
                }}
                className="shrink-0 text-faint-foreground transition-transform hover:text-foreground"
                style={{ transform: isOpen ? "rotate(90deg)" : undefined }}
                aria-label={isOpen ? "折叠" : "展开"}
              >
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            ) : (
              <span className="h-3.5 w-3.5 shrink-0" />
            )}
            {isOpen && kids.length > 0 ? (
              <FolderOpen className="h-4 w-4 shrink-0 text-faint-foreground" />
            ) : (
              <Folder className="h-4 w-4 shrink-0 text-faint-foreground" />
            )}
            <span className="flex-1 truncate">{m.name}</span>
            <span className="tnum text-caption text-faint-foreground">
              {counts.map.get(m.id) ?? 0}
            </span>
          </div>
          {isOpen && kids.length > 0 && renderNodes(m.id, depth + 1)}
        </div>
      );
    });
  }

  /** 顶层伪节点：全部 / 未分组 */
  function pseudoNode(
    key: Selection,
    label: string,
    count: number,
    icon: React.ReactNode
  ) {
    const active = sel === key;
    return (
      <div
        role="treeitem"
        aria-selected={active}
        tabIndex={0}
        className={`mb-px flex cursor-pointer items-center gap-2 rounded-md px-2 py-2 text-small transition-colors ${
          active
            ? "bg-muted font-medium text-foreground"
            : "text-muted-foreground hover:bg-muted/60"
        }`}
        onClick={() => setSel(key)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            setSel(key);
          }
        }}
      >
        <span className="h-3.5 w-3.5 shrink-0" />
        {icon}
        <span className="flex-1 truncate">{label}</span>
        <span className="tnum text-caption text-faint-foreground">{count}</span>
      </div>
    );
  }

  const selLabel =
    sel === null
      ? "全部接口"
      : sel === 0
      ? "未分组"
      : modules?.find((m) => m.id === sel)?.name ?? "接口";

  const treeBody = (
    <div
      role="tree"
      aria-label="接口模块树"
      className="max-h-[600px] overflow-y-auto p-2"
      onContextMenu={menu.open([
        {
          label: "新建根模块",
          icon: <Plus className="h-3.5 w-3.5" />,
          onSelect: () => openModuleModal({ parent: null }),
        },
      ])}
    >
      {pseudoNode(null, "全部接口", counts.total, <Layers className="h-4 w-4 shrink-0 text-faint-foreground" />)}
      {pseudoNode(0, "未分组", counts.ungrouped, <Inbox className="h-4 w-4 shrink-0 text-faint-foreground" />)}
      {(modules ?? []).length > 0 && <div className="my-2 h-px bg-border" />}
      {renderNodes(null, 0)}
      {(modules ?? []).length === 0 && (
        <div className="px-2 py-6 text-center text-caption text-faint-foreground">
          暂无模块，右键新建
        </div>
      )}
    </div>
  );

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="01 / 设计"
        title="接口管理"
        description="左侧模块树组织接口，树与列表右键可就地增删改"
        actions={
          <>
            <Select
              value={activePid ?? ""}
              onChange={(e) => {
                setProjectId(Number(e.target.value));
                setSel(null);
              }}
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
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索接口"
                className="h-9 w-52 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button variant="default" onClick={() => setImportOpen(true)} disabled={!activePid}>
              <Download className="h-4 w-4" />
              导入
            </Button>
            <Button onClick={() => openApiModal()} disabled={!activePid}>
              <Plus className="h-4 w-4" />
              新增接口
            </Button>
          </>
        }
      />

      <div className="flex flex-col gap-4 lg:grid lg:grid-cols-[260px_1fr] lg:gap-6">
        {/* 左侧模块树：<lg 折为 Select */}
        <div>
          <div className="flex gap-2 lg:hidden">
            <Select
              className="w-full"
              value={sel === null ? "" : String(sel)}
              onChange={(e) => setSel(e.target.value === "" ? null : Number(e.target.value))}
            >
              <option value="">全部接口（{counts.total}）</option>
              <option value="0">未分组（{counts.ungrouped}）</option>
              {(modules ?? []).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}（{counts.map.get(m.id) ?? 0}）
                </option>
              ))}
            </Select>
            <Button
              variant="default"
              onClick={() => openModuleModal({ parent: null })}
              disabled={!activePid}
            >
              <Plus className="h-4 w-4" />
            </Button>
          </div>

          <Card className="hidden overflow-hidden lg:block">
            <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-4 py-2.5">
              <FolderTree className="h-4 w-4 text-faint-foreground" />
              <span className="text-small font-medium text-foreground">模块</span>
              <button
                onClick={() => openModuleModal({ parent: null })}
                disabled={!activePid}
                className="ml-auto text-faint-foreground transition-colors hover:text-foreground disabled:opacity-40"
                aria-label="新建根模块"
              >
                <Plus className="h-4 w-4" />
              </button>
            </div>
            {treeBody}
          </Card>
        </div>

        {/* 右侧接口列表 */}
        <div>
          {isLoading ? (
            <div className="flex items-center justify-center py-20 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" />
              加载中…
            </div>
          ) : (apis ?? []).length === 0 ? (
            <EmptyState title={`「${selLabel}」下暂无接口`} />
          ) : (
            <Card className="overflow-hidden p-0">
              <div className="overflow-x-auto">
                <table className="w-full text-body">
                  <thead>
                    <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
                      <th className="px-4 py-3">方法</th>
                      <th className="px-4 py-3">路径</th>
                      <th className="px-4 py-3">名称</th>
                      <th className="px-4 py-3 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(apis ?? []).map((a) => (
                      <tr
                        key={a.id}
                        className="border-b border-border/60 transition-colors last:border-0 hover:bg-muted/40"
                        onContextMenu={menu.open([
                          {
                            label: "编辑",
                            icon: <Pencil className="h-3.5 w-3.5" />,
                            onSelect: () => openApiModal(a),
                          },
                          {
                            label: "删除",
                            icon: <Trash2 className="h-3.5 w-3.5" />,
                            destructive: true,
                            separatorBefore: true,
                            onSelect: () => handleDelete(a),
                          },
                        ])}
                      >
                        <td className="px-4 py-3">
                          <MethodBadge method={a.method} />
                        </td>
                        <td className="px-4 py-3 font-mono text-small text-muted-foreground">
                          {a.path}
                        </td>
                        <td className="px-4 py-3 font-medium text-foreground">{a.name}</td>
                        <td className="px-4 py-3 text-right">
                          <button
                            onClick={() => handleDelete(a)}
                            className="text-muted-foreground transition-colors hover:text-destructive"
                            aria-label="删除"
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
        </div>
      </div>

      {/* 新建 / 编辑接口 */}
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editApi ? "编辑接口" : "新增接口"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">接口名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：用户登录"
            />
          </div>
          <div className="grid grid-cols-[100px_1fr] gap-3">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">方法</label>
              <Select
                className="w-full"
                value={form.method}
                onChange={(e) => setForm({ ...form, method: e.target.value })}
              >
                <option>GET</option>
                <option>POST</option>
                <option>PUT</option>
                <option>DELETE</option>
                <option>PATCH</option>
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">路径</label>
              <Input
                className="w-full font-mono"
                value={form.path}
                onChange={(e) => setForm({ ...form, path: e.target.value })}
                placeholder="/api/xxx"
              />
            </div>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">所属模块</label>
            <Select
              className="w-full"
              value={form.module_id}
              onChange={(e) => setForm({ ...form, module_id: e.target.value })}
            >
              <option value="">未分组</option>
              {(modules ?? []).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
      </Modal>

      {/* 新建 / 重命名模块 */}
      <Modal
        open={modModal}
        onClose={() => setModModal(false)}
        title={
          modCtx.edit
            ? "重命名模块"
            : modCtx.parent
            ? "新建子模块"
            : "新建模块"
        }
        footer={
          <>
            <Button variant="default" onClick={() => setModModal(false)}>
              取消
            </Button>
            <Button onClick={handleSaveModule} disabled={modSaving || !modName.trim()}>
              {modSaving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <label className="mb-1.5 block text-small text-muted-foreground">模块名称</label>
        <Input
          className="w-full"
          value={modName}
          onChange={(e) => setModName(e.target.value)}
          placeholder="如：用户中心"
          autoFocus
        />
      </Modal>

      <Modal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        title="导入接口（cURL / OpenAPI / Postman / YApi / ApiFox）"
        footer={
          <>
            <Button variant="default" onClick={() => setImportOpen(false)}>
              取消
            </Button>
            <Button
              onClick={handleImport}
              disabled={importing || !importContent.trim()}
            >
              {importing ? "导入中…" : "导入"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">来源</label>
            <Select
              className="w-full"
              value={importSrc}
              onChange={(e) =>
                setImportSrc(
                  e.target.value as
                    | "auto" | "curl" | "openapi" | "postman" | "yapi" | "apifox"
                )
              }
            >
              <option value="auto">自动识别</option>
              <option value="curl">cURL 命令</option>
              <option value="openapi">OpenAPI/Swagger（JSON/YAML）</option>
              <option value="postman">Postman Collection（JSON）</option>
              <option value="yapi">YApi（JSON）</option>
              <option value="apifox">ApiFox（JSON）</option>
            </Select>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">内容</label>
            <textarea
              className="h-48 w-full rounded-md border border-input bg-card p-2 font-mono text-small text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              value={importContent}
              onChange={(e) => setImportContent(e.target.value)}
              placeholder={
                importSrc === "curl"
                  ? "curl -X POST 'http://host/api/x' -H 'k:v' -d '{\"a\":1}'"
                  : importSrc === "postman"
                  ? "粘贴 Postman Collection JSON（v2.x，info.name + item[]）"
                  : importSrc === "yapi"
                  ? "粘贴 YApi 导出 JSON（含 data[] 接口或单接口 path/method）"
                  : importSrc === "apifox"
                  ? "粘贴 ApiFox JSON（apiDetail[] 或导出的 OpenAPI）"
                  : "粘贴 OpenAPI JSON/YAML（Swagger）、Postman/YApi/ApiFox JSON 均可，自动识别"
              }
            />
          </div>
          <p className="text-caption text-muted-foreground">
            cURL 解析为单条接口；OpenAPI 按 tag、Postman 按文件夹、YApi 按分类、ApiFox 按分组自动建立模块树。
          </p>
        </div>
      </Modal>

      <ContextMenu state={menu.state} onClose={menu.close} />
    </div>
  );
}
