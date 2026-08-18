"use client";

import { useEffect, useRef, useState } from "react";
import { Download, Github, Upload, Trash2, Pencil, Star, Cpu, Plus, Loader2, CheckCircle2, RefreshCw, Gauge, ArrowUp, ArrowDown } from "lucide-react";
import { PageHeader, Button, Modal, Input, Select, Switch, Tabs, StatusBadge, EmptyState, SectionLabel, Table, type Column } from "@/components/ui";
import {
  useSkills,
  importSkillFromGithub,
  importSkillLocal,
  deleteSkill,
  batchDeleteSkills,
  useLLMConfigs,
  useLLMProviders,
  matchLLMProvider,
  discoverLLMModels,
  queryLLMUsage,
  createLLMConfig,
  updateLLMConfig,
  deleteLLMConfig,
  reorderLLMConfigs,
  setDefaultLLMConfig,
  type SkillItem,
  type LLMConfigItem,
  type LLMProviderPreset,
  type LLMUsageResult,
} from "@/lib/hooks";

/** §3.1 反查供应商的两个形态输入：标识值 → 人话标签。
 *  值域跟着后端预设走（未登记的新标识直接原样显示，不需要改这里）。 */
const AUTH_HEADER_LABELS: Record<string, string> = {
  bearer: "Authorization: Bearer <key>",
  "x-api-key": "x-api-key: <key>",
};
const API_FORMAT_LABELS: Record<string, string> = {
  // 用间隔号而非全角括号：下拉宽度有限，全角括号会把 Anthropic 挤掉一截
  "chat/completions": "chat/completions · OpenAI 兼容",
  "v1/messages": "v1/messages · Anthropic",
};

/** 反查命中依据 → 提示文案。 */
const MATCHED_BY_LABELS: Record<string, string> = {
  base_url: "按域名命中",
  api_key: "按 Key 形态命中",
  "auth+format": "按认证字段 + API 格式命中",
  auth_header: "按认证字段命中",
  api_format: "按 API 格式命中",
  fallback: "未识别（按通用兼容）",
};

/** 从供应商预设里去重取某个形态字段的值域；预设还没加载时用兜底值，下拉不会是空的。 */
function uniqueShapes(
  presets: LLMProviderPreset[] | undefined,
  field: "auth_header" | "api_format",
  fallback: string[],
): string[] {
  const values = Array.from(
    new Set((presets ?? []).map((p) => p[field]).filter((v): v is string => Boolean(v))),
  );
  return values.length > 0 ? values : fallback;
}

/**
 * 探测地址是否还是同一个源（主机 + 端口一致，只许 http→https 升级）。
 * 与后端 _same_remote_origin 同一套判定：复用库里已存的 Key 时只能探测该配置自己的地址。
 */
function sameProbeOrigin(candidate: string, stored: string): boolean {
  try {
    const a = new URL(candidate.trim());
    const b = new URL(stored.trim());
    if (a.host !== b.host) return false; // host 含端口
    return a.protocol === b.protocol || (a.protocol === "https:" && b.protocol === "http:");
  } catch {
    return false; // 地址还没填完整就当"不同源"，按需要重填 Key 处理
  }
}

