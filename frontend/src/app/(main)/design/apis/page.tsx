"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useMemo, useState } from "react";
import dynamic from "next/dynamic";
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
  Upload,
  FlaskConical,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Card,
  Field,
  Modal,
  Input,
  Select,
  MethodBadge,
  EmptyState,
  ContextMenu,
  useContextMenu,
  Textarea,
} from "@/components/ui";
import {
  useProjects,
  useApis,
  useApiModules,
  useApiFixtures,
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
import { NoProjectGuide } from "@/components/project/NoProjectGuide";
import {
  parseKV,
  serializeKV,
  parseBody,
  serializeBody,
  parsePrecondition,
  serializePrecondition,
  parseExtractors,
  serializeExtractors,
  type ApiEditorForm,
  type BodyModel,
  type KVRow,
  type PreconditionModel,
} from "@/components/api-editor/model";
import type { Assertion, Extractor } from "@/components/case-editor/types";
import { success, error as toastError, apiError } from "@/lib/toast";

const loadApiEditorModal = () => import("@/components/api-editor/ApiEditorModal");
const ApiEditorModal = dynamic(
  () => loadApiEditorModal().then((module) => module.ApiEditorModal),
  { ssr: false }
);

const loadApiFixtureModal = () => import("@/components/api-editor/ApiFixtureModal");
const ApiFixtureModal = dynamic(
  () => loadApiFixtureModal().then((module) => module.ApiFixtureModal),
  { ssr: false }
);

/** 左树选中项：null=全部接口，0=未分组，正数=模块 id */
type Selection = number | null;

/** 接口管理 —— 左侧模块树 + 右侧接口列表，树与行右键可就地增删改。 */
export default function ApiManagementPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activePid = projectId ?? projects?.[0]?.id ?? null;

  const [keyword, setKeyword] = useState("");
  const [modKeyword, setModKeyword] = useState("");
  const [sel, setSel] = useState<Selection>(null);
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());

  const { data: modules } = useApiModules(activePid);
  // 选中模块后走后端 module_id 过滤；全部视图不传
  const { data: apis, isLoading } = useApis(activePid, keyword || undefined, sel);
  // 全量列表仅用于树上的接口计数（SWR 缓存，切模块不会重复请求）
  const { data: allApis } = useApis(activePid);
  // 夹具（§5.39）：这里只为在列表上标出"哪个接口是夹具体"——夹具隐式生效，
  // 不在列表上现形的话，一个接口被夹具当 setup 用这件事在界面上无处可见。
  const { data: fixtures } = useApiFixtures(activePid);

  /** api_id → 引用它的夹具作用域集合（一个接口可能被多个夹具引用） */
  const fixtureRoles = useMemo(() => {
    const map = new Map<number, Set<"session" | "case">>();
    for (const f of fixtures ?? []) {
      for (const id of [f.setup_api_id, f.teardown_api_id]) {
        if (!id) continue;
        const bucket = map.get(id) ?? new Set<"session" | "case">();
        bucket.add(f.scope);
        map.set(id, bucket);
      }
    }
    return map;
  }, [fixtures]);

  const bulk = useBulkSelection(apis ?? [], JSON.stringify([activePid, sel, keyword]));
  const [bulkModuleId, setBulkModuleId] = useState(0);
  const menu = useContextMenu();

  // 弹窗
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [editApi, setEditApi] = useState<ApiItem | null>(null);
  const [form, setForm] = useState<ApiEditorForm>({
    name: "",
    method: "GET",
    path: "",
    module_id: "" as string,
  });
  // 接口参数（Tab 编辑）：headers / params 行数组、body 模型、默认断言、前置条件模型、当前 Tab
  const [headerRows, setHeaderRows] = useState<KVRow[]>([]);
  const [paramRows, setParamRows] = useState<KVRow[]>([]);
  const [bodyModel, setBodyModel] = useState<BodyModel>({ type: "none", content: "", form: [] });
  const [assertions, setAssertions] = useState<Assertion[]>([]);
  // 响应提取器（§5.35）：提取只在接口资产上维护，用例步骤不再各配一份
  const [extractors, setExtractors] = useState<Extractor[]>([]);
  const [precondition, setPrecondition] = useState<PreconditionModel>({
    pre_language: "python",
    pre_script: "",
    pre_dependencies: [],
  });
  const [apiTab, setApiTab] = useState("headers");

  const [modModal, setModModal] = useState(false);
  const [modSaving, setModSaving] = useState(false);
  /** 模块弹窗上下文：edit=改名目标，parent=新建时的父模块 */
  const [modCtx, setModCtx] = useState<{
    edit?: ApiModuleItem;
    parent?: number | null;
  }>({});
  const [modName, setModName] = useState("");
  const [modError, setModError] = useState("");

  // 接口夹具管理弹窗
  const [fixtureOpen, setFixtureOpen] = useState(false);

  // 导入
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importSrc, setImportSrc] = useState<
    "auto" | "curl" | "openapi" | "postman" | "yapi" | "apifox"
  >("auto");
  const [importContent, setImportContent] = useState("");
  const [importFileName, setImportFileName] = useState("");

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

  /**
   * 模块树搜索：命中节点 + 其祖先链（保证可达）+ 其子孙（便于继续下钻）。
   * 返回 null 表示未过滤。
   */
  const visibleModules = useMemo(() => {
    const kw = modKeyword.trim().toLowerCase();
    if (!kw) return null;
    const list = modules ?? [];
    const byId = new Map(list.map((m) => [m.id, m]));
    const childrenOf = new Map<number, ApiModuleItem[]>();
    for (const m of list) {
      if (m.parent_id == null) continue;
      const arr = childrenOf.get(m.parent_id);
      if (arr) arr.push(m);
      else childrenOf.set(m.parent_id, [m]);
    }
    const keep = new Set<number>();
    for (const m of list) {
      if (!m.name.toLowerCase().includes(kw)) continue;
      keep.add(m.id);
      // 祖先链
      let p = m.parent_id ?? null;
      while (p != null && !keep.has(p)) {
        keep.add(p);
        p = byId.get(p)?.parent_id ?? null;
      }
      // 子孙
      const stack = [...(childrenOf.get(m.id) ?? [])];
      while (stack.length) {
        const c = stack.pop()!;
        if (keep.has(c.id)) continue;
        keep.add(c.id);
        stack.push(...(childrenOf.get(c.id) ?? []));
      }
    }
    return keep;
  }, [modKeyword, modules]);

  const shownModules = (modules ?? []).filter((m) => {
    if (visibleModules) return visibleModules.has(m.id);
    let parent = m.parent_id; const seen = new Set<number>();
    while (parent != null && !seen.has(parent)) {
      if (collapsed.has(parent)) return false;
      seen.add(parent); parent = modules?.find((n) => n.id === parent)?.parent_id ?? null;
    }
    return true;
  });
  const moduleBulk = useBulkSelection(shownModules, JSON.stringify([activePid, modKeyword, [...collapsed].sort()]));
  function toggle(id: number) {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  /** 打开接口弹窗。`item` 为空即新建；`moduleId` 指定新建落在哪个模块下
   *  （树上现点的模块 `sel` 是 setState 异步的，同一轮里读不到新值，所以显式传）。 */
  function openApiModal(item?: ApiItem, moduleId?: number) {
    setEditApi(item ?? null);
    setForm({
      name: item?.name ?? "",
      method: item?.method ?? "GET",
      path: item?.path ?? "",
      module_id:
        item?.module_id != null
          ? String(item.module_id)
          : moduleId != null
          ? String(moduleId)
          : typeof sel === "number" && sel > 0
          ? String(sel)
          : "",
    });
    // 加载接口资产定义：headers/params/body/默认断言/提取变量/前置条件
    setHeaderRows(parseKV(item?.headers));
    setParamRows(parseKV(item?.params));
    setBodyModel(parseBody(item?.body));
    try {
      setAssertions(item?.assertions ? JSON.parse(item.assertions) : []);
    } catch {
      setAssertions([]);
    }
    setExtractors(parseExtractors(item?.extractors));
    setPrecondition(parsePrecondition(item ?? {}));
    setApiTab("headers");
    setOpen(true);
  }

  function openModuleModal(ctx: { edit?: ApiModuleItem; parent?: number | null }) {
    setModCtx(ctx);
    setModName(ctx.edit?.name ?? "");
    setModModal(true);
  }

  async function handleSave() {
    // 字段必填校验已前移到 ApiEditorModal 的保存按钮（红字提示），
    // 这里只兜底项目未选中的情形（该提示在弹框外，用 toast）。
    if (!form.name.trim() || !form.path.trim() || !activePid) {
      if (!activePid) toastError("请先选择一个项目");
      return;
    }
    setSaving(true);
    try {
      const moduleId = form.module_id ? Number(form.module_id) : null;
      const payload = {
        name: form.name.trim(),
        method: form.method,
        path: form.path,
        module_id: moduleId,
        headers: serializeKV(headerRows),
        params: serializeKV(paramRows),
        body: serializeBody(bodyModel),
        assertions: assertions.length ? JSON.stringify(assertions) : null,
        extractors: serializeExtractors(extractors),
        ...serializePrecondition(precondition),
      };
      if (editApi) {
        await updateApi(editApi.id, payload);
      } else {
        await createApi({ project_id: activePid, ...payload });
      }
      setOpen(false);
      setEditApi(null);
      setForm({ name: "", method: "GET", path: "", module_id: "" });
      setHeaderRows([]);
      setParamRows([]);
      setBodyModel({ type: "none", content: "", form: [] });
      setAssertions([]);
      setExtractors([]);
      setPrecondition({
        pre_language: "python",
        pre_script: "",
        pre_dependencies: [],
      });
    } catch (e) {
      apiError(e, "保存失败");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(item: ApiItem) {
    if (!confirm(`删除接口「${item.name}」？`)) return;
    try {
      await deleteApiItem(item.id);
    } catch (e) {
      // 被夹具/用例引用时后端返 409 并点名是谁在引用，这句话必须原样弹出来——
      // 只说"删除失败"的话，用户没有任何线索去找那个引用方
      apiError(e, "删除失败");
    }
  }

  async function handleSaveModule() {
    // 必填提示：模块名缺失时点亮字段红字（不再静默 return）
    if (!modName.trim()) {
      setModError("请输入模块名称");
      return;
    }
    if (!activePid) {
      toastError("请先选择一个项目");
      return;
    }
    setModError("");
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
      apiError(e, "保存失败");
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
      toastError("删除失败");
    }
  }

  async function handleImport() {
    if (!activePid || !importContent.trim()) return;
    setImporting(true);
    try {
      const res = await importApis(activePid, importContent, importSrc);
      if (res.code === 200) {
        success(res.message);
        setImportOpen(false);
        setImportContent("");
        setImportSrc("auto");
        setImportFileName("");
      } else {
        toastError(res.message);
      }
    } catch (e) {
      apiError(e, "导入失败");
    } finally {
      setImporting(false);
    }
  }

  async function handleImportFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;

    const extension = file.name.toLowerCase().split(".").pop() ?? "";
    const supportedExtensions = new Set(["json", "yaml", "yml", "txt", "curl"]);
    if (!supportedExtensions.has(extension)) {
      toastError("暂不支持该文件类型，请选择 JSON、YAML、YML、TXT 或 cURL 文件");
      event.target.value = "";
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      toastError("导入文件不能超过 10MB");
      event.target.value = "";
      return;
    }

    try {
      const content = await file.text();
      if (!content.trim()) {
        toastError("导入文件为空");
        return;
      }
      setImportContent(content);
      setImportFileName(file.name);
      // cURL 文件可以直接走 cURL 解析，其余格式交给 auto 自动识别。
      if (extension === "curl" || extension === "txt") {
        const firstLine = content.trimStart().split(/\r?\n/, 1)[0].trimStart();
        if (firstLine.startsWith("curl ")) setImportSrc("curl");
        else if (importSrc === "curl") setImportSrc("auto");
      } else if (importSrc === "curl") {
        setImportSrc("auto");
      }
    } catch {
      toastError("读取导入文件失败，请确认文件可正常打开");
    } finally {
      // 允许再次选择同一个文件
      event.target.value = "";
    }
  }

  /** 在指定模块下新建接口：树上悬停 ＋、右键菜单、空态按钮共用这一个。
   *  统一走 openApiModal，避免各自拼 set* 时漏重置 headers/body/断言等状态、把上个接口的值带进新接口。 */
  function newApiInModule(moduleId: number) {
    setSel(moduleId);
    openApiModal(undefined, moduleId);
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
        onSelect: () => newApiInModule(m.id),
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
    let children = tree.get(parent) ?? [];
    if (visibleModules) children = children.filter((m) => visibleModules.has(m.id));
    return children.map((m) => {
      let kids = tree.get(m.id) ?? [];
      if (visibleModules) kids = kids.filter((k) => visibleModules.has(k.id));
      // 搜索时忽略折叠状态，保证命中节点始终可见
      const isOpen = visibleModules ? true : !collapsed.has(m.id);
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
            <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}><BulkCheckbox checked={moduleBulk.selected.has(m.id)} onChange={() => moduleBulk.toggle(m.id)} label={"选择" + m.name} disabled={moduleBulk.busy} /></span>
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
            {/* 悬停/聚焦才现形的「在此新建接口」：此前这件事只有右键菜单一条路，
                而右键是学来的、不是看来的（行上那个 `group` 类原本就没人消费）。
                键盘可达：Tab 能停在这个按钮上，focus-visible 时同样现形。 */}
            <button
              onClick={(e) => {
                e.stopPropagation();
                newApiInModule(m.id);
              }}
              disabled={!activePid}
              title={`在「${m.name}」下新建接口`}
              aria-label={`在「${m.name}」下新建接口`}
              data-new-api-in-module={m.id}
              className="shrink-0 rounded p-0.5 text-faint-foreground opacity-0 transition-opacity hover:bg-muted hover:text-foreground focus-visible:opacity-100 group-hover:opacity-100 disabled:pointer-events-none"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
            {m.source !== "manual" && (
              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 font-mono text-caption text-muted-foreground">
                {m.source}
              </span>
            )}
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
          暂无模块，点上方 ＋ 或右键新建
        </div>
      )}
      {(modules ?? []).length > 0 && visibleModules?.size === 0 && (
        <div className="px-2 py-6 text-center text-caption text-faint-foreground">
          没有匹配「{modKeyword.trim()}」的模块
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
              aria-label="选择项目"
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
                data-ui-control="field"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索接口"
                className="h-9 w-52 rounded-md border border-input bg-card pl-9 pr-3 text-body text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <Button
              variant="default"
              onClick={() => setFixtureOpen(true)}
              onMouseEnter={() => void loadApiFixtureModal()}
              onFocus={() => void loadApiFixtureModal()}
              disabled={!activePid}
              title="conftest 式共享前后置：装载后对范围内所有用例隐式生效"
            >
              <FlaskConical className="h-4 w-4" />
              夹具
              {(fixtures ?? []).length > 0 && (
                <span className="ml-0.5 rounded bg-muted px-1.5 text-caption text-muted-foreground">
                  {(fixtures ?? []).filter((f) => f.enabled !== 0).length}
                </span>
              )}
            </Button>
            <Button variant="default" onClick={() => setImportOpen(true)} disabled={!activePid}>
              <Download className="h-4 w-4" />
              导入
            </Button>
            <Button
              onClick={() => openApiModal()}
              onMouseEnter={() => void loadApiEditorModal()}
              onFocus={() => void loadApiEditorModal()}
              disabled={!activePid}
            >
              <Plus className="h-4 w-4" />
              新增接口
            </Button>
          </>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="接口管理" />
      ) : (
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

          <Card className="overflow-hidden">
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
            {/* 模块树搜索：按模块名过滤，保留祖先链，命中分支自动展开 */}
            <div className="relative border-b border-border px-3 py-2">
              <Search className="pointer-events-none absolute left-5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint-foreground" />
              <input
                data-ui-control="field"
                value={modKeyword}
                onChange={(e) => setModKeyword(e.target.value)}
                placeholder="搜索模块"
                aria-label="搜索模块"
                className="h-8 w-full rounded-md border border-input bg-card pl-7 pr-3 text-small text-foreground outline-none transition-colors placeholder:text-faint-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
              />
            </div>
            <BulkToolbar selection={moduleBulk} actions={[{ label: "删除模块", danger: true, confirm: "删除所选模块？其下接口会移到未分组，不会被删除；不会自动删除子模块；存在子模块时可能因外键限制删除失败，请先处理子模块。", run: async (m) => { await deleteApiModule(m.id); if (sel === m.id) setSel(null); } }]} />
            {treeBody}
          </Card>
        </div>

        {/* 右侧接口列表 */}
        <div>
          <Select aria-label="批量移动接口到模块" value={bulkModuleId} onChange={(e) => setBulkModuleId(Number(e.target.value))} disabled={bulk.busy}><option value={0}>未分组</option>{(modules ?? []).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}</Select>
          <BulkToolbar selection={bulk} actions={[
            { label: "移动到模块", confirm: () => `将所选接口移动到「${bulkModuleId ? modules?.find((m) => m.id === bulkModuleId)?.name ?? "已失效模块（请重新选择）" : "未分组"}」？`, run: (a) => {
              if (bulkModuleId && !modules?.some((m) => m.id === bulkModuleId)) return Promise.reject(new Error("目标模块已失效，请重新选择"));
              return updateApi(a.id, { module_id: bulkModuleId || null });
            } },
            { label: "批量删除", danger: true, confirm: "删除所选接口？引用限制由服务端校验，失败原因将保留。", run: (a) => deleteApiItem(a.id) },
          ]} />
          {isLoading ? (
            <div className="flex items-center justify-center py-20 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" />
              加载中…
            </div>
          ) : (apis ?? []).length === 0 ? (
            /* 空态是"我该往哪点"最集中的地方，此前它只有一句话：
               新增只能去右上角工具条或者右键树。按钮带着当前选中的模块建，
               所以在「订单」下点它建出来的接口就落在「订单」里。 */
            <EmptyState
              title={
                keyword.trim()
                  ? `「${selLabel}」下没有匹配「${keyword.trim()}」的接口`
                  : `「${selLabel}」下暂无接口`
              }
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <Button
                    onClick={() => openApiModal()}
                    onMouseEnter={() => void loadApiEditorModal()}
                    disabled={!activePid}
                  >
                    <Plus className="h-4 w-4" />
                    新增接口
                  </Button>
                  <Button
                    variant="default"
                    onClick={() => setImportOpen(true)}
                    disabled={!activePid}
                  >
                    <Download className="h-4 w-4" />
                    导入
                  </Button>
                </div>
              }
            />
          ) : (
            <Card className="overflow-hidden p-0">
              <div className="overflow-x-auto">
                <table className="w-full text-body">
                  <thead>
                    <tr className="border-b border-border text-left text-caption font-medium tracking-[0.04em] text-muted-foreground">
                      <th className="px-4 py-3">选择</th>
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
                          <BulkCheckbox checked={bulk.selected.has(a.id)} onChange={() => bulk.toggle(a.id)} label={"选择" + a.name} disabled={bulk.busy} />
                        </td>
                        <td className="px-4 py-3">
                          <MethodBadge method={a.method} />
                        </td>
                        <td className="px-4 py-3 font-mono text-small text-muted-foreground">
                          {a.path}
                        </td>
                        <td className="px-4 py-3 font-medium text-foreground">
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            {a.name}
                            {[...(fixtureRoles.get(a.id) ?? [])].map((scope) => (
                              <span
                                key={scope}
                                className="inline-flex items-center gap-1 rounded bg-primary/10 px-1.5 py-0.5 text-caption font-normal text-primary"
                                title="该接口被接口夹具当作前置/收尾使用，范围内的用例会自动执行它"
                              >
                                <FlaskConical className="h-3 w-3" />
                                夹具·{scope === "session" ? "会话" : "用例"}
                              </span>
                            ))}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="flex items-center justify-end gap-3">
                            <button
                              onClick={() => openApiModal(a)}
                              onMouseEnter={() => void loadApiEditorModal()}
                              onFocus={() => void loadApiEditorModal()}
                              className="text-muted-foreground transition-colors hover:text-foreground"
                              aria-label="编辑"
                              title="编辑"
                            >
                              <Pencil className="h-4 w-4" />
                            </button>
                            <button
                              onClick={() => handleDelete(a)}
                              className="text-muted-foreground transition-colors hover:text-destructive"
                              aria-label="删除"
                              title="删除"
                            >
                              <Trash2 className="h-4 w-4" />
                            </button>
                          </div>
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
      )}

      {open ? (
        <ApiEditorModal
          editApi={editApi}
          form={form}
          setForm={setForm}
          saving={saving}
          onSave={handleSave}
          onClose={() => setOpen(false)}
          activePid={activePid}
          modules={modules}
          headerRows={headerRows}
          setHeaderRows={setHeaderRows}
          paramRows={paramRows}
          setParamRows={setParamRows}
          bodyModel={bodyModel}
          setBodyModel={setBodyModel}
          assertions={assertions}
          setAssertions={setAssertions}
          extractors={extractors}
          setExtractors={setExtractors}
          precondition={precondition}
          setPrecondition={setPrecondition}
          apiTab={apiTab}
          setApiTab={setApiTab}
        />
      ) : null}

      {/* 接口夹具（§5.39）：入口挂这里而不是新开一级菜单——夹具体只能是接口/脚本/SQL，
          选接口时就在同一个页面里 */}
      {fixtureOpen ? (
        <ApiFixtureModal
          open={fixtureOpen}
          onClose={() => setFixtureOpen(false)}
          projectId={activePid}
        />
      ) : null}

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
        <Field label="模块名称" required error={modError}>
          <Input
            className="w-full"
            value={modName}
            error={!!modError}
            onChange={(e) => {
              setModName(e.target.value);
              if (modError) setModError("");
            }}
            placeholder="如：用户中心"
            autoFocus
          />
        </Field>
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
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-caption text-muted-foreground">也可以从文件导入</span>
              <label data-ui-control="segmented" className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-input px-2.5 py-1.5 text-small text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20">
                <Upload className="h-3.5 w-3.5" />
                选择文件
                <input
                  type="file"
                  className="sr-only"
                  accept=".json,.yaml,.yml,.txt,.curl,application/json,text/yaml,text/plain"
                  onChange={handleImportFile}
                />
              </label>
            </div>
            {importFileName && (
              <p className="mb-2 truncate text-caption text-muted-foreground" title={importFileName}>
                已选择：{importFileName}
              </p>
            )}
            <Textarea
              className="h-48 w-full p-2 font-mono text-small"
              value={importContent}
              onChange={(e) => {
                setImportContent(e.target.value);
                setImportFileName("");
              }}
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
