"use client";

import { useState } from "react";
import { Trash2, Plus, FileCode, Settings2 } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import { useTestScripts } from "@/lib/hooks";
import { CodeEditor } from "@/components/case-editor/CodeEditor";
import { JsSandboxNote } from "@/components/case-editor/JsSandboxNote";
import { ScriptLibraryModal } from "@/components/case-editor/ScriptLibraryModal";
import type { Dependency, PreconditionModel } from "./model";

export { parsePrecondition, serializePrecondition } from "./model";
export type { Dependency, PreconditionModel } from "./model";

/** 接口前置条件编辑器 —— 语言 + 代码编辑器 + 脚本模板引入 + 依赖管理。
 *  比用例管理的 PreconditionTab 少一项「引用用例」，理由见 PreconditionModel 注释。 */
export function ApiPreconditionTab({
  value,
  onChange,
  projectId,
}: {
  value: PreconditionModel;
  onChange: (patch: Partial<PreconditionModel>) => void;
  projectId: number | null;
}) {
  const { data: scripts } = useTestScripts(projectId);
  /** 脚本库维护（新增/编辑/删除）——就地开，别让用户关掉接口编辑器去别的页面找。 */
  const [libOpen, setLibOpen] = useState(false);

  /** 引入脚本模板：复制 content 进 pre_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (value.pre_script.trim() && !confirm(`将覆盖当前前置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ pre_script: content });
  }

  function updateDep(index: number, patch: Partial<Dependency>) {
    onChange({
      pre_dependencies: value.pre_dependencies.map((d, i) =>
        i === index ? { ...d, ...patch } : d
      ),
    });
  }

  return (
    <div className="flex flex-col gap-5 lg:flex-row">
      {/* 主区 */}
      <div className="min-w-0 flex-1 space-y-4">
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-small text-muted-foreground">语言</span>
            <Select
              className="w-32"
              value={value.pre_language}
              onChange={(e) => onChange({ pre_language: e.target.value })}
            >
              <option value="python">Python</option>
              <option value="javascript">JavaScript</option>
            </Select>
          </div>
        </div>

        <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-small text-muted-foreground">
          该脚本在<span className="font-medium text-foreground">每次</span>本接口被用例步骤引用时、
          发起该步请求前执行；脚本内 <code className="font-mono">set_var</code> 写入的变量可被本步{" "}
          <code className="font-mono">{"${var}"}</code> 消费。
          需要「先跑另一个用例」请用用例管理的前置条件。
        </p>

        {value.pre_language !== "python" && <JsSandboxNote kind="前置" />}

        <CodeEditor
          value={value.pre_script}
          onChange={(pre_script) => onChange({ pre_script })}
          language={value.pre_language === "python" ? "python" : "javascript"}
          height="280px"
        />

        <p className="text-small text-faint-foreground">
          可用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code> 写入变量，
          或读写 <code className="font-mono">variables</code> 字典。
        </p>
      </div>

      {/* 右侧栏 */}
      <div className="w-full shrink-0 space-y-4 lg:w-64">
        {/* 脚本列表 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-small font-medium text-foreground">
              <FileCode className="h-4 w-4" /> 脚本列表
            </span>
            {/* 维护入口：新增/编辑/删除都在脚本库里做（跟用例管理那个按钮同一个组件，
                不另写一套 CRUD）。此前这张卡只有「引入」，模板只能去用例管理页维护，
                而那意味着先关掉这个接口编辑器——没保存的改动就没了。 */}
            <Button
              variant="ghost"
              size="sm"
              data-script-manage
              onClick={() => setLibOpen(true)}
              disabled={!projectId}
              title="维护脚本模板：新增 / 编辑 / 删除"
            >
              <Settings2 className="h-3.5 w-3.5" /> 管理
            </Button>
          </div>
          {!scripts || scripts.length === 0 ? (
            <p className="text-small text-faint-foreground">
              暂无脚本模板，点上方「管理」新建。
            </p>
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
                  pre_dependencies: [...value.pre_dependencies, { name: "", version: "" }],
                })
              }
            >
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>

          {value.pre_dependencies.length === 0 ? (
            <p className="text-small text-faint-foreground">暂无依赖</p>
          ) : (
            <div className="space-y-1.5">
              {value.pre_dependencies.map((d, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <Input
                    className="min-w-0 flex-1"
                    placeholder="包名"
                    value={d.name}
                    onChange={(e) => updateDep(i, { name: e.target.value })}
                  />
                  <Input
                    className="w-16 shrink-0"
                    placeholder="版本"
                    value={d.version}
                    onChange={(e) => updateDep(i, { version: e.target.value })}
                  />
                  <button
                    onClick={() =>
                      onChange({
                        pre_dependencies: value.pre_dependencies.filter((_, j) => j !== i),
                      })
                    }
                    className="shrink-0 text-faint-foreground transition-colors hover:text-destructive"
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

      {/* 套在接口编辑器（也是弹窗）里面：Modal 已 portal 到 body，Esc 只关最上面那层，
          所以关掉脚本库不会连带关掉接口编辑器、丢掉没保存的接口改动。 */}
      {libOpen ? (
        <ScriptLibraryModal open onClose={() => setLibOpen(false)} projectId={projectId} />
      ) : null}
    </div>
  );
}