/** Skills 市场:GitHub/本地导入 + 已安装 skills + 大模型配置。表格走 Table 原语,无 slate/indigo 字面量。 */
export default function SkillsMarketPage() {
  const [tab, setTab] = useState("installed");
  const [ghOpen, setGhOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);

  const { data: skills, isLoading } = useSkills();
  const [ghForm, setGhForm] = useState({ url: "", description: "" });
  const [importing, setImporting] = useState(false);
  const [importProgress, setImportProgress] = useState<{ percent: number; label: string } | null>(null);
  const importTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const localFileRef = useRef<HTMLInputElement>(null);

  const { data: llmConfigs } = useLLMConfigs();
  const { data: providers } = useLLMProviders();
  const [modelForm, setModelForm] = useState({
    name: "",
    provider: "openai",
    model: "",
    base_url: "",
    api_key: "",
    user_agent: "",
    usage_query_enabled: false,
    is_default: false,
    // §3.1 反查供应商的输入项：认证字段 / api 格式。只用于反查匹配，
    // 匹配结果落在 provider 上（运行期的 protocol / 认证头由 provider 预设决定），故不入库。
    auth_header: "bearer",
    api_format: "chat/completions",
  });
  // §3.4 编辑态：editingModelId 非空表示在编辑既有配置（复用同一 Modal）
  const [editingModelId, setEditingModelId] = useState<number | null>(null);
  const [savingModel, setSavingModel] = useState(false);
  // §3.1 反查供应商：按 base_url 失焦时反查并套用预设 + 命中提示
  const [matchHint, setMatchHint] = useState<{ label: string; by: string } | null>(null);
  const [matching, setMatching] = useState(false);
  const [editingHasKey, setEditingHasKey] = useState(false);
  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const [loadingModels, setLoadingModels] = useState(false);
  const [usageQueryingId, setUsageQueryingId] = useState<number | "form" | null>(null);
  // 故障转移顺序调整中 / pending 技能重试导入中
  const [reordering, setReordering] = useState(false);
  const [retryingSkillId, setRetryingSkillId] = useState<number | null>(null);
  const [usageDialog, setUsageDialog] = useState<{
    name: string;
    result: LLMUsageResult;
  } | null>(null);

  const currentPreset = providers?.find((p) => p.value === modelForm.provider);
  // 形态下拉的选项直接从后端预设去重，新增供应商带来的新标识自动出现在下拉里
  const authHeaderOptions = uniqueShapes(providers, "auth_header", ["bearer", "x-api-key"]);
  const apiFormatOptions = uniqueShapes(providers, "api_format", [
    "chat/completions",
    "v1/messages",
  ]);

  useEffect(() => {
    return () => {
      if (importTimerRef.current) clearInterval(importTimerRef.current);
    };
  }, []);

  function clearImportTimer() {
    if (importTimerRef.current) {
      clearInterval(importTimerRef.current);
      importTimerRef.current = null;
    }
  }

  function beginImportProgress(source: "github" | "local") {
    clearImportTimer();
    setImportProgress({ percent: 5, label: source === "github" ? "正在连接 GitHub" : "正在上传技能包" });
    if (source === "github") {
      importTimerRef.current = setInterval(() => {
        setImportProgress((current) => {
          if (!current || current.percent >= 88) return current;
          const percent = Math.min(current.percent + (current.percent < 35 ? 6 : 3), 88);
          const label = percent < 35 ? "正在下载仓库" : percent < 72 ? "正在校验 SKILL.md" : "正在安装技能";
          return { percent, label };
        });
      }, 700);
    }
  }

  function finishImportProgress(label = "导入完成") {
    clearImportTimer();
    setImportProgress({ percent: 100, label });
    window.setTimeout(() => setImportProgress(null), 900);
  }

  function failImportProgress() {
    clearImportTimer();
    setImportProgress({ percent: 100, label: "导入失败" });
    window.setTimeout(() => setImportProgress(null), 1800);
  }

  /** 切换供应商时把 base_url 同步为该供应商预设,已手填过的值不覆盖(留空即跟随预设)。
   *  认证字段 / api 格式跟着预设走——它们要如实反映该供应商运行期真正用的认证头与格式。 */
  function handleProviderChange(value: string) {
    const next = providers?.find((p) => p.value === value);
    const prevPreset = providers?.find((p) => p.value === modelForm.provider);
    const untouched = !modelForm.base_url.trim() || modelForm.base_url === prevPreset?.base_url;
    setModelForm((f) => ({
      ...f,
      provider: value,
      base_url: untouched ? next?.base_url ?? "" : f.base_url,
      auth_header: next?.auth_header ?? f.auth_header,
      api_format: next?.api_format ?? f.api_format,
    }));
    setMatchHint(null);
  }

  /** §3.1 反查供应商：把用户填的 base_url / api_key / 认证字段 / api 格式一并交给后端匹配预设。
   *
   *  patch  —— 触发本次反查的那个字段的新值（setState 是异步的，不能等状态回读）。
   *  force  —— true 表示用户刚改了认证字段 / api 格式，这是对"接口长什么样"的明确声明，
   *            命中即套用；false（base_url 失焦）沿用保守规则：已手选非 custom 的供应商只提示不覆盖。
   *
   *  命中 fallback → 仅提示「未识别，按通用 OpenAI 兼容形态」，不动表单。 */
  async function runProviderMatch(
    patch: Partial<typeof modelForm> = {},
    force = false,
  ) {
    const form = { ...modelForm, ...patch };
    const url = form.base_url.trim();
    if (!url && !form.auth_header && !form.api_format) {
      setMatchHint(null);
      return;
    }
    setMatching(true);
    try {
      const matched = await matchLLMProvider({
        base_url: url,
        // Key 只发给自家后端做形态指纹（sk-ant- → Anthropic），不会外发到用户填的 base_url
        api_key: form.api_key.trim(),
        auth_header: form.auth_header,
        api_format: form.api_format,
      });
      const byText = MATCHED_BY_LABELS[matched.matched_by ?? ""] ?? matched.matched_by ?? "";
      const isFallback = matched.value === "custom" || matched.matched_by === "fallback";
      const sameAsCurrent = matched.value === form.provider;
      const canApply = force || form.provider === "custom" || !form.provider;
      if (!isFallback && !sameAsCurrent && canApply) {
        setModelForm((f) => ({
          ...f,
          provider: matched.value,
          // 域名命中时把地址规整为预设（补上 /v1 之类的路径）；
          // 按认证字段/格式/Key 命中时，用户填的是他自己的网关地址，绝不能覆盖。
          base_url:
            matched.matched_by === "base_url" && matched.base_url
              ? matched.base_url
              : url || matched.base_url || "",
          auth_header: matched.auth_header ?? f.auth_header,
          api_format: matched.api_format ?? f.api_format,
        }));
        setMatchHint({ label: matched.label, by: `已自动套用 · ${byText}` });
      } else if (!isFallback && sameAsCurrent) {
        setMatchHint({ label: matched.label, by: `与当前选择一致 · ${byText}` });
      } else if (!isFallback) {
        setMatchHint({ label: matched.label, by: `${byText} · 尊重已手选的供应商，未覆盖` });
      } else {
        setMatchHint({ label: "未识别", by: "按 OpenAI 兼容通用形态兜底" });
      }
    } catch {
      // 反查失败不阻断表单
      setMatchHint(null);
    } finally {
      setMatching(false);
    }
  }

  /** 认证字段 / api 格式改动：先落状态（下拉要立刻变），再带着新值反查。 */
  function handleShapeChange(field: "auth_header" | "api_format", value: string) {
    setModelForm((f) => ({ ...f, [field]: value }));
    // base_url 若还是"当前供应商预设的默认值"——那是我们自己预填的，不是用户对地址的主张——
    // 就不要拿它参与反查：域名优先级最高，会一路盖掉用户刚做出的形态声明。
    const untouched =
      !modelForm.base_url.trim() || modelForm.base_url === currentPreset?.base_url;
    void runProviderMatch({ [field]: value, ...(untouched ? { base_url: "" } : {}) }, true);
  }

  async function handleGithubImport() {
    if (!ghForm.url.trim()) return;
    setImporting(true);
    beginImportProgress("github");
    try {
      await importSkillFromGithub(ghForm.url.trim(), ghForm.description.trim() || undefined);
      setGhOpen(false);
      setGhForm({ url: "", description: "" });
      finishImportProgress();
    } catch (e) {
      failImportProgress();
      alert("导入失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setImporting(false);
    }
  }

  async function handleLocalImport(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    beginImportProgress("local");
    try {
      await importSkillLocal(file, (percent) => {
        setImportProgress({ percent: Math.max(5, percent), label: percent >= 80 ? "正在安装技能" : "正在上传技能包" });
      });
      finishImportProgress();
    } catch (e) {
      failImportProgress();
      alert("本地导入失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      e.target.value = "";
    }
  }

  async function handleDeleteSkill(s: SkillItem) {
    if (!confirm(`删除技能「${s.name}」?`)) return;
    try {
      await deleteSkill(s.id);
      setSelected((prev) => {
        const n = new Set(prev);
        n.delete(s.id);
        return n;
      });
    } catch {
      alert("删除失败");
    }
  }

  async function handleBatchDelete() {
    if (selected.size === 0 || !confirm(`删除选中的 ${selected.size} 个技能?`)) return;
    try {
      await batchDeleteSkills(Array.from(selected));
      setSelected(new Set());
    } catch {
      alert("批量删除失败");
    }
  }

  const EMPTY_MODEL_FORM = {
    name: "",
    provider: "openai",
    model: "",
    base_url: "",
    api_key: "",
    user_agent: "",
    usage_query_enabled: false,
    is_default: false,
    auth_header: "bearer",
    api_format: "chat/completions",
  };

  function openCreateModel() {
    setEditingModelId(null);
    setEditingHasKey(false);
    setModelOptions([]);
    const preset = providers?.find((p) => p.value === "openai");
    setModelForm({
      ...EMPTY_MODEL_FORM,
      base_url: preset?.base_url ?? "",
      auth_header: preset?.auth_header ?? EMPTY_MODEL_FORM.auth_header,
      api_format: preset?.api_format ?? EMPTY_MODEL_FORM.api_format,
    });
    setMatchHint(null);
    setModelOpen(true);
  }

  function openEditModel(m: LLMConfigItem) {
    setEditingModelId(m.id);
    setEditingHasKey(m.has_key);
    setModelOptions([]);
    // 认证字段 / api 格式不入库：编辑时按该配置的 provider 预设回显，与运行期实际行为一致
    const preset = providers?.find((p) => p.value === m.provider);
    setModelForm({
      name: m.name,
      provider: m.provider,
      model: m.model,
      base_url: m.base_url ?? "",
      api_key: "", // 留空 = 后端保留原 key
      user_agent: m.user_agent ?? "",
      usage_query_enabled: m.usage_query_enabled,
      is_default: m.is_default,
      auth_header: preset?.auth_header ?? "bearer",
      api_format: preset?.api_format ?? "chat/completions",
    });
    setMatchHint(null);
    setModelOpen(true);
  }

  async function handleSaveModel() {
    if (
      !modelForm.name.trim() ||
      !modelForm.model.trim() ||
      !modelForm.base_url.trim() ||
      (!editingModelId && !modelForm.api_key.trim()) ||
      (editingModelId != null && !editingHasKey && !modelForm.api_key.trim())
    ) return;
    setSavingModel(true);
    try {
      // 刻意不提交 auth_header / api_format：它们是反查输入，结论已经落在 provider 上，
      // 运行期的 protocol / 认证头一律由 provider 预设推导，入库会多出一份可能打架的真相。
      const common = {
        name: modelForm.name,
        provider: modelForm.provider,
        model: modelForm.model,
        base_url: modelForm.base_url.trim(),
        user_agent: modelForm.user_agent.trim() || undefined,
        usage_query_enabled: modelForm.usage_query_enabled,
        is_default: modelForm.is_default,
        enabled: true,
      };
      if (editingModelId != null) {
        await updateLLMConfig(editingModelId, {
          ...common,
          api_key: modelForm.api_key.trim() || undefined,
        });
      } else {
        await createLLMConfig({
          ...common,
          api_key: modelForm.api_key.trim(),
        });
      }
      setModelOpen(false);
      setEditingModelId(null);
      setEditingHasKey(false);
      setModelOptions([]);
      setModelForm(EMPTY_MODEL_FORM);
    } catch (e) {
      alert("保存失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSavingModel(false);
    }
  }

  // 探测（获取模型 / 查询用量）会把 Key 塞进请求头发给这里填的地址。已存 Key 从不回显，
  // 所以后端只允许它探测该配置自己的地址；地址换了主机就必须重填 Key，这里同步同一条规则，
  // 免得按钮点得下去、请求却必被拒。
  const savedBaseUrl =
    editingModelId != null
      ? (llmConfigs ?? []).find((m) => m.id === editingModelId)?.base_url ?? ""
      : "";
  const storedKeyUsable =
    editingModelId != null && editingHasKey && sameProbeOrigin(modelForm.base_url, savedBaseUrl);
  const canProbe = Boolean(modelForm.api_key.trim()) || storedKeyUsable;
  const needKeyForProbe =
    editingModelId != null && editingHasKey && !canProbe && Boolean(modelForm.base_url.trim());

  async function handleDiscoverModels() {
    if (!modelForm.base_url.trim()) return;
    if (!canProbe) return;
    setLoadingModels(true);
    try {
      const result = await discoverLLMModels({
        config_id: editingModelId ?? undefined,
        provider: modelForm.provider,
        base_url: modelForm.base_url.trim(),
        api_key: modelForm.api_key.trim() || undefined,
        user_agent: modelForm.user_agent.trim() || undefined,
      });
      setModelOptions(result.models);
      if (!modelForm.model.trim() && result.models.length > 0) {
        setModelForm((form) => ({ ...form, model: result.models[0] }));
      }
    } catch (e) {
      alert("获取模型失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setLoadingModels(false);
    }
  }

  async function handleQueryFormUsage() {
    if (!modelForm.usage_query_enabled || !modelForm.base_url.trim()) return;
    if (!canProbe) return;
    setUsageQueryingId("form");
    try {
      const result = await queryLLMUsage({
        config_id: editingModelId ?? undefined,
        provider: modelForm.provider,
        base_url: modelForm.base_url.trim(),
        api_key: modelForm.api_key.trim() || undefined,
        user_agent: modelForm.user_agent.trim() || undefined,
        usage_query_enabled: true,
      });
      setUsageDialog({ name: modelForm.name.trim() || "当前配置", result });
    } catch (e) {
      alert("用量查询失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUsageQueryingId(null);
    }
  }

  async function handleQuerySavedUsage(m: LLMConfigItem) {
    if (!m.base_url || !m.usage_query_enabled) return;
    setUsageQueryingId(m.id);
    try {
      const result = await queryLLMUsage({
        config_id: m.id,
        provider: m.provider,
        base_url: m.base_url,
        user_agent: m.user_agent ?? undefined,
        usage_query_enabled: true,
      });
      setUsageDialog({ name: m.name, result });
    } catch (e) {
      alert("用量查询失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUsageQueryingId(null);
    }
  }

  /** §3.4 既有配置一键设为默认（is_default 互斥由后端清除其它默认项）。 */
  async function handleSetDefaultModel(m: LLMConfigItem) {
    if (m.is_default) return;
    try {
      await setDefaultLLMConfig(m.id);
    } catch (e) {
      alert("设为默认失败：" + (e instanceof Error ? e.message : "未知错误"));
    }
  }

  /** 调整故障转移顺序：把该行与相邻行交换后整单提交（后端按 10 步长重排 priority）。
   *  整单提交而非两条 PUT——中途失败不会留下两行同优先级的半成品状态。 */
  async function handleMoveModel(m: LLMConfigItem, delta: -1 | 1) {
    const ordered = llmConfigs ?? [];
    const from = ordered.findIndex((c) => c.id === m.id);
    const to = from + delta;
    if (from < 0 || to < 0 || to >= ordered.length) return;
    const ids = ordered.map((c) => c.id);
    [ids[from], ids[to]] = [ids[to], ids[from]];
    setReordering(true);
    try {
      await reorderLLMConfigs(ids);
    } catch (e) {
      alert("调整顺序失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setReordering(false);
    }
  }

  /** 重试导入（pending 技能）：同 URL 再跑一次导入，后端就地更新记录不产生重复条目。 */
  async function handleRetryImport(s: SkillItem) {
    if (!s.source_url) {
      alert("该技能没有记录来源地址，无法重试；请用「本地导入」上传技能包。");
      return;
    }
    setRetryingSkillId(s.id);
    try {
      const res = await importSkillFromGithub(s.source_url, s.description ?? undefined);
      alert(res.message || "已重试");
    } catch (e) {
      alert("重试失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setRetryingSkillId(null);
    }
  }

  async function handleDeleteModel(m: LLMConfigItem) {
    if (!confirm(`删除模型配置「${m.name}」?`)) return;
    try {
      await deleteLLMConfig(m.id);
    } catch {
      alert("删除失败");
    }
  }

  const skillColumns: Column<SkillItem & { id: number }>[] = [
    {
      key: "name",
      title: "技能名称",
      render: (s) => (
        <span className="font-medium text-foreground">
          {s.name}
          {s.version ? <span className="ml-2 text-caption text-faint-foreground">v{s.version}</span> : null}
        </span>
      ),
    },
    { key: "source", title: "来源", render: (s) => <span className="text-muted-foreground">{s.source}</span> },
    { key: "description", title: "描述", render: (s) => <span className="text-muted-foreground">{s.description || "—"}</span> },
    {
      key: "status",
      title: "状态",
      width: "260px",
      render: (s) => (
        <span className="inline-flex max-w-[260px] flex-col items-start gap-0.5">
          <StatusBadge status={s.status} />
          {s.status === "pending" && s.status_reason ? (
            // 未完成原因整段可见（不再 truncate）：这里写的是网络/仓库/布局的分类结论 + 下一步做法，
            // 截断成一行等于没写。
            <span className="max-w-full whitespace-pre-wrap break-words text-caption text-warning">
              {s.status_reason}
            </span>
          ) : null}
        </span>
      ),
    },
    {
      key: "actions",
      title: "",
      width: "110px",
      render: (s) => (
        <span className="flex items-center gap-2">
          {s.status === "pending" && s.source === "github" ? (
            <button
              onClick={() => handleRetryImport(s)}
              disabled={retryingSkillId === s.id}
              className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-40"
              aria-label="重试导入"
              title="重试导入"
            >
              {retryingSkillId === s.id ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="h-4 w-4" />
              )}
            </button>
          ) : null}
          <button onClick={() => handleDeleteSkill(s)} className="text-faint-foreground transition-colors hover:text-destructive" aria-label="删除">
            <Trash2 className="h-4 w-4" />
          </button>
        </span>
      ),
    },
  ];

  const skillsWithId = (skills ?? []).map((s) => ({ ...s, id: s.id }));

  const modelColumns: Column<LLMConfigItem>[] = [
    {
      // 故障转移顺序：表格顺序就是实际尝试顺序（后端按 priority 升序返回）
      key: "priority",
      title: "转移顺序",
      width: "104px",
      render: (m) => {
        const ordered = llmConfigs ?? [];
        const index = ordered.findIndex((c) => c.id === m.id);
        return (
          <span className="flex items-center gap-1">
            <span className="w-5 text-small tabular-nums text-muted-foreground">{index + 1}</span>
            <button
              onClick={() => handleMoveModel(m, -1)}
              disabled={reordering || index <= 0}
              className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-30"
              aria-label="上移"
              title="上移（更早尝试）"
            >
              <ArrowUp className="h-3.5 w-3.5" />
            </button>
            <button
              onClick={() => handleMoveModel(m, 1)}
              disabled={reordering || index < 0 || index >= ordered.length - 1}
              className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-30"
              aria-label="下移"
              title="下移（更晚尝试）"
            >
              <ArrowDown className="h-3.5 w-3.5" />
            </button>
          </span>
        );
      },
    },
    {
      key: "provider",
      title: "提供商",
      render: (m) => (
        <span className="flex items-center gap-1.5 font-medium text-foreground">
          <Cpu className="h-4 w-4 text-faint-foreground" />
          {m.provider}
        </span>
      ),
    },
    { key: "model", title: "模型", render: (m) => <span className="text-muted-foreground">{m.model}</span> },
    {
      key: "base_url",
      title: "Base URL",
      render: (m) => <span className="font-mono text-caption text-muted-foreground">{m.base_url || "—"}</span>,
    },
    {
      key: "has_key",
      title: "Key",
      width: "90px",
      render: (m) =>
        m.has_key ? (
          <span className="inline-flex items-center gap-1 text-small text-foreground">
            <CheckCircle2 className="h-3.5 w-3.5 text-success" /> 已配置
          </span>
        ) : (
          <span className="text-small text-faint-foreground">未配置</span>
        ),
    },
    {
      key: "is_default",
      title: "默认",
      // 84px 而非 70px：星标 14 + 间距 4 +「默认」两字 ≈ 44px，加上单元格左右内边距
      // 已经超过 70px，实测那两个字被挤成竖排的「默 / 认」。nowrap 再兜一层。
      width: "84px",
      render: (m) =>
        m.is_default ? (
          <span className="inline-flex items-center gap-1 whitespace-nowrap text-small text-primary">
            <Star className="h-3.5 w-3.5 fill-current" /> 默认
          </span>
        ) : (
          <span className="text-small text-faint-foreground">—</span>
        ),
    },
    {
      key: "usage_query_enabled",
      title: "用量查询",
      width: "100px",
      render: (m) => (
        <span className={m.usage_query_enabled ? "text-small text-foreground" : "text-small text-faint-foreground"}>
          {m.usage_query_enabled ? "已开启" : "已关闭"}
        </span>
      ),
    },
    { key: "enabled", title: "状态", width: "110px", render: (m) => <StatusBadge status={m.enabled ? "通过" : "待执行"} /> },
    {
      key: "actions",
      title: "",
      width: "120px",
      render: (m) => (
        <span className="flex items-center gap-1">
          {m.usage_query_enabled && (
            <button
              onClick={() => handleQuerySavedUsage(m)}
              disabled={usageQueryingId === m.id}
              className="text-faint-foreground transition-colors hover:text-foreground disabled:opacity-40"
              aria-label="查询用量"
              title="查询用量"
            >
              {usageQueryingId === m.id ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Gauge className="h-4 w-4" />
              )}
            </button>
          )}
          {!m.is_default && (
            <button
              onClick={() => handleSetDefaultModel(m)}
              className="text-faint-foreground transition-colors hover:text-primary"
              aria-label="设为默认"
              title="设为默认"
            >
              <Star className="h-4 w-4" />
            </button>
          )}
          <button
            onClick={() => openEditModel(m)}
            className="text-faint-foreground transition-colors hover:text-foreground"
            aria-label="编辑"
            title="编辑"
          >
            <Pencil className="h-4 w-4" />
          </button>
          <button onClick={() => handleDeleteModel(m)} className="text-faint-foreground transition-colors hover:text-destructive" aria-label="删除" title="删除">
            <Trash2 className="h-4 w-4" />
          </button>
        </span>
      ),
    },
  ];

  const llmWithId = (llmConfigs ?? []).map((m) => ({ ...m, id: m.id }));
  const hasModelKey = Boolean(modelForm.api_key.trim()) || (editingModelId != null && editingHasKey);
  const canSaveModel = Boolean(
    modelForm.name.trim() &&
    modelForm.model.trim() &&
    modelForm.base_url.trim() &&
    hasModelKey
  );

  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="04 / AI"
        title="Skills 市场"
        description="从 GitHub 或本地导入 Skills,管理技能与大模型配置"
        actions={
          <>
            <Button variant="default" onClick={() => setGhOpen(true)}>
              <Github className="h-4 w-4" /> GitHub 导入
            </Button>
            <Button variant="default" onClick={() => localFileRef.current?.click()}>
              <Upload className="h-4 w-4" /> 本地导入
            </Button>
            <input ref={localFileRef} type="file" className="hidden" onChange={handleLocalImport} />
          </>
        }
      />

      <Tabs
        tabs={[
          { key: "installed", label: "已安装 Skills" },
          { key: "models", label: "大模型配置" },
        ]}
        active={tab}
        onChange={setTab}
      />

      {tab === "installed" && (
        <div className="space-y-5">
          {importProgress && (
            <div className="rounded-lg border border-border bg-muted/30 px-4 py-3" role="status" aria-live="polite">
              <div className="mb-2 flex items-center justify-between text-small text-foreground">
                <span>{importProgress.label}</span>
                <span className="tnum text-muted-foreground">{importProgress.percent}%</span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-border">
                <div
                  className="h-full rounded-full bg-primary transition-[width] duration-300"
                  style={{ width: `${importProgress.percent}%` }}
                />
              </div>
            </div>
          )}
          {selected.size > 0 && (
            <SectionLabel
              index="管理"
              title={`已选 ${selected.size} 项`}
              action={
                <Button variant="danger" size="sm" onClick={handleBatchDelete}>
                  <Trash2 className="h-3.5 w-3.5" /> 批量删除
                </Button>
              }
            />
          )}
          {isLoading ? (
            <div className="flex items-center justify-center py-20 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中…
            </div>
          ) : !skills || skills.length === 0 ? (
            <EmptyState title="暂无已安装 Skills,点击右上角导入" />
          ) : (
            <Table columns={skillColumns} data={skillsWithId} />
          )}
          <p className="text-caption text-muted-foreground">共 {skills?.length ?? 0} 个技能</p>
        </div>
      )}

      {tab === "models" && (
        <div className="space-y-5">
          {!llmConfigs || llmConfigs.length === 0 ? (
            <EmptyState
              title="暂无大模型配置,点击新增"
              action={
                <Button size="sm" onClick={openCreateModel}>
                  <Plus className="h-3.5 w-3.5" /> 新增模型
                </Button>
              }
            />
          ) : (
            <>
              <SectionLabel
                index="配置"
                title="大模型配置列表"
                action={
                  <Button size="sm" onClick={openCreateModel}>
                    <Plus className="h-3.5 w-3.5" /> 新增模型
                  </Button>
                }
              />
              {/* 顺序说明必须写清：默认项与转移顺序是两件事，混在一起最容易误配 */}
              <p className="text-caption text-muted-foreground">
                表格顺序即故障转移的尝试顺序：调用失败或连不上时，自动按此顺序往下退，
                直到有一个返回内容。用<ArrowUp className="mx-0.5 inline h-3 w-3" />
                <ArrowDown className="mx-0.5 inline h-3 w-3" />调整。
                「默认」只决定对话里不指定模型时先用谁，与顺序独立。
              </p>
              <Table columns={modelColumns} data={llmWithId} />
            </>
          )}
        </div>
      )}

      {/* GitHub 导入弹窗 */}
      <Modal
        open={ghOpen}
        onClose={() => setGhOpen(false)}
        title="从 GitHub 导入 Skills"
        footer={
          <>
            <Button variant="default" onClick={() => setGhOpen(false)}>
              取消
            </Button>
            <Button onClick={handleGithubImport} disabled={importing || !ghForm.url.trim()}>
              {importing ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 导入中…
                </>
              ) : (
                <>
                  <Download className="h-4 w-4" /> 下载导入
                </>
              )}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">GitHub 链接或仓库名</label>
            <Input
              className="w-full"
              value={ghForm.url}
              onChange={(e) => setGhForm({ ...ghForm, url: e.target.value })}
              placeholder="https://github.com/owner/repo 或 owner/repo"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">描述(可选)</label>
            <Input
              className="w-full"
              value={ghForm.description}
              onChange={(e) => setGhForm({ ...ghForm, description: e.target.value })}
              placeholder="技能用途说明"
            />
          </div>
          <p className="text-caption text-faint-foreground">
            完整链接 / owner/repo / git@ SSH 地址均可。后端会尝试 git clone,失败则降级为登记。
          </p>
        </div>
      </Modal>

      {/* 新增/编辑大模型弹窗（复用同一 Modal，editingModelId 区分） */}
      <Modal
        open={modelOpen}
        onClose={() => { setModelOpen(false); setEditingModelId(null); }}
        title={editingModelId != null ? "编辑大模型配置" : "新增大模型配置"}
        footer={
          <>
            <Button variant="default" onClick={() => { setModelOpen(false); setEditingModelId(null); }}>
              取消
            </Button>
            <Button onClick={handleSaveModel} disabled={savingModel || !canSaveModel}>
              {savingModel ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">配置名称</label>
            <Input
              className="w-full"
              value={modelForm.name}
              onChange={(e) => setModelForm({ ...modelForm, name: e.target.value })}
              placeholder="如:默认 GPT-4o"
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">提供商</label>
            <Select
              className="w-full"
              value={modelForm.provider}
              onChange={(e) => handleProviderChange(e.target.value)}
            >
              {(providers ?? []).map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">模型名称</label>
            <div className="flex items-center gap-2">
              <Input
                className="min-w-0 flex-1"
                list="llm-model-options"
                value={modelForm.model}
                onChange={(e) => setModelForm({ ...modelForm, model: e.target.value })}
                placeholder={currentPreset ? `如:${currentPreset.model_example}` : "如:gpt-4o"}
              />
              <Button
                type="button"
                variant="default"
                onClick={handleDiscoverModels}
                disabled={loadingModels || !modelForm.base_url.trim() || !canProbe}
                title="从 API 获取模型"
              >
                {loadingModels ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
                获取模型
              </Button>
            </div>
            <datalist id="llm-model-options">
              {modelOptions.map((model) => <option key={model} value={model} />)}
            </datalist>
            {modelOptions.length > 0 && (
              <p className="mt-1.5 text-caption text-muted-foreground">已获取 {modelOptions.length} 个模型，可从输入框补全选择。</p>
            )}
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">API 地址(必填)</label>
            <Input
              className="w-full"
              value={modelForm.base_url}
              onChange={(e) => setModelForm({ ...modelForm, base_url: e.target.value })}
              onBlur={() => runProviderMatch()}
              placeholder={currentPreset?.base_url || "https://api.example.com/v1"}
            />
            {matchHint && (
              <p className="mt-1.5 text-caption text-muted-foreground">
                {matching ? "检测中…" : `检测到：${matchHint.label}（${matchHint.by}）`}
              </p>
            )}
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">API Key(必填)</label>
            <Input
              className="w-full"
              type="password"
              value={modelForm.api_key}
              onChange={(e) => setModelForm({ ...modelForm, api_key: e.target.value })}
              onBlur={() => runProviderMatch()}
              placeholder={
                editingModelId != null
                  ? "留空保留原 Key"
                  : "sk-..."
              }
            />
            {needKeyForProbe && (
              <p className="mt-1.5 text-caption text-warning">
                API 地址已改到其它站点：已保存的 Key 只能探测原地址，要获取模型/查询用量请重填 API
                Key（只改地址直接保存不受影响，原 Key 会保留）。
              </p>
            )}          </div>
          {/* §3.1 反查供应商：只填地址/Key/认证字段/api 格式也能定位供应商，改这两项即刻反查 */}
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">认证字段</label>
              <Select
                className="w-full"
                value={modelForm.auth_header}
                onChange={(e) => handleShapeChange("auth_header", e.target.value)}
              >
                {authHeaderOptions.map((v) => (
                  <option key={v} value={v}>
                    {AUTH_HEADER_LABELS[v] ?? v}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">API 格式</label>
              <Select
                className="w-full"
                value={modelForm.api_format}
                onChange={(e) => handleShapeChange("api_format", e.target.value)}
              >
                {apiFormatOptions.map((v) => (
                  <option key={v} value={v}>
                    {API_FORMAT_LABELS[v] ?? v}
                  </option>
                ))}
              </Select>
            </div>
            <p className="text-caption text-faint-foreground sm:col-span-2">
              不确定供应商时按接口形态填这两项，平台据此反查并套用对应供应商预设；都对不上则按 OpenAI
              兼容通用形态兜底。运行期实际用的认证头与格式由套用后的供应商决定。
            </p>
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">自定义 User-Agent(可选)</label>
            <Input
              className="w-full"
              value={modelForm.user_agent}
              onChange={(e) => setModelForm({ ...modelForm, user_agent: e.target.value })}
              placeholder="留空使用 Prism/1.0"
            />
          </div>
          <div className="flex items-center justify-between gap-4">
            <div>
              <span className="text-small text-muted-foreground">开启用量查询</span>
              <p className="mt-0.5 text-caption text-faint-foreground">按供应商提供的兼容接口查询 Key 余额/额度。</p>
            </div>
            <Switch
              label="开启用量查询"
              checked={modelForm.usage_query_enabled}
              onChange={(v) => setModelForm({ ...modelForm, usage_query_enabled: v })}
            />
          </div>
          {modelForm.usage_query_enabled && (
            <div className="flex items-center justify-between rounded-md border border-border bg-muted/30 px-3 py-2">
              <span className="text-caption text-muted-foreground">保存后可从配置列表查询；也可先测试当前配置。</span>
              <Button
                type="button"
                size="sm"
                variant="default"
                onClick={handleQueryFormUsage}
                disabled={usageQueryingId === "form" || !modelForm.base_url.trim() || !canProbe}
              >
                {usageQueryingId === "form" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Gauge className="h-3.5 w-3.5" />}
                查询用量
              </Button>
            </div>
          )}
          <div className="flex items-center justify-between">
            <span className="text-small text-muted-foreground">设为默认模型</span>
            <Switch
              label="设为默认模型"
              checked={modelForm.is_default}
              onChange={(v) => setModelForm({ ...modelForm, is_default: v })}
            />
          </div>
        </div>
      </Modal>

      <Modal
        open={usageDialog != null}
        onClose={() => setUsageDialog(null)}
        title={usageDialog ? `${usageDialog.name} · 用量` : "用量查询"}
        footer={
          <Button variant="default" onClick={() => setUsageDialog(null)}>
            关闭
          </Button>
        }
      >
        {usageDialog && (
          <div className="space-y-4">
            <div>
              <div className="text-caption text-muted-foreground">查询接口</div>
              <div className="mt-1 break-all font-mono text-small text-foreground">{usageDialog.result.endpoint}</div>
            </div>
            {Object.keys(usageDialog.result.summary).length > 0 && (
              <dl className="grid grid-cols-2 gap-x-6 gap-y-3 border-y border-border py-4">
                {Object.entries(usageDialog.result.summary).map(([key, value]) => (
                  <div key={key}>
                    <dt className="text-caption text-muted-foreground">{key}</dt>
                    <dd className="mt-0.5 break-words text-body font-medium text-foreground">
                      {typeof value === "object" ? JSON.stringify(value) : String(value)}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
            <details>
              <summary className="cursor-pointer text-small text-muted-foreground">查看原始响应</summary>
              <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 p-3 font-mono text-caption text-foreground">
                {JSON.stringify(usageDialog.result.raw, null, 2)}
              </pre>
            </details>
          </div>
        )}
      </Modal>
    </div>
  );
}
