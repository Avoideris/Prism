"use client";

import { useEffect, useMemo, useState } from "react";
import { FileCode2, Plus, Trash2, FolderTree, Pencil } from "lucide-react";
import {
  Button,
  Card,
  Column,
  ContextMenu,
  EmptyState,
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
    locator_type: "xpath",
    locator_value: "",
    description: "",
  });
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState("");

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

  /** 打开页面弹窗：传 page 为改名，不传为新建 */
  function openPageModal(page?: ElementPageItem) {
    setErr("");
    setEditPage(page ?? null);
    setPageName(page?.name ?? "");
    setPageModal(true);
  }

  /** 打开元素弹窗：传 el 为编辑，不传为新建 */
  function openElModal(el?: ElementItem) {
    setErr("");
    setEditEl(el ?? null);
    setForm({
      name: el?.name ?? "",
      locator_type: el?.locator_type ?? "xpath",
      locator_value: el?.locator_value ?? "",
      description: el?.description ?? "",
    });
    setElModal(true);
  }

  async function handleSavePage() {
    if (!activeProject || !pageName.trim()) return;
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
    if (!activePage || !form.name.trim() || !form.locator_value.trim()) return;
    setSaving(true);
    setErr("");
    try {
      const payload = {
        name: form.name.trim(),
        locator_type: form.locator_type,
        locator_value: form.locator_value.trim(),
        description: form.description.trim() || undefined,
      };
      if (editEl) {
        // 编辑时显式传 null，否则清空说明会被 JSON 丢弃、旧值残留
        await updateElement(activePage, editEl.id, {
          name: form.name.trim(),
          locator_type: form.locator_type,
          locator_value: form.locator_value.trim(),
          description: form.description.trim() || null,
        });
      } else {
        await createElement({ page_id: activePage, ...payload });
      }
      setElModal(false);
      setEditEl(null);
      setForm({ name: "", locator_type: "xpath", locator_value: "", description: "" });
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
      title: "定位方式",
      width: "12%",
      render: (r) => (
        /* 定位方式 = 参数化 tag,indigo(accent)在此正当存活 */
        <span className="inline-flex rounded border border-border bg-accent/10 px-2 py-0.5 text-small font-medium text-accent">
          {r.locator_type}
        </span>
      ),
    },
    {
      key: "locator_value",
      title: "定位表达式",
      render: (r) => (
        <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-small text-muted-foreground">
          {r.locator_value}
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

      <div className="mb-2 flex items-center gap-3 text-small">
        <span className="text-muted-foreground">项目</span>
        <Select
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
          <Card className="hidden overflow-hidden lg:block">
            <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-4 py-2.5">
              <FolderTree className="h-4 w-4 text-faint-foreground" />
              <span className="text-small font-medium text-foreground">页面</span>
              <span className="ml-auto tnum text-caption text-faint-foreground">
                {pages?.length ?? 0}
              </span>
            </div>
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
        <label className="mb-1.5 block text-small text-muted-foreground">页面名称</label>
        <Input
          className="w-full"
          value={pageName}
          onChange={(e) => setPageName(e.target.value)}
          placeholder="如:登录页、商品详情页"
          autoFocus
        />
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
            <Button onClick={handleSaveElement} disabled={saving || !form.name.trim() || !form.locator_value.trim()}>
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
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">元素名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如:用户名输入框"
            />
          </div>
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
              <label className="block text-small text-muted-foreground">定位表达式</label>
              <BuiltinsButton projectId={activeProject} label="变量/函数" />
            </div>
            <Input
              className="w-full font-mono text-small"
              value={form.locator_value}
              onChange={(e) => setForm({ ...form, locator_value: e.target.value })}
              placeholder={
                form.locator_type === "xpath"
                  ? '//input[@id="username"]'
                  : form.locator_type === "css"
                  ? "#username"
                  : "定位值"
              }
            />
            <p className="mt-1.5 text-caption text-faint-foreground">
              可以写 <code className="font-mono">{"${字段名}"}</code> 引用项目变量、
              <code className="font-mono">{"${$函数名}"}</code> 调用内置函数，执行时在服务端替换。
              例如 <code className="font-mono">{'//tr[@data-id="${uid}"]'}</code>。
              名字写错时该步骤直接判失败，不会拿字面量去找元素。
            </p>
          </div>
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
