"use client";

import { useEffect, useRef, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, CheckCircle2, Loader2, Save, Wand2 } from "lucide-react";
import { Button, Card, Input, Select, Tabs } from "@/components/ui";
import {
  useCase,
  updateCase,
  useDBConnections,
  useEnvironments,
  useDefaultEnv,
  reparseRecordedSteps,
  type Environment,
} from "@/lib/hooks";
import { composeDebugUrl, isAbsoluteUrl } from "@/components/api-editor/debugUrl";
import { apiErrorMessage } from "@/lib/api";
import {
  parseCase,
  serializeCase,
  safeParse,
  type CaseDraft,
  type UiStep,
} from "@/components/case-editor/types";
import { PreconditionTab } from "@/components/case-editor/PreconditionTab";
import { PostconditionTab } from "@/components/case-editor/PostconditionTab";
import { ParamDataTab } from "@/components/case-editor/ParamDataTab";
import { ApiStepsTab } from "@/components/case-editor/ApiStepsTab";
import { UiStepsTab } from "@/components/case-editor/UiStepsTab";
import { CodeEditor } from "@/components/case-editor/CodeEditor";

/**
 * 起始地址的只读预览：把「执行时实际会打开哪个地址」摊在填地址的人眼前。
 *
 * 为什么需要它：这个输入框的 placeholder 明写了两种填法都行（完整地址 / 相对路径），
 * 而两种填法的拼接行为完全不同，以前只能执行完去记录里翻请求地址才知道拼成了什么。
 *
 * 环境下拉**只影响这里的预览**，不写进用例——执行用哪个环境是「新建执行」那一步定的。
 * 拼接口径直接复用 composeDebugUrl（与后端 varsub.join_base_url 对齐），不在这里重写。
 */
