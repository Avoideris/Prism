"use client";
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";

import { useState } from "react";
import { Plus, Trash2, FileCode, Loader2, Play } from "lucide-react";
import { Button, Modal, Input, Select, Card, EmptyState } from "@/components/ui";
import {
  useTestScripts,
  createTestScript,
  updateTestScript,
  deleteTestScript,
  debugTestScript,
  type ScriptDebugResult,
  type TestScriptItem,
} from "@/lib/hooks";
import { apiErrorMessage } from "@/lib/api";
import { CodeEditor } from "./CodeEditor";
import { ScriptDebugPanel } from "./ScriptDebugPanel";
import { JsSandboxNote } from "./JsSandboxNote";

function depsToString(deps: string | null): string {
  // 后端 dependencies 存 JSON 数组字符串（如 '["requests","pytest"]'），编辑态转成逗号分隔易读。
  if (!deps) return "";
  try {
    const arr = JSON.parse(deps);
    if (Array.isArray(arr)) return arr.join(", ");
  } catch {
    // 非 JSON 就当原始字符串回显
  }
  return deps;
}

function stringToDeps(s: string): string | null {
  const trimmed = s.trim();
  if (!trimmed) return null;
  // 逗号分隔 → JSON 数组字符串
  const arr = trimmed
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
  return JSON.stringify(arr);
}

/** 脚本库管理 Modal：新建/编辑/删除前置脚本模板（TestScript）。

 * 从用例管理页打开；PreconditionTab 的「脚本列表」只读引用由此维护的数据。
 * 引入到用例（复制 content 进 pre_script）仍在 PreconditionTab 内完成，本组件只管库 CRUD。
 * 编辑态带「调试」：把编辑器里的当前内容送去 `/design/scripts/debug` 跑一遍（不落库），
 * 沙箱是执行期同一份实现，所以调试通了能代表正式跑也通。
 */
