"use client";

import { Trash2, Plus, FileCode, Database } from "lucide-react";
import { Button, Input, Select, Card } from "@/components/ui";
import { useTestScripts, useDBConnections } from "@/lib/hooks";
import { CodeEditor } from "./CodeEditor";
import type { CaseDraft, Dependency } from "./types";

/**
 * 后置处理（Teardown）—— 与前置条件对称，核心场景=清理数据库脏数据。
 *
 * - 语言 = sql：post_script 视为清理 SQL，按 post_db_conn_id 连目标库执行
 *   （后端按分号拆条逐条执行）。展示「清理目标库」选择 + SQL 编辑器。
 * - 语言 = python / javascript：与前置同，复用脚本沙箱；可引入脚本模板、维护依赖。
 * - 后置于用例执行结束（通过/失败均触发）后运行，其结果不改变用例主状态。
 */
export function PostconditionTab({
  draft,
  onChange,
  projectId,
}: {
  draft: CaseDraft;
  onChange: (patch: Partial<CaseDraft>) => void;
  projectId: number;
}) {
  const { data: scripts } = useTestScripts(projectId);
  const { data: dbConns } = useDBConnections(projectId);

  const isSql = draft.post_language === "sql";

  /** 引入脚本模板：复制 content 进 post_script，从此与模板脱钩。 */
  function importScript(content: string, name: string) {
    if (draft.post_script.trim() && !confirm(`将覆盖当前后置代码，确认引入「${name}」？`)) {
      return;
    }
    onChange({ post_script: content });
  }

  function updateDep(index: number, patch: Partial<Dependency>) {
    onChange({
      post_dependencies: draft.post_dependencies.map((d, i) =>
        i === index ? { ...d, ...patch } : d,
      ),
    });
  }

  return (
    <div className="flex gap-5">
      {/* 主区 */}
      <div className="flex-1 space-y-4">
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground">后置类型</span>
            <Select
              className="w-40"
              value={draft.post_language}
              onChange={(e) => onChange({ post_language: e.target.value })}
            >
              <option value="python">Python 脚本</option>
              <option value="javascript">JavaScript 脚本</option>
              <option value="sql">数据库清理 SQL</option>
            </Select>
          </div>

          {isSql && (
            <div className="flex items-center gap-2">
              <Database className="h-4 w-4 text-muted-foreground" />
              <Select
                className="w-56"
                value={String(draft.post_db_conn_id ?? "")}
                onChange={(e) =>
                  onChange({
                    post_db_conn_id: e.target.value ? Number(e.target.value) : null,
                  })
                }
              >
                <option value="">未选择清理目标库</option>
                {(dbConns ?? []).map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}（{c.dialect}）
                  </option>
                ))}
              </Select>
            </div>
          )}
        </div>

        {/* SQL 模式：用 SQL 高亮；脚本模式：按语言高亮。共用 CodeEditor。 */}
        <CodeEditor
          value={draft.post_script}
          onChange={(post_script) => onChange({ post_script })}
          language={isSql ? "sql" : draft.post_language === "python" ? "python" : "javascript"}
          height="360px"
        />

        {isSql ? (
          <p className="text-small text-faint-foreground">
            按 <code className="font-mono">;</code> 分隔多条清理语句，后端逐条执行并提交。
            例：<code className="font-mono">DELETE FROM t_order WHERE created_by='test'; DELETE FROM t_session WHERE env='qa'</code>。
            <span className="text-warning"> 后置于用例结束（通过/失败均触发）后运行，清理失败不改变用例主状态。</span>
          </p>
        ) : (
          <p className="text-small text-faint-foreground">
            可用 <code className="font-mono">set_var("名称", 值)</code> 写入变量，
            或读写 <code className="font-mono">variables</code> 字典。
            <span className="text-warning"> 后置于用例结束（通过/失败均触发）后运行，脚本失败不改变用例主状态。</span>
          </p>
        )}

        {!isSql && draft.post_language === "javascript" && (
          <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
            JS 后置脚本可保存，但执行引擎暂不支持，运行时会跳过。
          </p>
        )}
      </div>

      {/* 右侧栏：脚本模式才显示脚本列表 + 依赖（SQL 模式不需要）。 */}
      {!isSql && (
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
                    post_dependencies: [...draft.post_dependencies, { name: "", version: "" }],
                  })
                }
              >
                <Plus className="h-3.5 w-3.5" />
              </Button>
            </div>

            {draft.post_dependencies.length === 0 ? (
              <p className="text-small text-faint-foreground">暂无依赖</p>
            ) : (
              <div className="space-y-1.5">
                {draft.post_dependencies.map((d, i) => (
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
                          post_dependencies: draft.post_dependencies.filter((_, j) => j !== i),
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
      )}
    </div>
  );
}