function StartUrlPreview({
  url,
  envs,
  envId,
  onEnvChange,
}: {
  url: string;
  envs: Environment[] | undefined;
  envId: number | null;
  onEnvChange: (id: number | null) => void;
}) {
  const trimmed = (url ?? "").trim();
  if (!trimmed) return null;

  const absolute = isAbsoluteUrl(trimmed);
  const env = (envs ?? []).find((e) => e.id === envId);
  const { url: composed, warning } = composeDebugUrl(trimmed, env?.base_url ?? "");

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-caption">
      {absolute ? (
        // 完整地址：说清"环境不参与"，否则用户会以为下拉里选的环境被忽略是个 bug
        <span className="text-faint-foreground">已是完整地址，执行时不拼接环境 ·</span>
      ) : (
        <>
          <span className="text-faint-foreground">按环境</span>
          <Select
            className="h-6 py-0 text-caption"
            value={String(envId ?? "")}
            onChange={(e) => onEnvChange(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">不指定</option>
            {(envs ?? []).map((e) => (
              <option key={e.id} value={e.id}>
                {e.name}
              </option>
            ))}
          </Select>
          <span className="text-faint-foreground">拼接后 ·</span>
        </>
      )}
      <span className="break-all font-mono text-muted-foreground">{composed}</span>
      {warning ? <span className="text-warning">{warning}</span> : null}
    </div>
  );
}


export default function CaseDetailPage() {
  const params = useParams();
  const router = useRouter();
  const caseId = Number(params.id);

  const { data, error, isLoading } = useCase(Number.isFinite(caseId) ? caseId : null);

  const [draft, setDraft] = useState<CaseDraft | null>(null);
  const { data: dbConns } = useDBConnections(draft?.project_id ?? null);
  // 起始地址预览要用的环境。这里不做任何"选环境"的持久化——执行时选哪个环境
  // 是「新建执行」那一步的事，这里只是拿一个环境把拼接结果**演示**出来。
  const { data: envs } = useEnvironments(draft?.project_id ?? null);
  const [previewEnvId, setPreviewEnvId] = useDefaultEnv(draft?.project_id ?? null, envs);

  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState("steps");
  const [saving, setSaving] = useState(false);
  // 保存反馈。只报错是不够的：保存成功时页面唯一的变化是「未保存」角标消失，
  // 用户看不出到底存没存，只能关掉页面回列表核对（用户实际就是这么用的）。
  // 成功提示几秒后自动淡出，失败的留着不动——出错原因要给人时间读完。
  const [saveMsg, setSaveMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const draftVersion = useRef(0);
  // 按录制脚本重新生成步骤：后端直接落库，成功后就地刷新草稿，不再要求用户点保存。
  const [reparsing, setReparsing] = useState(false);
  const [reparseResult, setReparseResult] = useState<{
    ok: boolean;
    message: string;
    warnings: string[];
  } | null>(null);
  // 重新解析会新建元素/页面，靠这个令牌让步骤页签重拉元素下拉，否则下拉是空的
  const [elementsToken, setElementsToken] = useState(0);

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

  // 组件卸载时别留着定时器：保存后立刻返回列表会在已卸载的组件上 setState。
  useEffect(() => () => {
    if (savedTimer.current) clearTimeout(savedTimer.current);
  }, []);

  function flashSaved() {
    setSaveMsg({ ok: true, text: "已保存" });
    if (savedTimer.current) clearTimeout(savedTimer.current);
    savedTimer.current = setTimeout(() => setSaveMsg(null), 3000);
  }

  function patch(p: Partial<CaseDraft>) {
    draftVersion.current += 1;
    setDraft((d) => (d ? { ...d, ...p } : d));
    setDirty(true);
    // 一动就把上一次的保存结果撤掉：留着「已保存」会让人以为这次改动也存了
    setSaveMsg(null);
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
    setSaveMsg(null);
    const submittedVersion = draftVersion.current;
    try {
      const payload = serializeCase(draft);
      await updateCase(draft.id, payload);
      if (draftVersion.current === submittedVersion) {
        setDirty(false);
        flashSaved();
      }
    } catch (e) {
      setSaveMsg({ ok: false, text: apiErrorMessage(e, "保存失败，请重试") });
    } finally {
      setSaving(false);
    }
  }

  /** 按已保存的录制脚本重新生成 UI 步骤（覆盖现有步骤）。 */
  async function handleReparse() {
    if (!draft) return;
    if (draft.ui_steps.length > 0 && !confirm(`将用录制脚本重新生成步骤，覆盖当前 ${draft.ui_steps.length} 个步骤，是否继续？`)) return;
    setReparsing(true);
    setReparseResult(null);
    try {
      const result = await reparseRecordedSteps(draft.id);
      // 后端已落库，这里只同步内存草稿；不置 dirty，免得用户误以为还没存
      setDraft((d) => (d ? { ...d, ui_steps: safeParse<UiStep[]>(result.ui_steps, []) } : d));
      setElementsToken((t) => t + 1);
      setReparseResult({
        ok: true,
        message: `已按脚本生成 ${result.step_count} 个步骤`,
        warnings: result.warnings,
      });
      setTab("steps");
    } catch (e) {
      setReparseResult({
        ok: false,
        // 别自己判 `instanceof Error`：拦截器 reject 的是后端响应体（普通对象），
        // 平台异常回的是 `message` 而不是 `detail`，两种写法都取不到、只剩兜底。
        message: apiErrorMessage(e, "生成步骤失败"),
        warnings: (e as { warnings?: string[] })?.warnings ?? [],
      });
    } finally {
      setReparsing(false);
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
    // 参数化对 api / ui 用例都有效（UI 步骤的值同样吃 ${列名}）
    { key: "param", label: "参数化数据" },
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
          {dirty ? (
            <span className="text-small text-warning">未保存</span>
          ) : saveMsg?.ok ? (
            // 就地反馈：跟「未保存」占同一个位置，眼睛不用换地方找
            <span className="flex items-center gap-1 text-small text-success">
              <CheckCircle2 className="h-3.5 w-3.5" />
              {saveMsg.text}
            </span>
          ) : null}
        </div>
        <Button variant="primary" onClick={handleSave} disabled={saving}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          {saving ? "保存中..." : "保存"}
        </Button>
      </div>

      {saveMsg && !saveMsg.ok && (
        <p className="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive">
          {saveMsg.text}
        </p>
      )}

      {reparseResult && (
        <div
          className={
            reparseResult.ok
              ? "rounded-md border border-border bg-muted/40 px-3 py-2 text-small text-foreground"
              : "rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-small text-destructive"
          }
        >
          <div className="flex items-start justify-between gap-3">
            <p>{reparseResult.message}</p>
            <button
              type="button"
              onClick={() => setReparseResult(null)}
              className="shrink-0 text-caption text-muted-foreground hover:text-foreground"
            >
              关闭
            </button>
          </div>
          {reparseResult.warnings.length > 0 && (
            <details className="mt-1.5" open>
              <summary className="cursor-pointer text-caption text-muted-foreground">
                {reparseResult.warnings.length} 行没转成步骤（需手动补，原始脚本仍在「录制脚本」页签）
              </summary>
              <ul className="mt-1 max-h-40 space-y-1 overflow-auto">
                {reparseResult.warnings.map((warning, index) => (
                  <li key={index} className="font-mono text-caption text-muted-foreground">
                    {warning}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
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
          <div className="space-y-2">
            <div className="flex items-center gap-2">
              <span className="shrink-0 text-small text-muted-foreground">起始地址</span>
              <Input
                className="flex-1 font-mono"
                placeholder="https://example.com/login 或 /login"
                value={draft.url}
                onChange={(e) => patch({ url: e.target.value })}
              />
            </div>
            <StartUrlPreview url={draft.url} envs={envs} envId={previewEnvId} onEnvChange={setPreviewEnvId} />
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
              refreshToken={elementsToken}
              recorder={
                draft.script_source
                  ? {
                      onReparse: handleReparse,
                      busy: reparsing,
                      // 解析的是**库里**那份脚本，本地未保存的脚本改动不会被读到
                      disabledReason: dirty ? "有未保存的修改，请先保存再按脚本生成步骤" : undefined,
                    }
                  : undefined
              }
            />
          )}
          {tab === "recorded-script" && draft.case_type === "ui" && (
            <div className="space-y-3">
              <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                <p className="text-small text-muted-foreground">
                  该脚本由 Playwright codegen 生成并原样留档。<b>执行时以「UI 步骤」为准</b>，只有在步骤为空时才整段交给 pytest-playwright 运行。
                  改完脚本可点右侧按钮让步骤跟着刷新。
                </p>
                <Button
                  variant="default"
                  onClick={handleReparse}
                  disabled={reparsing || dirty}
                  title={dirty ? "有未保存的修改，请先保存" : "按当前脚本重新生成 UI 步骤（覆盖现有步骤）"}
                >
                  {reparsing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Wand2 className="h-4 w-4" />}
                  按脚本生成步骤
                </Button>
              </div>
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
          {tab === "param" && (
            <ParamDataTab draft={draft} onChange={patch} projectId={draft.project_id} />
          )}
        </div>
      </Card>
    </div>
  );
}
