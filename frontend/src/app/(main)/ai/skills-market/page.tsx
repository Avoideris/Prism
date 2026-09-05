"use client";

import { useEffect, useRef, useState } from "react";
import { Download, Github, Upload, Trash2, Pencil, Star, Cpu, Plus, Loader2, CheckCircle2, RefreshCw, ArrowUp, ArrowDown, AlertTriangle, Shuffle, ArrowUpCircle } from "lucide-react";
import { PageHeader, Button, Modal, Input, Select, Switch, Tabs, StatusBadge, EmptyState, SectionLabel, Table, type Column } from "@/components/ui";
import {
  useSkills,
  importSkillFromGithub,
  importSkillLocal,
  deleteSkill,
  batchDeleteSkills,
  checkSkillUpdates,
  updateSkill,
  useLLMConfigs,
  useLLMProviders,
  matchLLMProvider,
  discoverLLMModels,
  createLLMConfig,
  updateLLMConfig,
  deleteLLMConfig,
  reorderLLMConfigs,
  setDefaultLLMConfig,
  importCCSwitch,
  type SkillItem,
  type LLMConfigItem,
  type LLMProviderPreset,
  type CCSwitchPreview,
} from "@/lib/hooks";

/** 检查时间只显示到分钟。后端给的是 UTC ISO 串，交给浏览器按本地时区渲染。 */
function formatCheckedAt(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const today = new Date();
  const sameDay =
    d.getFullYear() === today.getFullYear() &&
    d.getMonth() === today.getMonth() &&
    d.getDate() === today.getDate();
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  // 当天只给时分，隔天要带日期——否则"检查于 09:30"看不出是哪天的事
  return sameDay ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}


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
  // 「获取模型」时后端换认证头才探通的提示：说明当前供应商形态发错了头（黑与白那类中转网关只认 Bearer）
  const [authHint, setAuthHint] = useState("");
  // 故障转移顺序调整中 / pending 技能重试导入中
  const [reordering, setReordering] = useState(false);
  const [retryingSkillId, setRetryingSkillId] = useState<number | null>(null);
  // 检查更新：探测中 / 单条更新中 / 本次探测的结果摘要与逐条失败原因。
  // 失败原因只存在内存里——它是"这一次网络怎么样"，不是技能的属性，刷新页面就该消失。
  const [checkingUpdates, setCheckingUpdates] = useState(false);
  const [updatingSkillId, setUpdatingSkillId] = useState<number | null>(null);
  const [checkSummary, setCheckSummary] = useState("");
  const [probeErrors, setProbeErrors] = useState<Record<number, string>>({});

  // §3.1 从 cc-switch 导入：两段式（先预览再落库）
  const [ccOpen, setCcOpen] = useState(false);
  const [ccPath, setCcPath] = useState("");
  const [ccPreview, setCcPreview] = useState<CCSwitchPreview | null>(null);
  const [ccPicked, setCcPicked] = useState<Set<string>>(new Set());
  const [ccProxy, setCcProxy] = useState(false);
  const [ccOverwrite, setCcOverwrite] = useState(false);
  const [ccBusy, setCcBusy] = useState(false);
  const [ccError, setCcError] = useState("");
  const [ccDone, setCcDone] = useState("");

  const currentPreset = providers?.find((p) => p.value === modelForm.provider);
  // 形态下拉的选项直接从后端预设去重，新增供应商带来的新标识自动出现在下拉里
  const authHeaderOptions = uniqueShapes(providers, "auth_header", ["bearer", "x-api-key"]);
  const apiFormatOptions = uniqueShapes(providers, "api_format", [
    "chat/completions",
    "v1/messages",
  ]);
  // 运行期真正生效的形态：认证字段 / api 格式两个下拉都**不入库**，请求怎么发只看选中的供应商预设。
  // 所以这里把预设的形态显式回显出来——用户选了 x-api-key 却落到一个发 Bearer 的供应商上时，
  // 界面必须说清楚，不然只能从远端的 401「无效的令牌」去猜（黑与白那类中转网关正是这样踩坑的）。
  const runtimeShape = currentPreset
    ? {
        auth: AUTH_HEADER_LABELS[currentPreset.auth_header ?? ""] ?? currentPreset.auth_header ?? "",
        format: API_FORMAT_LABELS[currentPreset.api_format ?? ""] ?? currentPreset.api_format ?? "",
      }
    : null;
  const shapeMismatch = Boolean(
    currentPreset &&
      (currentPreset.auth_header !== modelForm.auth_header ||
        currentPreset.api_format !== modelForm.api_format),
  );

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
    is_default: false,
    auth_header: "bearer",
    api_format: "chat/completions",
  };

  function openCreateModel() {
    setEditingModelId(null);
    setEditingHasKey(false);
    setModelOptions([]);
    setAuthHint("");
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
    setAuthHint("");
    // 认证字段 / api 格式不入库：编辑时按该配置的 provider 预设回显，与运行期实际行为一致
    const preset = providers?.find((p) => p.value === m.provider);
    setModelForm({
      name: m.name,
      provider: m.provider,
      model: m.model,
      base_url: m.base_url ?? "",
      api_key: "", // 留空 = 后端保留原 key
      user_agent: m.user_agent ?? "",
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
      setAuthHint("");
      setModelForm(EMPTY_MODEL_FORM);
    } catch (e) {
      alert("保存失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSavingModel(false);
    }
  }

  // 探测（获取模型）会把 Key 塞进请求头发给这里填的地址。已存 Key 从不回显，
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
    setAuthHint("");
    try {
      const result = await discoverLLMModels({
        config_id: editingModelId ?? undefined,
        provider: modelForm.provider,
        base_url: modelForm.base_url.trim(),
        api_key: modelForm.api_key.trim() || undefined,
        user_agent: modelForm.user_agent.trim() || undefined,
      });
      setModelOptions(result.models);
      setAuthHint(result.auth_hint ?? "");
      if (!modelForm.model.trim() && result.models.length > 0) {
        setModelForm((form) => ({ ...form, model: result.models[0] }));
      }
    } catch (e) {
      alert("获取模型失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setLoadingModels(false);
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

  /** 检查远端是否有新版本。后端按仓库去重探测，所以耗时看仓库数而不是技能数。 */
  async function handleCheckUpdates() {
    setCheckingUpdates(true);
    setCheckSummary("");
    try {
      const data = await checkSkillUpdates();
      const errs: Record<number, string> = {};
      for (const item of data.items) {
        if (item.error) errs[item.id] = item.error;
      }
      setProbeErrors(errs);
      if (data.checked === 0) {
        setCheckSummary("没有可检查的技能：只有从 GitHub 导入的技能才能比对远端版本。");
      } else {
        // 三个数都要说：仓库数解释了为什么比技能数少、失败数解释了为什么有的行没结论
        const parts = [`检查了 ${data.repos} 个仓库共 ${data.checked} 个技能`];
        parts.push(data.outdated > 0 ? `${data.outdated} 个有新版本` : "都是最新的");
        if (data.failed > 0) parts.push(`${data.failed} 个仓库没探通（原因见对应行）`);
        setCheckSummary(parts.join("，") + "。");
      }
    } catch (e) {
      setCheckSummary("检查失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setCheckingUpdates(false);
    }
  }

  /** 更新单个技能。整目录替换做不到只换子目录，所以同仓库的其它技能会被连带重装——确认框必须讲明。 */
  async function handleUpdateSkill(s: SkillItem) {
    const siblings = (skills ?? []).filter(
      (o) => o.id !== s.id && o.source_url && o.source_url === s.source_url,
    );
    const warn =
      siblings.length > 0
        ? `\n\n注意：更新会重新下载整个仓库，同仓库的另外 ${siblings.length} 个技能（${siblings
            .map((o) => o.name)
            .join("、")}）也会一起被重装。`
        : "";
    if (!confirm(`更新技能「${s.name}」到远端最新版本?${warn}\n\n原目录会先备份成 .backup 再替换。`)) return;

    setUpdatingSkillId(s.id);
    try {
      const { message, data } = await updateSkill(s.id);
      const extra = data.also_reinstalled.length
        ? `\n连带重装：${data.also_reinstalled.join("、")}`
        : "";
      if (data.updated) {
        const short = (v: string | null) => (v ? v.slice(0, 7) : "未知");
        alert(`已更新：${short(data.from)} → ${short(data.to)}${extra}`);
      } else {
        // 重装成功但 sha 没变：说明本来就是最新的，不能报"已更新"骗人
        alert(`${message || "已重新安装"}（版本没有变化，本来就是最新的）${extra}`);
      }
      setProbeErrors((prev) => {
        const next = { ...prev };
        delete next[s.id];
        return next;
      });
    } catch (e) {
      alert("更新失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUpdatingSkillId(null);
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

  // ---------- cc-switch 导入 ----------
  function openCcImport() {
    setCcOpen(true);
    setCcPreview(null);
    setCcPicked(new Set());
    setCcProxy(false);
    setCcOverwrite(false);
    setCcError("");
    setCcDone("");
    void runCcPreview("");
  }

  /** 预览。默认勾选所有"可导入"的条目——已存在与需处理的不预勾，避免一路点确定就覆盖掉现有配置。 */
  async function runCcPreview(path: string) {
    setCcBusy(true);
    setCcError("");
    setCcDone("");
    try {
      const { data } = await importCCSwitch({ path, dry_run: true });
      setCcPreview(data);
      setCcPicked(new Set(data.items.filter((i) => i.status === "new").map((i) => i.ref)));
    } catch (e) {
      setCcPreview(null);
      setCcError(e instanceof Error ? e.message : "读取 cc-switch 失败");
    } finally {
      setCcBusy(false);
    }
  }

  async function handleCcImport() {
    if (!ccPreview) return;
    setCcBusy(true);
    setCcError("");
    try {
      const { message, data } = await importCCSwitch({
        path: ccPath,
        dry_run: false,
        selected: Array.from(ccPicked),
        include_proxy: ccProxy,
        on_conflict: ccOverwrite ? "update" : "skip",
      });
      setCcPreview(data);
      setCcDone(message);
    } catch (e) {
      setCcError(e instanceof Error ? e.message : "导入失败");
    } finally {
      setCcBusy(false);
    }
  }

  function toggleCcPick(ref: string) {
    setCcPicked((prev) => {
      const next = new Set(prev);
      if (next.has(ref)) next.delete(ref);
      else next.add(ref);
      return next;
    });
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
    {
      // 版本列显示 commit 而非 version：version 字段后端从来没写过值，
      // 而 clone 下来的 .git 一直在磁盘上，commit sha 是唯一真实可得的基线。
      key: "version_state",
      title: "版本",
      width: "230px",
      render: (s) => {
        if (s.source !== "github") {
          // 本地导入没有远端可比，明说出来，免得用户以为是"检查失败"
          return <span className="text-caption text-faint-foreground">本地导入</span>;
        }
        const err = probeErrors[s.id];
        const short = s.commit_sha ? s.commit_sha.slice(0, 7) : null;
        return (
          <span className="inline-flex max-w-[230px] flex-col items-start gap-0.5">
            {s.update_available ? (
              <span className="inline-flex items-center gap-1 rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-caption text-warning">
                <ArrowUpCircle className="h-3 w-3" /> 有新版本
              </span>
            ) : s.last_checked_at ? (
              <span className="text-caption text-faint-foreground">
                已是最新 · 检查于 {formatCheckedAt(s.last_checked_at)}
              </span>
            ) : null}
            {short ? (
              <span className="font-mono text-caption text-muted-foreground" title={s.commit_sha ?? undefined}>
                {short}
                {s.update_available && s.remote_sha ? ` → ${s.remote_sha.slice(0, 7)}` : ""}
              </span>
            ) : null}
            {err ? (
              // 探测失败原因整段可见：这里写的是网络/仓库分类结论 + 下一步做法，截断等于没写
              <span className="max-w-full whitespace-pre-wrap break-words text-caption text-warning">
                {err}
              </span>
            ) : null}
          </span>
        );
      },
    },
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
      width: "140px",
      render: (s) => (
        <span className="flex items-center gap-2">
          {s.update_available ? (
            <button
              onClick={() => handleUpdateSkill(s)}
              disabled={updatingSkillId === s.id}
              className="text-warning transition-colors hover:text-foreground disabled:opacity-40"
              aria-label="更新到最新版本"
              title="更新到最新版本（会重装整个仓库）"
            >
              {updatingSkillId === s.id ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <ArrowUpCircle className="h-4 w-4" />
              )}
            </button>
          ) : null}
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
      // 名称是用户自己起的、也是新增/编辑弹窗里的必填项，列表却一直没显示它：
      // 遇到同供应商多条中转配置时，行与行只能靠 Base URL 分辨，自己起的备注名完全看不见。
      key: "name",
      title: "名称",
      render: (m) => (
        <span className="flex max-w-[220px] items-center gap-1.5 font-medium text-foreground">
          <Cpu className="h-4 w-4 shrink-0 text-faint-foreground" />
          <span className="min-w-0 truncate" title={m.name}>
            {m.name || "—"}
          </span>
          {m.source === "cc-switch" && (
            // 打来源标：重复导入时能一眼看出哪些行是 cc-switch 带进来的，
            // 也提醒"改了这行不会回写 cc-switch"——两边是各自独立的副本
            <span className="shrink-0 rounded border border-border px-1 text-caption text-faint-foreground">
              cc-switch
            </span>
          )}
        </span>
      ),
    },
    {
      key: "provider",
      title: "提供商",
      render: (m) => <span className="text-muted-foreground">{m.provider}</span>,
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
    { key: "enabled", title: "状态", width: "110px", render: (m) => <StatusBadge status={m.enabled ? "通过" : "待执行"} /> },
    {
      key: "actions",
      title: "",
      width: "120px",
      render: (m) => (
        <span className="flex items-center gap-1">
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
            <Button variant="default" onClick={handleCheckUpdates} disabled={checkingUpdates}>
              {checkingUpdates ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="h-4 w-4" />
              )}
              {checkingUpdates ? "正在检查…" : "检查更新"}
            </Button>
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
          {checkSummary && (
            // 检查结果摘要单独一行：逐条状态在表格里，这里回答"这一次到底跑了什么"
            <div
              className="rounded-lg border border-border bg-muted/30 px-4 py-2.5 text-small text-muted-foreground"
              role="status"
              aria-live="polite"
            >
              {checkSummary}
            </div>
          )}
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
                <div className="flex items-center gap-2">
                  <Button variant="default" size="sm" onClick={openCcImport}>
                    <Shuffle className="h-3.5 w-3.5" /> 从 cc-switch 导入
                  </Button>
                  <Button size="sm" onClick={openCreateModel}>
                    <Plus className="h-3.5 w-3.5" /> 新增模型
                  </Button>
                </div>
              }
            />
          ) : (
            <>
              <SectionLabel
                index="配置"
                title="大模型配置列表"
                action={
                  <div className="flex items-center gap-2">
                    <Button variant="default" size="sm" onClick={openCcImport}>
                      <Shuffle className="h-3.5 w-3.5" /> 从 cc-switch 导入
                    </Button>
                    <Button size="sm" onClick={openCreateModel}>
                      <Plus className="h-3.5 w-3.5" /> 新增模型
                    </Button>
                  </div>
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
            {authHint && (
              <p className="mt-1.5 text-caption text-warning">{authHint}</p>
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
                API 地址已改到其它站点：已保存的 Key 只能探测原地址，要获取模型请重填 API
                Key（只改地址直接保存不受影响，原 Key 会保留）。
              </p>
            )}
          </div>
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
              这两项只是「反查供应商」的输入，本身不入库：不确定供应商时按接口形态填，平台据此套用对应
              供应商预设，都对不上就按 OpenAI 兼容通用形态兜底。运行期实际发哪个认证头、请求哪个路径，
              全看上面选中的供应商
              {runtimeShape ? ` —— 当前「${currentPreset?.label}」发 ${runtimeShape.auth}，请求 ${runtimeShape.format}` : ""}。
            </p>
            {shapeMismatch && runtimeShape && (
              <p className="text-caption text-warning sm:col-span-2">
                这两项与供应商「{currentPreset?.label}」的实际形态不一致，说明本次反查没命中别的供应商：
                保存后仍会按 {runtimeShape.auth}、{runtimeShape.format} 发请求。要真正换形态，请改上面的
                「供应商」下拉。
              </p>
            )}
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

      {/* cc-switch 导入弹窗（§3.1）：预览 → 勾选 → 导入，Key 全程只显示掩码 */}
      <Modal
        open={ccOpen}
        onClose={() => setCcOpen(false)}
        title="从 cc-switch 导入大模型配置"
        width="max-w-3xl"
        footer={
          <>
            <Button variant="default" onClick={() => setCcOpen(false)}>
              关闭
            </Button>
            <Button
              onClick={handleCcImport}
              disabled={ccBusy || !ccPreview || (ccPicked.size === 0 && !ccProxy)}
            >
              {ccBusy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" /> 处理中…
                </>
              ) : (
                <>
                  <Download className="h-4 w-4" /> 导入所选 {ccPicked.size} 项
                </>
              )}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              cc-switch 数据文件（留空自动找 ~/.cc-switch/cc-switch.db）
            </label>
            <div className="flex items-center gap-2">
              <Input
                className="w-full"
                value={ccPath}
                onChange={(e) => setCcPath(e.target.value)}
                placeholder="C:\Users\你\.cc-switch\cc-switch.db 或 config.json"
              />
              <Button variant="default" onClick={() => void runCcPreview(ccPath)} disabled={ccBusy}>
                重新读取
              </Button>
            </div>
            {/* 明说只读：cc-switch 是用户切模型的命门，得让人放心点这个按钮 */}
            <p className="mt-1.5 text-caption text-faint-foreground">
              只读打开，不会修改 cc-switch 的任何数据。目前支持 claude 与 openclaw 两类条目。
            </p>
          </div>

          {/* 这条警告不能省：导入等于把中转密钥复制成第二份，用户有权在点之前知道 */}
          <div className="flex gap-2 rounded-lg border border-warning/30 bg-warning/8 px-3 py-2.5 text-caption text-foreground">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
            <span>
              导入后，密钥将复制到 Prism 数据库（明文存储）。cc-switch 里后续改了密钥不会自动同步过来，
              需要重新导入；在 Prism 删除配置也不影响 cc-switch。
            </span>
          </div>

          {ccError && (
            <p className="rounded-lg bg-destructive/8 px-3 py-2 text-small text-destructive">{ccError}</p>
          )}
          {ccDone && (
            <p className="rounded-lg bg-success/8 px-3 py-2 text-small text-success">{ccDone}</p>
          )}

          {ccBusy && !ccPreview ? (
            <div className="flex items-center justify-center py-10 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 读取中…
            </div>
          ) : ccPreview ? (
            <>
              <div className="max-h-72 overflow-auto rounded-lg border border-border">
                {/* min-w 是给窄屏的：不给的话 4 列会被挤成每列三四个字宽，地址和原因全折成竖条。
                    外层 overflow-auto 会把它变成"框内横向滑动"，不会顶出页面级横向溢出。 */}
                <table className="w-full min-w-[560px] text-small">
                  <thead className="sticky top-0 bg-muted/60 text-caption text-muted-foreground">
                    <tr>
                      <th className="w-8 px-2 py-2" />
                      <th className="px-2 py-2 text-left">名称 / 来源</th>
                      <th className="px-2 py-2 text-left">模型</th>
                      <th className="px-2 py-2 text-left">地址 / 密钥</th>
                      <th className="px-2 py-2 text-left">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ccPreview.items.map((item) => {
                      const pickable = item.status !== "needs_review";
                      return (
                        <tr key={item.ref} className="border-t border-border align-top">
                          <td className="px-2 py-2">
                            <input
                              type="checkbox"
                              className="accent-foreground"
                              aria-label={`选择 ${item.name}`}
                              checked={ccPicked.has(item.ref)}
                              disabled={!pickable}
                              onChange={() => toggleCcPick(item.ref)}
                            />
                          </td>
                          <td className="px-2 py-2">
                            <div className="font-medium text-foreground">{item.name}</div>
                            <div className="text-caption text-faint-foreground">
                              {item.app_type}
                              {item.in_failover_queue && " · 在转移队列"}
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-2 py-2 text-muted-foreground">
                            {item.model || "—"}
                          </td>
                          <td className="px-2 py-2">
                            <div className="break-all text-muted-foreground">{item.base_url || "—"}</div>
                            {/* 只显示后端给的掩码串，前端从头到尾拿不到明文 */}
                            <div className="text-caption text-faint-foreground">
                              {item.key_masked || "未填密钥"}
                            </div>
                          </td>
                          <td className="px-2 py-2">
                            <span
                              className={
                                item.status === "new"
                                  ? "text-success"
                                  : item.status === "exists"
                                    ? "text-muted-foreground"
                                    : "text-warning"
                              }
                            >
                              {item.status === "new"
                                ? "可导入"
                                : item.status === "exists"
                                  ? "已存在"
                                  : "需处理"}
                            </span>
                            {item.reason && (
                              <div className="text-caption text-faint-foreground">{item.reason}</div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-caption text-muted-foreground">
                共 {ccPreview.counts.total} 条：可导入 {ccPreview.counts.new}、已存在{" "}
                {ccPreview.counts.exists}、需处理 {ccPreview.counts.needs_review}。
                导入项排在手工配置之后，不会顶掉你已排好的转移顺序，也不会改动默认模型。
              </p>
              {/* 收窄掉的条目要如实报数：cc-switch 里往往还有 codex/gemini，
                  不说一声用户会以为平台读漏了，转头去查"为什么少了几条" */}
              {ccPreview.skipped_app_types && Object.keys(ccPreview.skipped_app_types).length > 0 && (
                <p className="text-caption text-faint-foreground">
                  另有{" "}
                  {Object.entries(ccPreview.skipped_app_types)
                    .map(([type, n]) => `${type} ${n} 条`)
                    .join("、")}
                  未列出：这些走的不是 Anthropic Messages 协议，Prism 暂无对应调用分支。
                </p>
              )}

              <div className="space-y-3 rounded-lg border border-border px-3 py-2.5">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <div className="text-small text-foreground">覆盖已存在的同名/同地址配置</div>
                    <div className="text-caption text-faint-foreground">
                      关闭时「已存在」的条目直接跳过；打开则用 cc-switch 的地址、模型与密钥更新它们。
                    </div>
                  </div>
                  <Switch label="覆盖已存在" checked={ccOverwrite} onChange={setCcOverwrite} />
                </div>
                <div className="flex items-center justify-between gap-4 border-t border-border pt-3">
                  <div>
                    <div className="text-small text-foreground">同时加入 cc-switch 本地代理作为底座</div>
                    <div className="text-caption text-faint-foreground">
                      {ccPreview.proxy.available
                        ? `走 ${ccPreview.proxy.base_url}，由 cc-switch 统一记账并做上游切换。`
                        : "未在 cc-switch 中找到 claude 的代理配置。"}
                    </div>
                    {/* 两个开关只要有一个没开，代理端口就是拒连——必须把原因摆出来，
                        否则用户加完这条配置只会看到「模型调用失败」，查不到症结 */}
                    {ccPreview.proxy.available && !ccPreview.proxy.running && (
                      <div className="mt-1 flex gap-1.5 text-caption text-warning">
                        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                        <span>{ccPreview.proxy.reason}</span>
                      </div>
                    )}
                  </div>
                  <Switch
                    label="加入本地代理"
                    checked={ccProxy}
                    onChange={setCcProxy}
                    disabled={!ccPreview.proxy.available}
                  />
                </div>
              </div>
            </>
          ) : null}
        </div>
      </Modal>
    </div>
  );
}
