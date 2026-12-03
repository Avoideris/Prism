"use client";

import { useState } from "react";
import { useBulkSelection, BulkToolbar } from "@/components/ui/BulkActions";
import { Plus, Trash2, Pencil, Building2 } from "lucide-react";
import {
  PageHeader,
  Button,
  Input,
  Field,
  Textarea,
  Modal,
  Table,
  EmptyState,
  ErrorBanner,
  type Column,
} from "@/components/ui";
import {
  useDepartments,
  createDepartment,
  updateDepartment,
  deleteDepartment,
  type SysDepartment,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { error as toastError, success } from "@/lib/toast";
import { useAuth, hasPerm } from "@/lib/auth";

/** 部门管理页 —— 对接后端 `/system/departments` CRUD。
 *
 *  列表登录即可读（用户/项目表单要拿它做下拉），写操作与后端一致地卡在 `user:manage`：
 *  按钮直接按权限不渲染，省得点下去才吃 403。
 *  字段只有 name / description / sort_order —— 表里没有 code 列，别按角色那套加。
 */
export default function DepartmentsPage() {
  const { user } = useAuth();
  const canManage = hasPerm(user, "user:manage");
  const { data: departments, isLoading } = useDepartments();
  const bulk = useBulkSelection<SysDepartment>(canManage && !isLoading ? departments ?? [] : [], "system-departments");

  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<SysDepartment | null>(null);
  // sort_order 在表单里按字符串存（原生 input 的值就是字符串），提交时再转数字。
  const [form, setForm] = useState({ name: "", description: "", sort_order: "0" });
  const [errs, setErrs] = useState<{ name?: string }>({});
  // 保存失败提示：后端把「部门名已存在」放在 message 里，显示出来而不是静默 return。
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // 删除确认：弹窗要说清后端行为（不级联删人/项目，只把归属置为 NULL）
  const [pendingDelete, setPendingDelete] = useState<SysDepartment | null>(null);
  const [deleting, setDeleting] = useState(false);

  function openCreate() {
    setEditing(null);
    setErrs({});
    setSubmitError(null);
    setForm({ name: "", description: "", sort_order: "0" });
    setOpen(true);
  }

  function openEdit(d: SysDepartment) {
    setEditing(d);
    setErrs({});
    setSubmitError(null);
    setForm({
      name: d.name,
      description: d.description ?? "",
      sort_order: String(d.sort_order ?? 0),
    });
    setOpen(true);
  }

  async function handleSubmit() {
    setSubmitError(null);
    if (!form.name.trim()) {
      setErrs({ name: "请输入部门名称" });
      return;
    }
    setErrs({});
    setSaving(true);
    // 排序留空按 0（后端默认也是 0）；非数字一律归 0，别把 NaN 发出去。
    const parsed = form.sort_order.trim() === "" ? 0 : Number(form.sort_order);
    const payload = {
      name: form.name.trim(),
      description: form.description,
      sort_order: Number.isFinite(parsed) ? parsed : 0,
    };
    try {
      if (editing) {
        await updateDepartment(editing.id, payload);
        success("部门已更新");
      } else {
        await createDepartment(payload);
        success("部门已创建");
      }
      setOpen(false);
    } catch (e) {
      setSubmitError(apiErrorMessage(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  }

  async function confirmDelete() {
    if (!pendingDelete) return;
    setDeleting(true);
    try {
      await deleteDepartment(pendingDelete.id);
      success(`已删除部门「${pendingDelete.name}」`);
      setPendingDelete(null);
    } catch (e) {
      toastError(apiErrorMessage(e, "删除失败"));
    } finally {
      setDeleting(false);
    }
  }

  const columns: Column<SysDepartment>[] = [
    {
      key: "name",
      title: "部门名称",
      render: (d) => (
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-muted text-foreground">
            <Building2 className="h-4 w-4" />
          </div>
          <span className="font-medium text-foreground">{d.name}</span>
        </div>
      ),
    },
    { key: "description", title: "描述", render: (d) => d.description || "—" },
    {
      key: "sort_order",
      title: "排序",
      width: "90px",
      render: (d) => (
        <span className="tnum text-body text-muted-foreground">{d.sort_order}</span>
      ),
    },
    // 无写权限就不渲染操作列：按钮点下去只会吃 403。
    ...(canManage
      ? ([
          {
            key: "actions",
            title: "操作",
            width: "120px",
            render: (d: SysDepartment) => (
              <div className="flex gap-1">
                <Button size="sm" variant="ghost" onClick={() => openEdit(d)}>
                  <Pencil className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setPendingDelete(d)}>
                  <Trash2 className="h-3.5 w-3.5 text-destructive" />
                </Button>
              </div>
            ),
          },
        ] as Column<SysDepartment>[])
      : []),
  ];

  return (
    <div className="space-y-8">
      <PageHeader
        eyebrow="04 / 系统"
        title="部门管理"
        description="维护组织部门；用户与项目按部门归属，未分配的即公共可见"
        actions={
          canManage ? (
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" /> 新建部门
            </Button>
          ) : undefined
        }
      />

      {canManage && <BulkToolbar selection={bulk} actions={[{
        label: "批量删除", danger: true,
        confirm: (rows) => `确定删除所选 ${rows.length} 个部门？所属用户和项目的部门归属将置为 NULL（未分配/公共可见），不会删除用户和项目本身；此操作无法撤销。`,
        run: (row) => deleteDepartment(row.id),
      }]} />}

      {isLoading ? (
        <div className="py-16 text-center text-small text-muted-foreground">加载中…</div>
      ) : !departments || departments.length === 0 ? (
        <EmptyState
          title="还没有部门"
          action={
            canManage ? (
              <Button onClick={openCreate}>
                <Plus className="h-4 w-4" /> 新建部门
              </Button>
            ) : undefined
          }
        />
      ) : (
        <Table columns={columns} data={departments} selection={canManage ? bulk : undefined} />
      )}

      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={editing ? "编辑部门" : "新建部门"}
        footer={
          <>
            <Button variant="default" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button onClick={handleSubmit} disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          {submitError && <ErrorBanner>{submitError}</ErrorBanner>}
          <Field label="部门名称" required error={errs.name}>
            <Input
              className="w-full"
              value={form.name}
              error={!!errs.name}
              onChange={(e) => {
                setForm({ ...form, name: e.target.value });
                if (errs.name) setErrs({});
              }}
              placeholder="如：支付测试组"
            />
          </Field>
          <Field label="排序">
            <Input
              className="w-full"
              type="number"
              value={form.sort_order}
              onChange={(e) => setForm({ ...form, sort_order: e.target.value })}
              placeholder="数字越小越靠前"
            />
          </Field>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
            <Textarea
              className="w-full"
              rows={2}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="部门职责说明（可选）"
            />
          </div>
        </div>
      </Modal>

      {/* 删除确认：把后端真实语义写清楚，别只说「确定删除吗」 */}
      <Modal
        open={!!pendingDelete}
        onClose={() => !deleting && setPendingDelete(null)}
        title="删除部门"
        footer={
          <>
            <Button
              variant="default"
              onClick={() => setPendingDelete(null)}
              disabled={deleting}
            >
              取消
            </Button>
            <Button variant="danger" onClick={confirmDelete} disabled={deleting}>
              {deleting ? "删除中…" : "确认删除"}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <p className="text-small text-foreground">
            即将删除部门
            <span className="font-semibold">「{pendingDelete?.name}」</span>。
          </p>
          <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-muted-foreground">
            该部门下的用户与项目会被置为未分配（公共可见），
            <span className="text-foreground">不会删除用户或项目本身</span>。
          </p>
        </div>
      </Modal>
    </div>
  );
}
