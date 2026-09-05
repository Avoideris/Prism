"use client";

import { useState } from "react";
import {
  Plus,
  Trash2,
  Pencil,
  ChevronUp,
  ChevronDown,
  IndentIncrease,
  IndentDecrease,
  Eye,
  EyeOff,
} from "lucide-react";
import {
  PageHeader,
  Button,
  Input,
  Modal,
  Select,
  Switch,
  EmptyState,
} from "@/components/ui";
import {
  useMenus,
  createMenu,
  updateMenu,
  deleteMenu,
  moveMenu,
  type MenuNode,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { PAGE_REGISTRY, derivePageKey } from "@/config/registry";
import { LUCIDE_ICONS, IconByName } from "@/config/icons";
import { ALL_PERMISSIONS } from "@/config/permissions";

interface MenuForm {
  parent_id: number | null;
  title: string;
  path: string;
  page_key: string;
  icon: string;
  sort_order: number;
  required_permission: string;
  is_visible: boolean;
}

const EMPTY_FORM: MenuForm = {
  parent_id: null,
  title: "",
  path: "",
  page_key: "",
  icon: "",
  sort_order: 0,
  required_permission: "",
  is_visible: true,
};

export default function MenusPage() {
  const { data: tree, isLoading } = useMenus();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<MenuNode | null>(null);
  const [form, setForm] = useState<MenuForm>(EMPTY_FORM);
  const [err, setErr] = useState("");

  /** 顶层组（无 page_key 或有 children）作为 parent 候选。 */
  const parentOptions = (tree ?? []).filter(
    (m) => !m.page_key || (m.children && m.children.length > 0)
  );

  /** 把「自己有子菜单的组」挂到别的顶层组下 → 它的子菜单沦为第三层。
   *  侧边栏的 NavChild 不递归渲染 children，只渲染两层，所以第三层会直接看不见。
   *  后端允许这么存，故不拦，只在表单里明示后果。 */
  const willBuryChildren =
    !!editing && !!form.parent_id && (editing.children?.length ?? 0) > 0;

  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setErr("");
    setOpen(true);
  }

  function openEdit(m: MenuNode) {
    setEditing(m);
    setErr("");
    setForm({
      parent_id: m.parent_id,
      title: m.title,
      path: m.path ?? "",
      page_key: m.page_key ?? "",
      icon: m.icon ?? "",
      sort_order: m.sort_order,
      required_permission: m.required_permission ?? "",
      is_visible: m.is_visible,
    });
    setOpen(true);
  }

  function set<K extends keyof MenuForm>(key: K, value: MenuForm[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  /** 新建时 path 改变 → 若 page_key 为空则自动派生（命中注册表才填）。 */
  function onPathChange(v: string) {
    setForm((f) => {
      const next = { ...f, path: v };
      if (!f.page_key) {
        const derived = derivePageKey(v);
        if (derived) next.page_key = derived;
      }
      return next;
    });
  }

  async function handleSubmit() {
    if (!form.title.trim()) return;
    setErr("");
    // 分组（无 children/有 parent 候选意图）：page_key 允许空 → 视为组
    const payload = {
      parent_id: form.parent_id,
      title: form.title.trim(),
      path: form.path.trim() || undefined,
      page_key: form.page_key || undefined,
      icon: form.icon || undefined,
      sort_order: form.sort_order,
      required_permission: form.required_permission || undefined,
      is_visible: form.is_visible,
    };
    // 改父菜单后端会做防环校验（设为自身/自身后代都返回 400），错误要落到表单上，
    // 否则弹窗只是静静不关，用户不知道为什么没保存。
    try {
      if (editing) {
        await updateMenu(editing.id, payload);
      } else {
        await createMenu(payload);
      }
      setOpen(false);
    } catch (e) {
      setErr(apiErrorMessage(e, (editing ? "保存失败" : "创建失败")));
    }
  }

  const move = (id: number, dir: "up" | "down" | "to_child" | "to_root") =>
    moveMenu(id, dir);

  const remove = (id: number) => {
    if (window.confirm("确定删除该菜单？其子菜单将一并删除。")) deleteMenu(id);
  };

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="03 / 系统"
        title="菜单管理"
        description="维护左侧导航结构：层级、顺序、可见性、权限要求"
        actions={
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" /> 新建菜单
          </Button>
        }
      />

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !tree || tree.length === 0 ? (
        <EmptyState
          title="还没有菜单"
          action={
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建菜单
            </Button>
          }
        />
      ) : (
        <div className="space-y-1 rounded-lg border border-border bg-card">
          {tree.map((m, i) => (
            <MenuRow
              key={m.id}
              node={m}
              depth={0}
              index={i}
              siblingCount={tree.length}
              onEdit={openEdit}
              onMove={move}
              onDelete={remove}
            />
          ))}
        </div>
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑菜单" : "新建菜单"}
        width="max-w-2xl"
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmit}>保存</Button>
          </>
        }
      >
        <div className="space-y-4">
          {err && (
            <div className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
              {err}
            </div>
          )}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">标题</label>
              <Input
                className="w-full"
                value={form.title}
                onChange={(e) => set("title", e.target.value)}
                placeholder="如：项目管理"
              />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">
                路由 path（叶子必填，分组可空）
              </label>
              <Input
                className="w-full"
                value={form.path}
                onChange={(e) => onPathChange(e.target.value)}
                placeholder="/project/list"
              />
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">
                页面组件 page_key（叶子）
              </label>
              <Select
                className="w-full"
                value={form.page_key}
                onChange={(e) => set("page_key", e.target.value)}
              >
                <option value="">—— 分组（无页面）——</option>
                {PAGE_REGISTRY.map((r) => (
                  <option key={r.key} value={r.key}>
                    {r.label}（{r.key}）
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">
                父菜单（顶层组）
              </label>
              <Select
                className="w-full"
                value={form.parent_id ?? ""}
                onChange={(e) => set("parent_id", e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">—— 顶层 ——</option>
                {parentOptions
                  .filter((p) => p.id !== editing?.id)
                  .map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.title}
                    </option>
                  ))}
              </Select>
              {willBuryChildren && (
                <p className="mt-1.5 text-caption text-warning">
                  该菜单下有 {editing?.children?.length} 个子菜单；挂到其他顶层组后它们会变成第三层，
                  而侧边栏只渲染两层，这些子菜单将不再显示。
                </p>
              )}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">同级排序</label>
              <Input
                type="number"
                className="w-full tnum"
                value={form.sort_order}
                onChange={(e) => set("sort_order", Number(e.target.value))}
              />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">
                所需权限（空 = 所有人可见）
              </label>
              <Select
                className="w-full"
                value={form.required_permission}
                onChange={(e) => set("required_permission", e.target.value)}
              >
                <option value="">—— 无限制 ——</option>
                {ALL_PERMISSIONS.map((p) => (
                  <option key={p.key} value={p.key}>
                    {p.label}（{p.key}）
                  </option>
                ))}
              </Select>
            </div>
          </div>

          <div>
            <label className="mb-3 block text-small text-muted-foreground">图标</label>
            <div className="grid max-h-40 grid-cols-7 gap-2 overflow-y-auto rounded-lg border border-border p-3 sm:grid-cols-10">
              <button
                type="button"
                onClick={() => set("icon", "")}
                className={
                  !form.icon
                    ? "flex h-9 w-9 items-center justify-center rounded-md border border-primary bg-primary text-primary-foreground"
                    : "flex h-9 w-9 items-center justify-center rounded-md border border-border text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                }
                title="无图标"
              >
                <span className="text-caption">∅</span>
              </button>
              {LUCIDE_ICONS.map((it) => (
                <button
                  key={it.name}
                  type="button"
                  onClick={() => set("icon", it.name)}
                  className={
                    form.icon === it.name
                      ? "flex h-9 w-9 items-center justify-center rounded-md border border-primary bg-primary text-primary-foreground"
                      : "flex h-9 w-9 items-center justify-center rounded-md border border-border text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                  }
                  title={it.label}
                >
                  <it.Icon className="h-4 w-4" />
                </button>
              ))}
            </div>
          </div>

          <div className="flex items-center justify-between gap-4">
            <span className="text-small text-foreground">用户侧栏可见（关闭仅管理员树可见，便于临时隐藏）</span>
            <Switch
              label="用户侧栏可见"
              checked={form.is_visible}
              onChange={(v) => set("is_visible", v)}
            />
          </div>
        </div>
      </Modal>
    </div>
  );
}

/** 一个移动按钮。始终渲染（不满足条件时置灰而非隐藏）——按钮数恒定，
 *  同一动作在任何层级的横向位置都不漂，才能形成肌肉记忆。 */
function MoveButton({
  icon: Icon,
  title,
  disabled,
  onClick,
}: {
  icon: typeof ChevronUp;
  title: string;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      size="sm"
      variant="ghost"
      disabled={disabled}
      onClick={onClick}
      title={title}
      aria-label={title}
    >
      <Icon className="h-3.5 w-3.5" />
    </Button>
  );
}

/** 递归渲染一行菜单。
 *
 *  移动按钮的设计约束（2026-08-07 修）：
 *  1. **四个动作各有辨识度的图标**。原先用 ChevronUp / ChevronsUp 表示「上移」与
 *     「提为顶层」，两个箭头几乎一样，点错就动了树结构。改用缩进语义图标：
 *     IndentIncrease = 降为上一项的子级，IndentDecrease = 提升为顶层。
 *  2. **边界置灰而非静默无效**。后端 up/down/to_child 在越界时是 no-op，
 *     UI 若照常可点，用户点了没反应会以为坏了。此处按 index/siblingCount/depth 预判。
 *  3. **按钮数量恒定**。原先 depth>0 才渲染后两个按钮，导致顶层行 4 个、子行 6 个，
 *     同一个「上移」横向位置在不同层级差出 72px。现在一律渲染四个。
 *  4. 「降为子级」在顶层同样可用（后端支持把顶层菜单挂到前一个顶层菜单下），
 *     原先 depth>0 才显示，等于把这条路径在 UI 上藏死了。
 */
function MenuRow({
  node,
  depth,
  index,
  siblingCount,
  onEdit,
  onMove,
  onDelete,
}: {
  node: MenuNode;
  depth: number;
  index: number;
  siblingCount: number;
  onEdit: (m: MenuNode) => void;
  onMove: (id: number, dir: "up" | "down" | "to_child" | "to_root") => void;
  onDelete: (id: number) => void;
}) {
  const isFirst = index === 0;
  const isLast = index === siblingCount - 1;

  return (
    <>
      <div
        className="flex items-center gap-2 border-b border-border px-4 py-2.5 last:border-b-0 hover:bg-muted/40"
        style={{ paddingLeft: `${1.25 + depth * 1.5}rem` }}
      >
        <span className="shrink-0">
          <IconByName name={node.icon} className="h-4 w-4 text-muted-foreground" />
        </span>
        <span className="min-w-[7rem] shrink-0 font-medium text-foreground">{node.title}</span>
        {node.path && (
          <code className="rounded bg-muted px-1.5 py-0.5 text-caption text-muted-foreground">
            {node.path}
          </code>
        )}
        {node.required_permission && (
          <span className="rounded-md border border-border px-1.5 py-0.5 text-caption text-muted-foreground tnum">
            {node.required_permission}
          </span>
        )}
        {node.is_visible ? (
          <Eye className="h-3.5 w-3.5 text-muted-foreground" />
        ) : (
          <EyeOff className="h-3.5 w-3.5 text-faint-foreground" />
        )}
        <div className="ml-auto flex shrink-0 items-center gap-0.5">
          <MoveButton
            icon={ChevronUp}
            title={isFirst ? "已是同级第一项" : "上移（与上一个同级项交换）"}
            disabled={isFirst}
            onClick={() => onMove(node.id, "up")}
          />
          <MoveButton
            icon={ChevronDown}
            title={isLast ? "已是同级最后一项" : "下移（与下一个同级项交换）"}
            disabled={isLast}
            onClick={() => onMove(node.id, "down")}
          />
          <MoveButton
            icon={IndentIncrease}
            title={isFirst ? "没有上一个同级项，无法降级" : "降级：成为上一个同级项的子菜单"}
            disabled={isFirst}
            onClick={() => onMove(node.id, "to_child")}
          />
          <MoveButton
            icon={IndentDecrease}
            title={depth === 0 ? "已是顶层菜单" : "升级：提为顶层菜单"}
            disabled={depth === 0}
            onClick={() => onMove(node.id, "to_root")}
          />
          {/* 移动组与编辑/删除组之间加分隔，避免误点破坏性操作 */}
          <span className="mx-1 h-4 w-px bg-border" />
          <Button size="sm" variant="ghost" onClick={() => onEdit(node)} title="编辑">
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => onDelete(node.id)} title="删除">
            <Trash2 className="h-3.5 w-3.5 text-destructive" />
          </Button>
        </div>
      </div>
      {node.children?.map((c, i) => (
        <MenuRow
          key={c.id}
          node={c}
          depth={depth + 1}
          index={i}
          siblingCount={node.children!.length}
          onEdit={onEdit}
          onMove={onMove}
          onDelete={onDelete}
        />
      ))}
    </>
  );
}