export function ScriptLibraryModal({
  open,
  onClose,
  projectId,
}: {
  open: boolean;
  onClose: () => void;
  projectId: number | null;
}) {
  const { data: scripts, isLoading } = useTestScripts(projectId);
  const bulk = useBulkSelection(open ? scripts ?? [] : [], JSON.stringify([projectId, open]));
  const [editing, setEditing] = useState<TestScriptItem | "new" | null>(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    name: "",
    language: "python",
    content: "",
    dependencies: "",
  });
  const [debugging, setDebugging] = useState(false);
  const [debugResult, setDebugResult] = useState<ScriptDebugResult | null>(null);
  /** CRUD 的失败出口：留在弹窗里，不用 alert（关掉就没了下文，也读不到后端原话）。 */
  const [err, setErr] = useState("");
  /** 上次调试跑的到底是哪一版内容：用它判断面板里的结果是不是已经过期。 */
  const [debugSig, setDebugSig] = useState("");

  // 签名用 JSON.stringify，不挑分隔符：拼串就得找一个"正文里不会出现"的字符，
  // 而原来挑的是裸 NUL —— 那个字节让 git 把整个文件判成二进制（diff 只剩一句
  // Binary files differ，grep 也跳过它），改动从此没法评审。
  const sig = JSON.stringify([form.language, form.content]);

  function startNew() {
    setEditing("new");
    setForm({ name: "", language: "python", content: "", dependencies: "" });
    setDebugResult(null);
    setErr("");
  }

  function startEdit(s: TestScriptItem) {
    setEditing(s);
    setForm({
      name: s.name,
      language: s.language,
      content: s.content,
      dependencies: depsToString(s.dependencies),
    });
    // 换脚本必须清结果：上一个脚本的诊断留在新脚本下面，是最容易照着改错东西的地方。
    setDebugResult(null);
    setErr("");
  }

  async function handleDebug() {
    if (!form.content.trim()) return;
    setDebugging(true);
    try {
      const res = await debugTestScript({
        language: form.language,
        content: form.content,
        project_id: projectId,
      });
      setDebugResult(res);
      setDebugSig(sig);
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
      setDebugSig(sig);
    } finally {
      setDebugging(false);
    }
  }

  async function handleSave() {
    if (!projectId || !form.name.trim()) return;
    setSaving(true);
    setErr("");
    try {
      const payload = {
        name: form.name.trim(),
        language: form.language,
        content: form.content,
        dependencies: stringToDeps(form.dependencies) ?? undefined,
      };
      if (editing === "new") {
        await createTestScript({ project_id: projectId, ...payload });
      } else if (editing) {
        await updateTestScript(editing.id, payload);
      }
      setEditing(null);
    } catch (e) {
      // 这里原来是 `alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"))`：
      // 拦截器 reject 的是**后端响应体**（普通对象，不是 Error），所以永远走 "未知错误"
      // 那一支——重名、字段超长这类后端说得清楚的原因全被吃掉。且 alert 关掉就没了下文，
      // 本仓的约定是留在页面上的提示。
      setErr(apiErrorMessage(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(s: TestScriptItem) {
    if (!confirm(`删除脚本模板「${s.name}」？已引入到用例的副本不受影响。`)) return;
    setErr("");
    try {
      await deleteTestScript(s.id);
    } catch (e) {
      setErr(apiErrorMessage(e, `删除「${s.name}」失败`));
    }
  }

  return (
    <Modal
      open={open}
      onClose={() => {
        setEditing(null);
        setDebugResult(null);
        setErr("");
        onClose();
      }}
      // 编辑态里有代码编辑器 + 调试面板（变量名/值/print 输出都是等宽字体的长串），
      // max-w-lg 的 512px 下每行都在折。
      width="max-w-3xl"
      title={editing ? (editing === "new" ? "新建脚本模板" : "编辑脚本模板") : "前置脚本库"}
      footer={
        editing ? (
          <>
            <Button
              variant="default"
              onClick={() => {
                setEditing(null);
                setDebugResult(null);
                // 「取消」也要清错误条：改成常驻提示后，保存失败那句话会跟着退回列表页，
                // 变成"我只是看看列表，它却说脚本不存在"。alert 时代不存在这个问题——
                // 它自己就没了下文，这是换成常驻提示带来的新账。
                setErr("");
              }}
            >
              取消
            </Button>
            <Button onClick={handleSave} disabled={saving || !form.name.trim()}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </>
        ) : (
          <Button onClick={startNew} disabled={!projectId}>
            <Plus className="h-4 w-4" /> 新建脚本
          </Button>
        )
      }
    >
      {!editing && <BulkToolbar selection={bulk} actions={[{ label: "批量删除", danger: true, confirm: "删除所选脚本模板？已引入到用例的副本不受影响。", run: (s) => deleteTestScript(s.id) }]} />}
      {err && (
        <p
          data-script-lib-error
          className="mb-3 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive"
        >
          {err}
        </p>
      )}
      {!projectId ? (
        <p className="py-6 text-center text-small text-muted-foreground">请先选择项目</p>
      ) : editing ? (
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">脚本名称</label>
            <Input
              className="w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="如：登录前置准备"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">语言</label>
              <Select
                className="w-full"
                value={form.language}
                onChange={(e) => setForm({ ...form, language: e.target.value })}
              >
                <option value="python">Python</option>
                <option value="javascript">JavaScript</option>
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">依赖（逗号分隔）</label>
              <Input
                className="w-full"
                value={form.dependencies}
                onChange={(e) => setForm({ ...form, dependencies: e.target.value })}
                placeholder="requests, pytest"
              />
            </div>
          </div>
          <div>
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <label className="text-small text-muted-foreground">脚本内容</label>
              {/* 调试跑的是编辑器里的当前内容，不是库里存的那份——所以"存了才能试"这一步不需要 */}
              <Button
                size="sm"
                variant="default"
                data-script-debug
                onClick={handleDebug}
                disabled={debugging || !form.content.trim()}
                title="在执行期同一个沙箱里跑一遍：不落库、不写变量表、不产生执行记录"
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
              value={form.content}
              onChange={(content) => setForm({ ...form, content })}
              language={form.language === "python" ? "python" : "javascript"}
              height="320px"
            />
          </div>
          {debugResult && <ScriptDebugPanel result={debugResult} stale={debugSig !== sig} language={form.language} />}
          {form.language !== "python" && <JsSandboxNote kind="前置" />}
        </div>
      ) : isLoading ? (
        <div className="flex items-center justify-center py-10 text-muted-foreground">
          <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中…
        </div>
      ) : !scripts || scripts.length === 0 ? (
        <EmptyState title="暂无脚本模板，点击「新建脚本」创建" />
      ) : (
        <div className="space-y-1.5">
          {scripts.map((s) => (
            <Card key={s.id} className="flex items-center justify-between gap-2 p-3">
              <div className="flex min-w-0 items-center gap-2">
                <BulkCheckbox checked={bulk.selected.has(s.id)} onChange={() => bulk.toggle(s.id)} label={"选择" + s.name} disabled={bulk.busy} />
                <FileCode className="h-4 w-4 shrink-0 text-muted-foreground" />
                <button
                  onClick={() => startEdit(s)}
                  className="truncate text-small font-medium text-foreground transition-colors hover:text-primary"
                  title={s.name}
                >
                  {s.name}
                </button>
                <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-caption text-faint-foreground">
                  {s.language === "python" ? "Py" : "JS"}
                </span>
              </div>
              <div className="flex shrink-0 gap-1">
                <Button size="sm" variant="ghost" onClick={() => startEdit(s)}>
                  编辑
                </Button>
                <button
                  onClick={() => handleDelete(s)}
                  className="text-faint-foreground transition-colors hover:text-destructive"
                  aria-label="删除"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </Card>
          ))}
          <p className="pt-1 text-small text-faint-foreground">
            共 {scripts.length} 个脚本模板。引入到用例时复制内容，此后编辑模板不影响已引入的用例。
          </p>
        </div>
      )}
    </Modal>
  );
}
