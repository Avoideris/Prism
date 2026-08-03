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
  type Assertion,
} from "@/components/case-editor/types";
import { RequestTab } from "@/components/case-editor/RequestTab";
import { AssertionsTab } from "@/components/case-editor/AssertionsTab";
import { ExtractorsTab } from "@/components/case-editor/ExtractorsTab";
import { PreconditionTab } from "@/components/case-editor/PreconditionTab";
import { UiStepsTab } from "@/components/case-editor/UiStepsTab";

/** 纯数字字符串转 number，供后端严格比较（如 status_code == 200）。 */
function normalizeAssertions(list: Assertion[]): Assertion[] {
  return list.map((a) => {
    const raw = String(a.expected ?? "").trim();
    const isNumeric = raw !== "" && !Number.isNaN(Number(raw));
    return { ...a, expected: isNumeric ? Number(raw) : a.expected };
  });
}

export default function CaseDetailPage() {
  const params = useParams();
  const router = useRouter();
  const caseId = Number(params.id);

  const { data, error, isLoading } = useCase(Number.isFinite(caseId) ? caseId : null);

  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const { data: dbConns } = useDBConnections(draft?.project_id ?? null);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("request");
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

  function goBack() {
    if (dirty && !confirm("有未保存的修改，确认离开？")) return;
    router.push("/design/cases");
  }

  async function handleSave() {
    if (!draft) return;
    setSaving(true);
    setSaveError("");
    try {
      const payload = serializeCase({
        ...draft,
        assertions: normalizeAssertions(draft.assertions),
      });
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
    { key: "request", label: "请求" },
    { key: "assertions", label: "断言" },
    { key: "extractors", label: "提取器" },
    { key: "precondition", label: "前置条件" },
    ...(draft.case_type === "ui" ? [{ key: "ui_steps", label: "UI 步骤" }] : []),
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

      {/* 方法 + URL + 目标数据库 */}
      <Card className="space-y-2 p-3">
        <div className="flex items-center gap-2">
          <Select
            className="w-28"
            value={draft.method}
            onChange={(e) => patch({ method: e.target.value })}
          >
            <option>GET</option>
            <option>POST</option>
            <option>PUT</option>
            <option>DELETE</option>
            <option>PATCH</option>
          </Select>
          <Input
            className="flex-1 font-mono"
            placeholder="/api/xxx"
            value={draft.url}
            onChange={(e) => patch({ url: e.target.value })}
          />
          <Select
            className="w-24"
            value={draft.case_type}
            onChange={(e) => patch({ case_type: e.target.value })}
          >
            <option value="api">API</option>
            <option value="ui">UI</option>
          </Select>
        </div>

        {draft.case_type === "api" && (
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-small text-muted-foreground">目标数据库</span>
            <Select
              className="w-52"
              value={String(draft.db_conn_id ?? "")}
              onChange={(e) =>
                patch({
                  db_conn_id: e.target.value ? Number(e.target.value) : null,
                })
              }
            >
              <option value="">不绑定（数据库断言将无法执行）</option>
              {dbConns?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}（{c.dialect}）
                </option>
              ))}
            </Select>
            <span className="truncate text-caption text-faint-foreground">
              仅供"数据库断言"使用，连接凭据由后端在执行时解密拼接
            </span>
          </div>
        )}
      </Card>

      {/* 页签 */}
      <Card className="p-4">
        <Tabs tabs={tabs} active={tab} onChange={setTab} />
        <div className="pt-5">
          {tab === "request" && (
            <RequestTab value={draft.request} onChange={(request) => patch({ request })} />
          )}
          {tab === "assertions" && (
            <AssertionsTab
              value={draft.assertions}
              onChange={(assertions) => patch({ assertions })}
            />
          )}
          {tab === "extractors" && (
            <ExtractorsTab
              value={draft.extractors}
              onChange={(extractors) => patch({ extractors })}
            />
          )}
          {tab === "precondition" && (
            <PreconditionTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
          {tab === "ui_steps" && draft.case_type === "ui" && (
            <UiStepsTab
              value={draft.ui_steps}
              onChange={(ui_steps) => patch({ ui_steps })}
              projectId={draft.project_id}
            />
          )}
        </div>
      </Card>
    </div>
  );
}
