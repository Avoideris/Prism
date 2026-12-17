"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useEffect, useMemo, useState } from "react";
import { FileCode2, Plus, Trash2, FolderTree, Pencil } from "lucide-react";
import {
  Button,
  Card,
  Column,
  ContextMenu,
  EmptyState,
  Field,
  Input,
  Modal,
  PageHeader,
  SearchInput,
  Select,
  Table,
  useContextMenu,
} from "@/components/ui";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import {
  createElement,
  createElementPage,
  deleteElement,
  deleteElementPage,
  ElementItem,
  ElementPageItem,
  updateElement,
  updateElementPage,
  useElementPages,
  useElements,
  useProjects,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { NoProjectGuide } from "@/components/project/NoProjectGuide";

/**
 * 定位方式。value 必须与后端 runner/ui_runner.py::_build_locator 的分支逐字对应，
 * 且必须**覆盖全部类型** —— 浏览器录制会生成 role / playwright 等类型
 * （见 services/codegen_parser.py），下拉里缺哪个，编辑那类元素时下拉就会落空，
 * 用户一保存类型就被静默改掉。
 */
const LOCATOR_TYPES = [
  { value: "xpath", label: "xpath" },
  { value: "css", label: "css" },
  { value: "id", label: "id" },
  { value: "name", label: "name（name 属性）" },
  { value: "text", label: "text（文本包含）" },
  { value: "placeholder", label: "placeholder（占位符）" },
  { value: "role", label: "role（无障碍角色，如 button[name=\"登录\"i]）" },
  { value: "label", label: "label（关联标签文本）" },
  { value: "test_id", label: "test_id（data-testid）" },
  { value: "title", label: "title（title 属性）" },
  { value: "alt", label: "alt（图片替代文本）" },
  { value: "playwright", label: "playwright（完整选择器串，可用 >> 链式）" },
];

/** 元素管理:按「页面 → 元素」维护 UI 定位器。<lg 侧树折为 Select,lg+ 双栏。 */
export default function ElementsPage() {
  const { data: projects } = useProjects();
  const [projectId, setProjectId] = useState<number | null>(null);
  const activeProject = projectId ?? projects?.[0]?.id ?? null;

  const { data: pages, isLoading: pagesLoading } = useElementPages(activeProject);
  const [pageId, setPageId] = useState<number | null>(null);
  const activePage = pageId ?? pages?.[0]?.id ?? null;

  const { data: elements, isLoading } = useElements(activePage);

  const [keyword, setKeyword] = useState("");
  const [pageModal, setPageModal] = useState(false);
  const [elModal, setElModal] = useState(false);
  const [pageName, setPageName] = useState("");
  const [form, setForm] = useState({
    name: "",
    element_kind: "element",
    locator_type: "xpath",
    locator_value: "",
    description: "",
    api_url_pattern: "",
    api_method: "",
  });
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");
  const [pageNameErr, setPageNameErr] = useState("");
  const [elErrs, setElErrs] = useState<{
    name?: string;
    locator_value?: string;
    api_url_pattern?: string;
  }>({});

  // 就地编辑：非空表示改名/编辑，空表示新建
  const [editPage, setEditPage] = useState<ElementPageItem | null>(null);
  const [editEl, setEditEl] = useState<ElementItem | null>(null);
  const menu = useContextMenu();

  useEffect(() => {
    setPageId(null);
  }, [activeProject]);

  const filtered = useMemo(() => {
    if (!elements) return [];
    if (!keyword.trim()) return elements;
    const kw = keyword.toLowerCase();
    return elements.filter(
      (e) =>
        e.name.toLowerCase().includes(kw) ||
        e.locator_value.toLowerCase().includes(kw)
    );
  }, [elements, keyword]);

  const bulk = useBulkSelection(filtered, JSON.stringify([activeProject, activePage, keyword]));
  const pageBulk = useBulkSelection(pages ?? [], JSON.stringify([activeProject]));

  /** 打开页面弹窗：传 page 为改名，不传为新建 */
  function openPageModal(page?: ElementPageItem) {
    setErr("");
    setPageNameErr("");
    setEditPage(page ?? null);
    setPageName(page?.name ?? "");
    setPageModal(true);
  }

  /** 打开元素弹窗：传 el 为编辑，不传为新建 */
  function openElModal(el?: ElementItem) {
    setErr("");
    setElErrs({});
    setEditEl(el ?? null);
    setForm({
      name: el?.name ?? "",
      element_kind: el?.element_kind ?? "element",
      locator_type: el?.locator_type ?? "xpath",
      locator_value: el?.locator_value ?? "",
      description: el?.description ?? "",
      api_url_pattern: el?.api_match?.url_pattern ?? "",
      api_method: el?.api_match?.method ?? "",
    });
    setElModal(true);
  }

  async function handleSavePage() {
    if (!activeProject) return;
    if (!pageName.trim()) {
      setPageNameErr("请输入页面名称");
      return;
    }
    setSaving(true);
    setErr("");
    try {
      if (editPage) {
        await updateElementPage(activeProject, editPage.id, pageName.trim());
      } else {
        await createElementPage({ project_id: activeProject, name: pageName.trim() });
      }
      setPageModal(false);
      setPageName("");
      setEditPage(null);
    } catch (e) {
      setErr(apiErrorMessage(e, (editPage ? "重命名失败" : "创建失败")));
    } finally {
      setSaving(false);
    }
  }

  async function handleDeletePage(p: ElementPageItem) {
    if (!activeProject) return;
    if (!confirm(`删除页面「${p.name}」及其所有元素?`)) return;
    await deleteElementPage(activeProject, p.id);
    if (activePage === p.id) setPageId(null);
  }

  async function handleSaveElement() {
    if (!activePage) return;
    const isApi = form.element_kind === "api";
    const e: { name?: string; locator_value?: string; api_url_pattern?: string } = {};
    if (!form.name.trim()) e.name = "请输入元素名称";
    if (isApi) {
      // 接口类型：匹配 URL 必填；定位表达式不校验
      if (!form.api_url_pattern.trim()) e.api_url_pattern = "请输入接口 URL 匹配";
    } else {
      if (!form.locator_value.trim()) e.locator_value = "请输入定位表达式";
    }
    setElErrs(e);
    if (Object.keys(e).length) return;
    setSaving(true);
    setErr("");

    // 接口类型只存匹配条件（api_match）；提取规则改到用例步骤里配，这里不再存。
    const apiFields = isApi
      ? {
          element_kind: "api",
          locator_type: form.locator_type,
          locator_value: "",
          api_match: { url_pattern: form.api_url_pattern.trim(), method: form.api_method },
          api_extractors: null,
        }
      : {
          element_kind: "element",
          locator_type: form.locator_type,
          locator_value: form.locator_value.trim(),
          api_match: null,
          api_extractors: null,
        };
    try {
      if (editEl) {
        await updateElement(activePage, editEl.id, {
          name: form.name.trim(),
          description: form.description.trim() || null,
          ...apiFields,
        });
      } else {
        await createElement({
          page_id: activePage,
          name: form.name.trim(),
          description: form.description.trim() || undefined,
          ...apiFields,
        });
      }
      setElModal(false);
      setEditEl(null);
      setForm({
        name: "",
        element_kind: "element",
        locator_type: "xpath",
        locator_value: "",
        description: "",
        api_url_pattern: "",
        api_method: "",
      });
    } catch (e) {
      setErr(apiErrorMessage(e, (editEl ? "保存失败" : "创建失败")));
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteElement(r: ElementItem) {
    if (!activePage) return;
    if (!confirm(`删除元素「${r.name}」?`)) return;
    await deleteElement(activePage, r.id);
  }

  const columns: Column<ElementItem>[] = [
    {
      key: "name",
      title: "元素名称",
      width: "22%",
      render: (r) => <span className="font-medium text-foreground">{r.name}</span>,
    },
    {
      key: "locator_type",
      title: "类型/定位",
      width: "16%",
      render: (r) =>
        r.element_kind === "api" ? (
          <span className="inline-flex rounded border border-success/30 bg-success/10 px-2 py-0.5 text-small font-medium text-success">
            接口 {r.api_match?.method || "任意"}
          </span>
        ) : (
          /* 定位方式 = 参数化 tag,indigo(accent)在此正当存活 */
          <span className="inline-flex rounded border border-border bg-accent/10 px-2 py-0.5 text-small font-medium text-foreground">
            {r.locator_type}
          </span>
        ),
    },
    {
      key: "locator_value",
      title: "定位表达式 / 接口匹配",
      render: (r) => (
        <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-small text-muted-foreground">
          {r.element_kind === "api" ? r.api_match?.url_pattern || "—" : r.locator_value}
        </code>
      ),
    },
    {
      key: "description",
      title: "说明",
      width: "18%",
      render: (r) => <span className="text-muted-foreground">{r.description || "—"}</span>,
    },
    {
      key: "actions",
      title: "",
      width: "88px",
      render: (r) => (
        <div className="flex items-center gap-1">
          <button
            onClick={() => openElModal(r)}
            className="rounded p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            aria-label={`编辑元素 ${r.name}`}
            title="编辑元素"
          >
            <Pencil className="h-4 w-4" />
          </button>
          <button
            onClick={() => handleDeleteElement(r)}
            className="rounded p-1 text-faint-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
            aria-label={`删除元素 ${r.name}`}
            title="删除元素"
          >
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / 设计"
        title="元素管理"
        description="按「页面 → 元素」维护 UI 定位器,改版只需改这里。树与列表右键可就地增删改"
        actions={
          <>
            <SearchInput
              placeholder="搜索元素名称或表达式"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
            />
            <Button
              variant="default"
              onClick={() => openPageModal()}
              disabled={!activeProject}
            >
              <Plus className="h-4 w-4" /> 新建页面
            </Button>
            <Button onClick={() => openElModal()} disabled={!activePage}>
              <Plus className="h-4 w-4" /> 新建元素
            </Button>
          </>
        }
      />

      {projects && projects.length === 0 ? (
        <NoProjectGuide feature="元素管理" />
      ) : (
      <>
      <div className="mb-2 flex items-center gap-3 text-small">
        <span className="text-muted-foreground">项目</span>
        <Select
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

      <div className="flex flex-col gap-4 lg:grid lg:grid-cols-[260px_1fr] lg:gap-6">
        {/* 左侧页面树:<lg Select;lg+ Card 树 */}
        <div>
          {/* <lg Select */}
          <Select
            className="w-full lg:hidden"
            value={String(activePage ?? "")}
            onChange={(e) => setPageId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="" disabled>
              选择页面…
            </option>
            {(pages ?? []).map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} · {p.element_count}
              </option>
            ))}
          </Select>

          {/* lg+ 树 */}
          <Card className="overflow-hidden">
            <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-4 py-2.5">
              <FolderTree className="h-4 w-4 text-faint-foreground" />
              <span className="text-small font-medium text-foreground">页面</span>
              <span className="ml-auto tnum text-caption text-faint-foreground">
                {pages?.length ?? 0}
              </span>
            </div>
            <BulkToolbar selection={pageBulk} actions={[{ label: "删除页面", danger: true, confirm: "删除所选页面及其所有元素？此操作不可撤销。", run: async (p) => {
              if (!activeProject) throw new Error("请先选择项目");
              await deleteElementPage(activeProject, p.id); if (activePage === p.id) setPageId(null);
            } }]} />
            <div
              role="tree"
              aria-label="页面树"
              className="max-h-[600px] overflow-y-auto p-2"
              onContextMenu={menu.open([
                {
                  label: "新建页面",
                  icon: <Plus className="h-3.5 w-3.5" />,
                  onSelect: () => openPageModal(),
                },
              ])}
            >
              {pagesLoading ? (
                <div className="py-8 text-center text-small text-faint-foreground">加载中…</div>
              ) : !pages || pages.length === 0 ? (
                <div className="py-8 text-center text-small text-faint-foreground">暂无页面</div>
              ) : (
                pages.map((p) => (
                  <div
                    key={p.id}
                    role="treeitem"
                    aria-selected={activePage === p.id}
                    tabIndex={0}
                    className={`group mb-px flex cursor-pointer items-center gap-2 rounded-md px-3 py-2 text-small transition-colors ${
                      activePage === p.id
                        ? "bg-muted font-medium text-foreground"
                        : "text-muted-foreground hover:bg-muted/60"
                    }`}
                    onClick={() => setPageId(p.id)}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter" || ev.key === " ") {
                        ev.preventDefault();
                        setPageId(p.id);
                      }
                    }}
                    onContextMenu={(ev) => {
                      setPageId(p.id);
                      menu.open([
                        {
                          label: "新建元素",
                          icon: <Plus className="h-3.5 w-3.5" />,
                          onSelect: () => openElModal(),
                        },
                        {
                          label: "新建页面",
                          icon: <FolderTree className="h-3.5 w-3.5" />,
                          onSelect: () => openPageModal(),
                        },
                        {
                          label: "重命名",
                          icon: <Pencil className="h-3.5 w-3.5" />,
                          separatorBefore: true,
                          onSelect: () => openPageModal(p),
                        },
                        {
                          label: "删除页面",
                          icon: <Trash2 className="h-3.5 w-3.5" />,
                          destructive: true,
                          onSelect: () => handleDeletePage(p),
                        },
                      ])(ev);
                    }}
                  >
                    <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}><BulkCheckbox checked={pageBulk.selected.has(p.id)} onChange={() => pageBulk.toggle(p.id)} label={"选择" + p.name} disabled={pageBulk.busy} /></span>
                    <FileCode2 className="h-4 w-4 shrink-0 text-faint-foreground" />
                    <span className="flex-1 truncate">{p.name}</span>
                    <span className="tnum text-caption text-faint-foreground">{p.element_count}</span>
                    <button
                      onClick={(ev) => {
                        ev.stopPropagation();
                        handleDeletePage(p);
                      }}
                      className="text-faint-foreground opacity-0 transition-opacity hover:text-destructive group-hover:opacity-100"
                      aria-label="删除页面"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>
          </Card>
        </div>

        {/* 右侧元素列表 */}
        <div>
          <BulkToolbar selection={bulk} actions={[{ label: "批量删除", danger: true, confirm: "删除所选元素？引用限制由服务端校验。", run: (r) => {
            if (!activePage) return Promise.reject(new Error("请先选择页面"));
            return deleteElement(activePage, r.id);
          } }]} />
          {isLoading ? (
            <div className="py-16 text-center text-body text-muted-foreground">加载中…</div>
          ) : !activePage ? (
            <EmptyState title="请先在左侧新建并选择一个页面" />
          ) : filtered.length === 0 ? (
            <EmptyState
              title={keyword ? "没有匹配的元素" : "该页面下暂无元素,点击右上角新建"}
            />
          ) : (
            <Table
              selection={bulk}
              columns={columns}
              data={filtered}
              onRowContextMenu={(r, ev) =>
                menu.open([
                  {
                    label: "编辑",
                    icon: <Pencil className="h-3.5 w-3.5" />,
                    onSelect: () => openElModal(r),
                  },
                  {
                    label: "删除",
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    destructive: true,
                    separatorBefore: true,
                    onSelect: () => handleDeleteElement(r),
                  },
                ])(ev)
              }
            />
          )}
        </div>
      </div>
      </>
      )}

      {/* 新建 / 重命名页面弹窗 */}
      <Modal
        open={pageModal}
        onClose={() => setPageModal(false)}
        title={editPage ? "重命名页面" : "新建页面"}
        footer={
          <>
            <Button variant="default" onClick={() => setPageModal(false)}>
              取消
            </Button>
            <Button onClick={handleSavePage} disabled={saving || !pageName.trim()}>
              {saving ? "保存中…" : editPage ? "保存" : "创建"}
            </Button>
          </>
        }
      >
        {err && (
          <div className="mb-3 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
            {err}
          </div>
        )}
        <Field label="页面名称" required error={pageNameErr}>
          <Input
            className="w-full"
            value={pageName}
            error={!!pageNameErr}
            onChange={(e) => {
              setPageName(e.target.value);
              if (pageNameErr) setPageNameErr("");
            }}
            placeholder="如:登录页、商品详情页"
            autoFocus
          />
        </Field>
      </Modal>

      {/* 新建 / 编辑元素弹窗 */}
      <Modal
        open={elModal}
        onClose={() => setElModal(false)}
        title={editEl ? "编辑元素" : "新建元素"}
        footer={
          <>
            <Button variant="default" onClick={() => setElModal(false)}>
              取消
            </Button>
            <Button
              onClick={handleSaveElement}
              disabled={
                saving ||
                !form.name.trim() ||
                (form.element_kind === "element"
                  ? !form.locator_value.trim()
                  : !form.api_url_pattern.trim())
              }
            >
              {saving ? "保存中…" : editEl ? "保存" : "创建"}
            </Button>
          </>
        }
      >
        {err && (
          <div className="mb-3 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
            {err}
          </div>
        )}
        <div className="space-y-4">
          <Field label="元素名称" required error={elErrs.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!elErrs.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (elErrs.name) setElErrs((p) => ({ ...p, name: undefined }));
              }}
              placeholder="如:用户名输入框"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">类型</label>
            <Select
              className="w-full"
              value={form.element_kind}
              onChange={(e) => {
                setForm({ ...form, element_kind: e.target.value });
                setElErrs({});
              }}
            >
              <option value="element">元素（页面定位器）</option>
              <option value="api">接口（抓取返回数据）</option>
            </Select>
          </div>
          {form.element_kind === "element" ? (
            <>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">定位方式</label>
            <Select
              className="w-full"
              value={form.locator_type}
              onChange={(e) => setForm({ ...form, locator_type: e.target.value })}
            >
              {LOCATOR_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <div className="mb-1.5 flex items-center justify-between">
              <label className="flex items-center gap-1 text-small text-muted-foreground">
                定位表达式<span className="text-destructive">*</span>
              </label>
              <BuiltinsButton projectId={activeProject} label="变量/函数" />
            </div>
            <Input
              className="w-full font-mono text-small"
              value={form.locator_value}
              error={!!elErrs.locator_value}
              onChange={(e) => {
                setForm({ ...form, locator_value: e.target.value });
                if (elErrs.locator_value) setElErrs((p) => ({ ...p, locator_value: undefined }));
              }}
              placeholder={
                form.locator_type === "xpath"
                  ? '//input[@id="username"]'
                  : form.locator_type === "css"
                  ? "#username"
                  : "定位值"
              }
            />
            {elErrs.locator_value && (
              <p role="alert" className="mt-1 text-caption text-destructive">
                {elErrs.locator_value}
              </p>
            )}
            <p className="mt-1.5 text-caption text-faint-foreground">
              可以写 <code className="font-mono">{"${字段名}"}</code> 引用项目变量、
              <code className="font-mono">{"${$函数名}"}</code> 调用内置函数，执行时在服务端替换。
              例如 <code className="font-mono">{'//tr[@data-id="${uid}"]'}</code>。
              名字写错时该步骤直接判失败，不会拿字面量去找元素。
            </p>
          </div>
            </>
          ) : (
            <div data-surface="panel" className="space-y-4 rounded-lg border border-border p-4">
              <p className="text-caption text-faint-foreground">
                接口类型：执行时抓取页面发出的匹配请求。提取返回字段的规则在用例「抓取接口」步骤里配。
              </p>
              <Field label="接口 URL 匹配" required error={elErrs.api_url_pattern}>
                <Input
                  className="w-full font-mono text-small"
                  value={form.api_url_pattern}
                  error={!!elErrs.api_url_pattern}
                  onChange={(e) => {
                    setForm({ ...form, api_url_pattern: e.target.value });
                    if (elErrs.api_url_pattern)
                      setElErrs((p) => ({ ...p, api_url_pattern: undefined }));
                  }}
                  placeholder="如：**/api/v1/search* 或 /api/v1/search（子串）"
                />
              </Field>
              <div>
                <label className="mb-1.5 block text-small text-muted-foreground">请求方法</label>
                <Select
                  className="w-full"
                  value={form.api_method}
                  onChange={(e) => setForm({ ...form, api_method: e.target.value })}
                >
                  <option value="">任意方法</option>
                  <option value="GET">GET</option>
                  <option value="POST">POST</option>
                  <option value="PUT">PUT</option>
                  <option value="DELETE">DELETE</option>
                  <option value="PATCH">PATCH</option>
                </Select>
              </div>
              <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-caption text-faint-foreground">
                这里只配「抓哪个接口」。要抽哪些返回字段，到用例的「抓取接口」步骤里配提取规则。
              </p>
            </div>
          )}
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">说明(可选)</label>
            <Input
              className="w-full"
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="元素用途说明"
            />
          </div>
        </div>
      </Modal>

      <ContextMenu state={menu.state} onClose={menu.close} />
    </div>
  );
}
