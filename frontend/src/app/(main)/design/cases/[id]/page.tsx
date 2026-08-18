"use client";

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, Loader2, Save } from "lucide-react";
import { Button, Card, Input, Select, Tabs } from "@/components/ui";
import { useCase, updateCase, useDBConnections } from "@/lib/hooks";
import {
  parseCase,
  serializeCase,
  type CaseDraft,
} from "@/components/case-editor/types";
import { PreconditionTab } from "@/components/case-editor/PreconditionTab";
import { PostconditionTab } from "@/components/case-editor/PostconditionTab";
import { ApiStepsTab } from "@/components/case-editor/ApiStepsTab";
import { UiStepsTab } from "@/components/case-editor/UiStepsTab";
import { CodeEditor } from "@/components/case-editor/CodeEditor";

export default function CaseDetailPage() {
  const params = useParams();
  const router = useRouter();
  const caseId = Number(params.id);

  const { data, error, isLoading } = useCase(Number.isFinite(caseId) ? caseId : null);

  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const { data: dbConns } = useDBConnections(draft?.project_id ?? null);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("steps");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");

  // 首次拿到数据时初始化草稿；后续 mutate 不覆盖用户正在编辑的内容
  useEffect(() => {
    if (data && !draft) setDraft(parseCase(data));
  }, [data, draft]);

  // 未保存时拦截关闭/刷新
  useEffect(() => {
    if (!dirty) return;
    function onBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  function patch(p: Partial<CaseDraft>) {
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
  }

  function changeCaseType(caseType: string) {
    if (!draft || caseType === draft.case_type) return;
    const hasSteps = draft.api_steps.length > 0 || draft.ui_steps.length > 0;
    if (hasSteps && !confirm("切换自动化类型会清空当前步骤，是否继续？")) return;
    patch({
      case_type: caseType,
      api_steps: [],
      ui_steps: [],
      script_source: "",
      method: "GET",
      url: caseType === "ui" ? draft.url : "",
      request: { headers: {}, params: {}, body: "" },
    });
    setTab("steps");
  }

  function goBack() {
    if (dirty && !confirm("有未保存的修改，确认离开？")) return;
    router.push("/design/cases");
  }

  async function handleSave() {
    if (!draft) return;
    setSaving(true);
    setSaveError("");
    try {
      const payload = serializeCase(draft);
      await updateCase(draft.id, payload);
      setDirty(false);
    } catch (e) {
      setSaveError((e as { detail?: string })?.detail ?? "保存失败，请重试");
    } finally {
      setSaving(false);
    }
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-20 text-muted-foreground">
        <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中...
      </div>
    );
  }

  if (error || !draft) {
    return (
      <Card className="p-10 text-center">
        <p className="text-body text-muted-foreground">用例不存在或加载失败</p>
        <div className="mt-4">
          <Button variant="default" onClick={() => router.push("/design/cases")}>
            返回列表
          </Button>
        </div>
      </Card>
    );
  }

  const tabs = [
    { key: "steps", label: draft.case_type === "api" ? "接口步骤" : "UI 步骤" },
    ...(draft.case_type === "ui" && draft.script_source
      ? [{ key: "recorded-script", label: "录制脚本" }]
      : []),
    { key: "precondition", label: "前置条件" },
    { key: "postcondition", label: "后置处理" },
  ];

  return (
    <div className="space-y-5">
      {/* 头部 */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <button
            onClick={goBack}
            className="text-muted-foreground transition-colors hover:text-foreground"
            aria-label="返回"
          >
            <ArrowLeft className="h-5 w-5" />
          </button>
          <Input
            className="w-72 text-body font-medium"
            value={draft.name}
            onChange={(e) => patch({ name: e.target.value })}
          />
          {dirty && <span className="text-small text-warning">未保存</span>}
        </div>
        <Button variant="primary" onClick={handleSave} disabled={saving}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          {saving ? "保存中..." : "保存"}
        </Button>
      </div>

      {saveError && (
        <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
          {saveError}
        </p>
      )}

      {/* 请求方法和 URL 属于步骤；这里仅保留用例类型与运行级设置。 */}
      <Card className="space-y-2 p-3">
        <div className="flex items-center gap-2">
          <Select
            className="w-32"
            value={draft.case_type}
            onChange={(e) => changeCaseType(e.target.value)}
          >
            <option value="api">接口自动化</option>
            <option value="ui">UI 自动化</option>
          </Select>
          <span className="text-small text-muted-foreground">
            {draft.case_type === "api" ? `${draft.api_steps.length} 个接口步骤` : `${draft.ui_steps.length} 个 UI 步骤`}
          </span>
        </div>

        {draft.case_type === "api" ? (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-small text-muted-foreground">数据库断言连接</span>
            <Select
              className="w-52"
              value={String(draft.db_conn_id ?? "")}
              onChange={(e) =>
                patch({
                  db_conn_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">不绑定</option>
              {dbConns?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}（{c.dialect}）
                </option>
              ))}
            </Select>
            <span className="truncate text-caption text-faint-foreground">仅供步骤中的数据库断言使用</span>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-small text-muted-foreground">起始地址</span>
            <Input
              className="flex-1 font-mono"
              placeholder="https://example.com/login 或 /login"
              value={draft.url}
              onChange={(e) => patch({ url: e.target.value })}
            />
          </div>
        )}
      </Card>

      {/* 页签 */}
      <Card className="p-4">
        <Tabs tabs={tabs} active={tab} onChange={setTab} />
        <div className="pt-5">
          {tab === "steps" && draft.case_type === "api" && (
            <ApiStepsTab
              value={draft.api_steps}
              onChange={(api_steps) => patch({ api_steps })}
              projectId={draft.project_id}
            />
          )}
          {tab === "steps" && draft.case_type === "ui" && (
            <UiStepsTab
              value={draft.ui_steps}
              onChange={(ui_steps) => patch({ ui_steps })}
              projectId={draft.project_id}
            />
          )}
          {tab === "recorded-script" && draft.case_type === "ui" && (
            <div className="space-y-3">
              <p className="text-small text-muted-foreground">
                该脚本由 Playwright codegen 生成，执行时由 pytest-playwright 原生运行；可继续编辑并使用 pytest fixture、parametrize 与 expect。
              </p>
              <CodeEditor
                value={draft.script_source}
                onChange={(script_source) => patch({ script_source })}
                language="python"
                height="460px"
              />
            </div>
          )}
          {tab === "precondition" && (
            <PreconditionTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
          {tab === "postcondition" && (
            <PostconditionTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
        </div>
      </Card>
    </div>
  );
}
