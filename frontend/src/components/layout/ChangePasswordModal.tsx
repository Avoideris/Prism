"use client";

import { useState } from "react";
import { Button, ErrorBanner, Field, Input, Modal } from "@/components/ui";
import { apiErrorMessage } from "@/lib/api";
import { changePassword, useAuth } from "@/lib/auth";
import { success } from "@/lib/toast";

/**
 * 修改密码 —— 只作用于当前登录账号自己，必须提供原密码。
 *
 * 与「系统管理 / 用户管理」里管理员改别人密码是两条路：那条要 user:manage 权限；
 * 这条谁都能改自己，但拿不出原密码就改不了。
 * 改完主动登出，清理本地会话并要求用新密码重新登录。
 */
export function ChangePasswordModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { logout } = useAuth();
  const [oldPassword, setOldPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  // 字段级错误：直接喂给 Field 的 error，错在哪一栏就标在哪一栏。
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function reset() {
    setOldPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setErrors({});
    setFormError(null);
    setBusy(false);
  }

  function close() {
    reset();
    onClose();
  }

  async function submit() {
    // 前端只检查"两次新密码是否一致"—— 这是纯 UI 的事，后端根本看不到"确认密码"这个字段。
    // 原密码对不对、新密码合不合规，一概由后端判定后把人话回传，前端不复述规则。
    const next: Record<string, string> = {};
    if (!oldPassword) next.oldPassword = "请输入原密码";
    if (!newPassword) next.newPassword = "请输入新密码";
    if (newPassword && confirmPassword !== newPassword) {
      next.confirmPassword = "两次输入的新密码不一致";
    }
    setErrors(next);
    setFormError(null);
    if (Object.keys(next).length > 0) return;

    setBusy(true);
    try {
      await changePassword(oldPassword, newPassword);
    } catch (e) {
      const msg = apiErrorMessage(e, "修改密码失败");
      // 后端点名"原密码错误"就标在原密码那一栏，比笼统一条横幅好定位。
      if (msg.includes("原密码")) {
        setErrors({ oldPassword: msg });
      } else {
        setFormError(msg);
      }
      setBusy(false);
      return;
    }
    success("密码已修改，请用新密码重新登录。");
    logout();
  }

  return (
    <Modal
      open={open}
      onClose={close}
      title="修改密码"
      width="max-w-md"
      footer={
        <>
          <Button variant="default" onClick={close} disabled={busy}>
            取消
          </Button>
          <Button onClick={submit} disabled={busy}>
            {busy ? "提交中…" : "确认修改"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {formError && <ErrorBanner>{formError}</ErrorBanner>}
        <Field label="原密码" required error={errors.oldPassword}>
          <Input
            className="w-full"
            type="password"
            autoComplete="current-password"
            error={!!errors.oldPassword}
            value={oldPassword}
            onChange={(e) => setOldPassword(e.target.value)}
            placeholder="当前登录密码"
          />
        </Field>
        <Field label="新密码" required error={errors.newPassword}>
          <Input
            className="w-full"
            type="password"
            autoComplete="new-password"
            error={!!errors.newPassword}
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            placeholder="至少 6 位"
          />
        </Field>
        <Field label="确认新密码" required error={errors.confirmPassword}>
          <Input
            className="w-full"
            type="password"
            autoComplete="new-password"
            error={!!errors.confirmPassword}
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            placeholder="再输一遍新密码"
          />
        </Field>
      </div>
    </Modal>
  );
}
