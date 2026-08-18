"use client";

import { useState } from "react";
import { Plus, Trash2, FileCode, Loader2 } from "lucide-react";
import { Button, Modal, Input, Select, Card, EmptyState } from "@/components/ui";
import {
  useTestScripts,
  createTestScript,
  updateTestScript,
  deleteTestScript,
  type TestScriptItem,
} from "@/lib/hooks";
import { CodeEditor } from "./CodeEditor";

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
  const [editing, setEditing] = useState<TestScriptItem | "new" | null>(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    name: "",
    language: "python",
    content: "",
    dependencies: "",
  });

  function startNew() {
    setEditing("new");
    setForm({ name: "", language: "python", content: "", dependencies: "" });
  }

  function startEdit(s: TestScriptItem) {
    setEditing(s);
    setForm({
      name: s.name,
      language: s.language,
      content: s.content,
      dependencies: depsToString(s.dependencies),
    });
  }

  async function handleSave() {
    if (!projectId || !form.name.trim()) return;
    setSaving(true);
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
      alert("保存失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(s: TestScriptItem) {
    if (!confirm(`删除脚本模板「${s.name}」？已引入到用例的副本不受影响。`)) return;
    try {
      await deleteTestScript(s.id);
    } catch {
      alert("删除失败");
    }
  }

  return (
    <Modal
      open={open}
      onClose={() => {
        setEditing(null);
        onClose();
      }}
      title={editing ? (editing === "new" ? "新建脚本模板" : "编辑脚本模板") : "前置脚本库"}
      footer={
        editing ? (
          <>
            <Button
              variant="default"
              onClick={() => setEditing(null)}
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
            <label className="mb-1.5 block text-small text-muted-foreground">脚本内容</label>
            <CodeEditor
              value={form.content}
              onChange={(content) => setForm({ ...form, content })}
              language={form.language === "python" ? "python" : "javascript"}
              height="320px"
            />
          </div>
          {form.language !== "python" && (
            <p className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-small text-warning">
              JS 脚本可保存，但执行引擎暂不支持，运行时会跳过。
            </p>
          )}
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
                <FileCode className="h-4 w-4 shrink-0 text-muted-foreground" />
                <button
                  onClick={() => startEdit(s)}
                  className="truncate text-small font-medium text-foreground transition-colors hover:text-accent"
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
