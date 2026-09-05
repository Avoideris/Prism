"use client";

import { Wand2 } from "lucide-react";
import { Button } from "@/components/ui";
import { BuiltinsButton } from "@/components/builtins/BuiltinsButton";
import { ApiParamsEditor } from "./ApiParamsEditor";
import type { BodyModel, BodyType } from "./model";

export { parseBody, serializeBody } from "./model";
export type { BodyModel, BodyType } from "./model";

const BODY_TYPES: { key: BodyType; label: string }[] = [
  { key: "none", label: "none" },
  { key: "form", label: "form" },
  { key: "json", label: "json" },
  { key: "raw", label: "raw" },
];

/** Body 编辑器：none/form/json/raw 四态切换。json/raw 用文本域 + 格式化，form 复用 KV 表。 */
export function ApiBodyEditor({
  value,
  onChange,
  projectId,
}: {
  value: BodyModel;
  onChange: (v: BodyModel) => void;
  /** 给得出来就在工具条上挂 fx 清单按钮（请求体里塞 ${字段名} 是参数化最常见的用法） */
  projectId?: number | null;
}) {
  function formatJson() {
    try {
      onChange({ ...value, content: JSON.stringify(JSON.parse(value.content), null, 2) });
    } catch {
      /* 用户正在编辑未完结 JSON，静默 */
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-small font-medium text-foreground">请求体</span>
        <div className="flex items-center gap-1">
          {projectId !== undefined && <BuiltinsButton projectId={projectId} label="变量/函数" />}
          {value.type === "json" && (
            <Button variant="ghost" size="sm" onClick={formatJson} title="格式化 JSON">
              <Wand2 className="h-3.5 w-3.5" /> 格式化
            </Button>
          )}
          <div className="flex overflow-hidden rounded-md border border-border">
            {BODY_TYPES.map((t) => (
              <button
                key={t.key}
                onClick={() => onChange({ ...value, type: t.key })}
                className={`px-3 py-1 text-caption transition-colors ${
                  value.type === t.key
                    ? "bg-muted text-foreground"
                    : "text-muted-foreground hover:bg-muted/60"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      {value.type === "none" && (
        <p className="text-small text-faint-foreground">该请求不发送请求体。</p>
      )}
      {value.type === "form" && (
        <ApiParamsEditor
          label="表单字段"
          value={value.form}
          onChange={(form) => onChange({ ...value, form })}
        />
      )}
      {(value.type === "json" || value.type === "raw") && (
        <textarea
          className={`h-40 w-full rounded-md border border-input bg-card p-2 font-mono text-small text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20 ${
            value.type === "json" ? "" : ""
          }`}
          value={value.content}
          onChange={(e) => onChange({ ...value, content: e.target.value })}
          spellCheck={false}
          placeholder={
            value.type === "json"
              ? '{\n  "key": "value"\n}'
              : "原始请求体文本"
          }
        />
      )}
    </div>
  );
}
