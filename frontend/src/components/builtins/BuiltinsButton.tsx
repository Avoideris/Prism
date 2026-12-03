"use client";

import { useState } from "react";
import { FunctionSquare } from "lucide-react";
import { Modal } from "@/components/ui";
import { BuiltinsPanel } from "./BuiltinsPanel";

/**
 * 「fx 变量/函数」按钮：点开一个装着 {@link BuiltinsPanel} 的弹窗。
 *
 * 挂在所有能填参数的地方（接口的 Headers / Params / 表单字段、元素的定位表达式），
 * 让"我能写什么"就在手边，而不是逼人翻文档。常驻的那份清单在「测试数据 → 内置函数」页。
 */
export function BuiltinsButton({
  projectId,
  className,
  label = "fx",
  onPick,
}: {
  projectId: number | null;
  className?: string;
  label?: string;
  /** 传了才有「插入」入口；选中后自动关弹窗（不关的话用户还得再点一次空白处）。 */
  onPick?: (usage: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        title="可用的变量与内置函数"
        className={
          className ??
          "inline-flex h-7 shrink-0 items-center gap-1 rounded-sm px-2 text-small text-muted-foreground transition-colors hover:bg-primary/8 hover:text-primary"
        }
      >
        <FunctionSquare className="h-3.5 w-3.5" />
        {label}
      </button>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="变量与内置函数"
        width="max-w-2xl"
        fill
      >
        <BuiltinsPanel
          projectId={projectId}
          fill
          onPick={
            onPick &&
            ((usage) => {
              onPick(usage);
              setOpen(false);
            })
          }
        />
      </Modal>
    </>
  );
}
