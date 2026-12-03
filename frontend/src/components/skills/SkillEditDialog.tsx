"use client";

/**
 * 编辑技能弹框：改名 / 改描述 / 导出格式覆盖（三态）。只动库里元数据，
 * 不碰已安装的技能文件。skill 为 null = 关闭。
 */
import { useEffect, useState } from "react";
import { CheckCircle2, Loader2 } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import { renameSkill, EXPORT_FORMAT_OPTIONS, type SkillItem } from "@/lib/hooks";
import { success, error as toastError } from "@/lib/toast";

export function SkillEditDialog({
  skill,
  onClose,
}: {
  skill: SkillItem | null;
  onClose: () => void;
}) {
  const [editForm, setEditForm] = useState({ name: "", description: "" });
  // 导出覆盖的三态编辑：undefined = 没动过；null = 清除覆盖跟随全局；数组 = 覆盖清单。
  const [editOverride, setEditOverride] = useState<string[] | null | undefined>(undefined);
  // 打开弹框时该技能的覆盖状态，用于区分"恢复默认"按钮可用性
  const [editOverrideInitial, setEditOverrideInitial] = useState<string[] | null>(null);
  const [savingEdit, setSavingEdit] = useState(false);

  // 打开弹框时按目标技能回显
  useEffect(() => {
    if (skill) {
      setEditForm({ name: skill.name, description: skill.description ?? "" });
      setEditOverride(undefined);
      setEditOverrideInitial(skill.export_override ?? null);
    }
  }, [skill]);

  async function handleSave() {
    if (!skill) return;
    if (!editForm.name.trim()) {
      toastError("技能名不能为空");
      return;
    }
    setSavingEdit(true);
    try {
      const res = await renameSkill(skill.id, {
        name: editForm.name.trim(),
        description: editForm.description.trim(),
        // 三态：undefined = 用户没碰这块（不传字段）；null = 清除覆盖跟随全局；
        // 数组 = 覆盖清单（[] = 明确禁用导出）。PATCH 端点分别处理这三种。
        ...(editOverride === undefined
          ? {}
          : editOverride === null
            ? { clear_export_override: true }
            : { export_override: editOverride }),
      });
      onClose();
      // 后端 message 在改名时带"旧引用需改用新名称"的提醒，原样展示
      success(res.message);
    } catch (e) {
      toastError("保存失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSavingEdit(false);
    }
  }

  const followingDefault = editOverride === null || editOverride === undefined;

  return (
    <Modal
      open={skill != null}
      onClose={onClose}
      title="编辑技能"
      width="max-w-md"
      footer={
        <>
          <Button variant="default" onClick={onClose} disabled={savingEdit}>
            取消
          </Button>
          <Button onClick={handleSave} disabled={savingEdit || !editForm.name.trim()}>
            {savingEdit ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" /> 保存中…
              </>
            ) : (
              <CheckCircle2 className="h-4 w-4" />
            )}
            保存
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">技能名称</label>
          <Input
            className="w-full"
            value={editForm.name}
            onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
            placeholder="技能名（聊天里用 @名称 引用）"
          />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">描述</label>
          <Input
            className="w-full"
            value={editForm.description}
            onChange={(e) => setEditForm({ ...editForm, description: e.target.value })}
            placeholder="技能用途说明"
          />
        </div>
        <div>
          <label className="mb-1.5 block text-small text-muted-foreground">
            导出格式（覆盖全局默认）
          </label>
          <div className="grid grid-cols-2 gap-2">
            {EXPORT_FORMAT_OPTIONS.map((opt) => {
              const checked = followingDefault
                ? (skill?.export_formats ?? []).includes(opt.value)
                : Array.isArray(editOverride)
                  ? editOverride.includes(opt.value)
                  : false;
              return (
                <label
                  key={opt.value}
                  className={
                    "flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 text-small transition-colors " +
                    (checked && !followingDefault
                      ? "border-accent bg-accent/10 text-foreground"
                      : "border-border text-muted-foreground hover:bg-muted/60")
                  }
                >
                  <input
                    type="checkbox"
                    disabled={followingDefault}
                    checked={checked}
                    onChange={() => {
                      const base = Array.isArray(editOverride)
                        ? editOverride
                        : Array.isArray(editOverrideInitial)
                          ? editOverrideInitial
                          : [];
                      setEditOverride(
                        checked ? base.filter((x) => x !== opt.value) : [...base, opt.value]
                      );
                    }}
                    className="accent-foreground"
                  />
                  {opt.label}
                </label>
              );
            })}
          </div>
          <div className="mt-2 flex items-center justify-between">
            <p className="text-caption text-faint-foreground">
              {followingDefault
                ? "当前：跟随全局默认（在上方「默认导出格式」卡片里配置）"
                : editOverride !== null && editOverride !== undefined && editOverride.length
                  ? `将覆盖为：${editOverride.join("、")}`
                  : "将禁用该技能的回复导出"}
            </p>
            {editOverride !== undefined && (
              <Button
                variant="default"
                onClick={() => setEditOverride(undefined)}
                className="h-7 px-2 text-caption"
              >
                撤销更改
              </Button>
            )}
          </div>
        </div>
        <p className="text-caption text-faint-foreground">
          只修改名称、描述与导出配置，不改动已安装的技能文件。改名后，聊天里对旧名称的引用需要重新选择。
        </p>
      </div>
    </Modal>
  );
}
