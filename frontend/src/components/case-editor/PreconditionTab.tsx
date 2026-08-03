"use client";

import { Trash2, Plus, FileCode } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import { useTestScripts, useCases } from "@/lib/hooks";
import { CodeEditor } from "./CodeEditor";
import type { CaseDraft, Dependency } from "./types";

export function PreconditionTab({
  draft,
  onChange,
  projectId,
}: {
  draft: CaseDraft;
  onChange: (patch: Partial<CaseDraft>) => void;
  projectId: number;
}) {
  const { data: scripts } = useTestScripts(projectId);
  const { data: allCases } = useCases(projectId);

  // 排除自身，防止自引用死循环
  const refCandidates = (allCases ?? []).filter((c) => c.id !== draft.id);

  /** 引入脚本模板：复制 content 进 pre_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (draft.pre_script.trim() && !confirm(`将覆盖当前前置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ pre_script: content });
  }

  function updateDep(index: number, patch: Partial<Dependency>) {
    onChange({
      pre_dependencies: draft.pre_dependencies.map((d, i) =>
        i === index ? { ...d, ...patch } : d
      ),
    });
  }

  return (
    <div className="flex gap-5">
      {/* 主区 */}
      <div className="flex-1 space-y-4">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">引用用例</span>
            <Select
              className="w-56"
              value={draft.pre_ref_case_id ?? ""}
              onChange={(e) =>
                onChange({
                  pre_ref_case_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">无</option>
              {refCandidates.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </Select>
          </div>

          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">语言</span>
            <Select
              className="w-32"
              value={draft.pre_language}
              onChange={(e) => onChange({ pre_language: e.target.value })}
            >
              <option value="python">Python</option>
              <option value="javascript">JavaScript</option>
            </Select>
          </div>
        </div>

        {draft.pre_language !== "python" && (
          <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
            JS 前置脚本可保存，但执行引擎暂不支持，运行时会跳过。
          </p>
        )}

        <CodeEditor
          value={draft.pre_script}
          onChange={(pre_script) => onChange({ pre_script })}
          language={draft.pre_language === "python" ? "python" : "javascript"}
          height="360px"
        />

        <p className="text-small text-faint-foreground">
          可用 <code className="font-mono">set_var("名称", 值)</code> 写入变量，
          或读写 <code className="font-mono">variables</code> 字典。
        </p>
      </div>

      {/* 右侧栏 */}
      <div className="w-72 shrink-0 space-y-4">
        {/* 脚本列表 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center gap-1.5 text-small font-medium text-foreground">
            <FileCode className="h-4 w-4" /> 脚本列表
          </div>
          {!scripts || scripts.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无脚本模板</p>
          ) : (
            <div className="space-y-1.5">
              {scripts.map((s) => (
                <div
                  key={s.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-border px-2 py-1.5"
                >
                  <span className="truncate text-small text-foreground" title={s.name}>
                    {s.name}
                  </span>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => importScript(s.content, s.name)}
                  >
                    引入
                  </Button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            引入即复制，此后修改不影响原脚本。
          </p>
        </Card>

        {/* 依赖管理 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-small font-medium text-foreground">依赖管理</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                onChange({
                  pre_dependencies: [...draft.pre_dependencies, { name: "", version: "" }],
                })
              }
            >
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>

          {draft.pre_dependencies.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无依赖</p>
          ) : (
            <div className="space-y-1.5">
              {draft.pre_dependencies.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <Input
                    className="flex-1"
                    placeholder="包名"
                    value={d.name}
                    onChange={(e) => updateDep(i, { name: e.target.value })}
                  />
                  <Input
                    className="w-20"
                    placeholder="版本"
                    value={d.version}
                    onChange={(e) => updateDep(i, { version: e.target.value })}
                  />
                  <button
                    onClick={() =>
                      onChange({
                        pre_dependencies: draft.pre_dependencies.filter((_, j) => j !== i),
                      })
                    }
                    className="text-faint-foreground transition-colors hover:text-destructive"
                    aria-label="删除"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
          <p className="mt-2 text-small text-faint-foreground">
            依赖当前仅作记录，执行时不会自动安装。
          </p>
        </Card>
      </div>
    </div>
  );
}
