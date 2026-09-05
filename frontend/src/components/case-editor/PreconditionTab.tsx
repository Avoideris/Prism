"use client";

import { useState } from "react";
import { Trash2, Plus, FileCode, Play, Loader2, Settings2 } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import {
  useTestScripts,
  useCases,
  debugTestScript,
  type ScriptDebugResult,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { CodeEditor } from "./CodeEditor";
import { JsSandboxNote } from "./JsSandboxNote";
import { ScriptDebugPanel } from "./ScriptDebugPanel";
import { ScriptLibraryModal } from "./ScriptLibraryModal";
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
  /** 脚本库维护（新增/编辑/删除）：就地开，不用离开正在编辑的用例。 */
  const [libOpen, setLibOpen] = useState(false);

  // 调试：与脚本库那个入口同一个端点、同一块面板。用例级前置此前只能"存了、跑一次执行、
  // 再去执行详情里翻"才知道脚本对不对——而脚本库里那份调试按钮救不了直接写在用例上的脚本。
  const [debugging, setDebugging] = useState(false);
  const [debugResult, setDebugResult] = useState<ScriptDebugResult | null>(null);
  /** 上次调试跑的是哪一版内容：用它判断面板里的结果是不是已经过期。 */
  const [debugSig, setDebugSig] = useState("");
  // 签名用 JSON.stringify，不挑分隔符：拼串就得找一个"正文里不会出现"的字符，
  // 而原来挑的是裸 NUL —— 那个字节让 git 把整个文件判成二进制（diff 只剩一句
  // Binary files differ，grep 也跳过它），改动从此没法评审。
  const sig = JSON.stringify([draft.pre_language, draft.pre_script]);

  // 排除自身，防止自引用死循环
  const refCandidates = (allCases ?? []).filter((c) => c.id !== draft.id);

  /** 引入脚本模板：复制 content 进 pre_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (draft.pre_script.trim() && !confirm(`将覆盖当前前置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ pre_script: content });
    // 换了内容就把旧诊断标过期（下面 sig 会自己变），但结果留着：见 ScriptDebugPanel 注释。
  }

  async function handleDebug() {
    if (!draft.pre_script.trim()) return;
    setDebugging(true);
    try {
      const res = await debugTestScript({
        language: draft.pre_language,
        content: draft.pre_script,
        project_id: projectId,
      });
      setDebugResult(res);
    } catch (e) {
      // 请求本身没成（沙箱都没跑起来）：也按结果面板显示，别弹一个 alert 就没了下文
      setDebugResult({
        ok: false,
        skipped: false,
        error: apiErrorMessage(e, "调试请求失败"),
        output: "",
        elapsed_ms: 0,
        available: [],
        set_vars: [],
      });
    } finally {
      setDebugSig(sig);
      setDebugging(false);
    }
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

        {draft.pre_language !== "python" && <JsSandboxNote kind="前置" />}

        <div>
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <label className="text-small text-muted-foreground">前置脚本</label>
            {/* 调试跑的是编辑器里的当前内容，不是库里存的那份——所以"先保存再调试"这一步不需要。
                只跑这段脚本：上面的「引用用例」是执行期另一条路，调试不会去跑那个用例。 */}
            <Button
              size="sm"
              variant="default"
              data-precondition-debug
              onClick={handleDebug}
              disabled={debugging || !draft.pre_script.trim()}
              title="在执行期同一个沙箱里跑一遍这段脚本：不落库、不写变量表、不产生执行记录，也不会执行「引用用例」"
            >
              {debugging ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> 调试中…
                </>
              ) : (
                <>
                  <Play className="h-3.5 w-3.5" /> 调试
                </>
              )}
            </Button>
          </div>

          <CodeEditor
            value={draft.pre_script}
            onChange={(pre_script) => onChange({ pre_script })}
            language={draft.pre_language === "python" ? "python" : "javascript"}
            height="360px"
          />
        </div>

        {debugResult && (
          <ScriptDebugPanel
            result={debugResult}
            stale={debugSig !== sig}
            language={draft.pre_language}
          />
        )}

        <p className="text-small text-faint-foreground">
          可用 <code className="font-mono">set_var(&quot;名称&quot;, 值)</code> 写入变量，
          或读写 <code className="font-mono">variables</code> 字典。
          {draft.pre_ref_case_id != null && "「引用用例」由执行引擎单独跑，不在调试范围内。"}
        </p>
      </div>

      {/* 右侧栏 */}
      <div className="w-72 shrink-0 space-y-4">
        {/* 脚本列表 */}
        <Card className="p-3">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-small font-medium text-foreground">
              <FileCode className="h-4 w-4" /> 脚本列表
            </span>
            {/* 维护入口跟接口编辑器那份同一个组件。以前只有用例**列表**页的工具栏能开脚本库，
                进到用例详情页就没入口了——而写前置脚本恰恰是在详情页做的事。 */}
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

      {libOpen ? (
        <ScriptLibraryModal open onClose={() => setLibOpen(false)} projectId={projectId} />
      ) : null}
    </div>
  );
}
