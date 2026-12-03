"use client";

/**
 * 大模型配置区（Skills 市场第二个标签页的全部内容）：新增/编辑弹框（含供应商
 * 反查与模型探测）、故障转移顺序表、默认模型。从页面抽离——状态与请求全部
 * 内聚在本组件；cc-switch 导入按钮通过 onOpenCcImport 交给页面开弹框。
 */
import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useRef, useState } from "react";
import { ArrowDown, ArrowUp, BarChart3, CheckCircle2, Cpu, Eye, EyeOff, Loader2, Pencil, Plus, RefreshCw, Shuffle, Star, Trash2, Wand2 } from "lucide-react";
import { apiErrorMessage } from "@/lib/api";
import { error as toastError, success as toastSuccess } from "@/lib/toast";
import {
  useLLMConfigs,
  useLLMProviders,
  createLLMConfig,
  updateLLMConfig,
  deleteLLMConfig,
  reorderLLMConfigs,
  setDefaultLLMConfig,
  matchLLMProvider,
  discoverLLMModels,
  resolveModelPrice,
  autoDetectProvider,
  type LLMConfigItem,
  type LLMProviderPreset,
} from "@/lib/hooks";
import {
  Button,
  EmptyState,
  Input,
  Modal,
  SectionLabel,
  Select,
  StatusBadge,
  Switch,
  Table,
  type Column,
} from "@/components/ui";
import { AiUsagePanel } from "@/app/(main)/ai/usage/UsagePanel";

const AUTH_HEADER_LABELS: Record<string, string> = {
  bearer: "Authorization: Bearer <key>",
  "x-api-key": "x-api-key: <key>",
};
const API_FORMAT_LABELS: Record<string, string> = {
  // 用间隔号而非全角括号：下拉宽度有限，全角括号会把 Anthropic 挤掉一截
  "chat/completions": "chat/completions · OpenAI 兼容",
  "v1/messages": "v1/messages · Anthropic",
};
/** 从供应商预设里去重取某个形态字段的值域；预设还没加载时用兜底值，下拉不会是空的。 */
function uniqueShapes(
  presets: LLMProviderPreset[] | undefined,
  field: "auth_header" | "api_format",
  fallback: string[],
): string[] {
  const values = (presets ?? [])
    .map((p) => p[field])
    .filter((v): v is string => typeof v === "string" && v.length > 0);
  const seen = new Set(values);
  for (const v of fallback) seen.add(v);
  return Array.from(seen);
}

/** 探测地址与已存地址是否同一来源（主机一致即认，端口可变）。 */
function sameProbeOrigin(candidate: string, stored: string): boolean {
  try {
    return new URL(candidate).host === new URL(stored).host;
  } catch {
    return false;
  }
}

const MATCHED_BY_LABELS: Record<string, string> = {
  base_url: "按域名命中",
  api_key: "按 Key 形态命中",
  "auth+format": "按认证字段 + API 格式命中",
  auth_header: "按认证字段命中",
  api_format: "按 API 格式命中",
  fallback: "未识别（按通用兼容）",
};

/** 新增模型时的表单初值（auth_header/api_format 跟随 openai 预设）。 */
const EMPTY_MODEL_FORM = {
  name: "",
  provider: "openai",
  model: "",
  base_url: "",
  api_key: "",
  user_agent: "",
  max_tokens: "",
  price_input: "",
  price_output: "",
  is_default: false,
  auth_header: "bearer",
  api_format: "chat/completions",
};

/** 空串 = 未配置（Anthropic 调用层仍发 2048，OpenAI 兼容不传）。非法值当未配置。 */
function parseMaxTokens(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  if (!Number.isInteger(n) || n < 1 || n > 200000) return null;
  return n;
}

/** 单价（每 1M token）。空串 = 没配价（用量统计费用算 0）。非法/负值当没配价。 */
function parsePrice(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0) return null;
  return n;
}

export function LlmConfigSection({ onOpenCcImport }: { onOpenCcImport: () => void }) {
  const { data: llmConfigs } = useLLMConfigs();
  const { data: providers } = useLLMProviders();
  const [modelForm, setModelForm] = useState({
    name: "",
    provider: "openai",
    model: "",
    base_url: "",
    api_key: "",
    user_agent: "",
    max_tokens: "",
    price_input: "",
    price_output: "",
    is_default: false,
    // §3.1 反查供应商的输入项：认证字段 / api 格式。只用于反查匹配，
    // 匹配结果落在 provider 上（运行期的 protocol / 认证头由 provider 预设决定），故不入库。
    auth_header: "bearer",
    api_format: "chat/completions",
  });
  const [modelOpen, setModelOpen] = useState(false);
  const [editingModelId, setEditingModelId] = useState<number | null>(null);
  const [savingModel, setSavingModel] = useState(false);
  const [editingHasKey, setEditingHasKey] = useState(false);
  const [showApiKey, setShowApiKey] = useState(false);
  const [modelOptions, setModelOptions] = useState<string[]>([]);
  const [loadingModels, setLoadingModels] = useState(false);
  // 「获取模型」时后端换认证头才探通的提示：说明当前供应商形态发错了头（黑与白那类中转网关只认 Bearer）
  const [authHint, setAuthHint] = useState("");
  // 故障转移顺序调整中
  const [reordering, setReordering] = useState(false);
  // §3.1 反查供应商：按 base_url 失焦时反查并套用预设 + 命中提示
  const [matchHint, setMatchHint] = useState<{ label: string; by: string } | null>(null);
  const [matching, setMatching] = useState(false);
  // 用量统计弹窗
  const [usageOpen, setUsageOpen] = useState(false);
  // 自动获取单价进行中
  const [resolvingPrice, setResolvingPrice] = useState(false);
  // 自动检测供应商进行中 + 结果提示
  const [detecting, setDetecting] = useState(false);
  const [detectHint, setDetectHint] = useState("");

  /** 一键自动检测：按 base_url(+Key) 轮试 /models 端点，探通后套供应商 + 模型列表。 */
  async function handleAutoDetect() {
    if (!modelForm.base_url.trim()) {
      toastError("请先填 API 地址再自动检测");
      return;
    }
    setDetecting(true);
    setDetectHint("");
    setAuthHint("");
    try {
      const r = await autoDetectProvider({
        config_id: editingModelId ?? undefined,
        provider: modelForm.provider,
        base_url: modelForm.base_url.trim(),
        api_key: modelForm.api_key.trim() || undefined,
        user_agent: modelForm.user_agent.trim() || undefined,
      });
      const matchedPreset = providers?.find((p) => p.value === r.provider);
      const detectedShape = matchedPreset?.auth_header;
      setModelForm((f) => ({
        ...f,
        provider: r.provider,
        model: f.model.trim() || r.models[0] || f.model,
        auth_header: detectedShape ?? f.auth_header,
        api_format: matchedPreset?.api_format ?? f.api_format,
      }));
      setModelOptions(r.models);
      const byText = MATCHED_BY_LABELS[r.matched_by] ?? r.matched_by;
      setMatchHint({ label: r.provider_label, by: `自动检测 · ${byText} · 鉴权 ${r.auth_style}` });
      setDetectHint(
        `探通 ${r.endpoint} · ${r.models.length} 个模型` +
        (r.provider === "custom" ? " · 未识别出门户，按 OpenAI 兼容处理" : "")
      );
      toastSuccess(`检测成功：${r.provider_label}（${byText}）`);
    } catch (e) {
      setDetectHint("");
      toastError("自动检测失败：" + apiErrorMessage(e));
    } finally {
      setDetecting(false);
    }
  }

  async function autoResolvePrice() {
    const model = modelForm.model.trim();
    if (!model) {
      toastError("请先填模型名再自动获取单价");
      return;
    }
    setResolvingPrice(true);
    try {
      const r = await resolveModelPrice(model);
      if (!r.found) {
        toastError(r.message || "未找到该模型的单价，请手动填写");
        return;
      }
      setModelForm((f) => ({
        ...f,
        price_input: r.price_input != null ? String(r.price_input) : f.price_input,
        price_output: r.price_output != null ? String(r.price_output) : f.price_output,
      }));
      toastSuccess(`已匹配 ${r.matched}：输入 ${r.price_input ?? "—"} / 输出 ${r.price_output ?? "—"}（美元每 1M token）`);
    } catch (e) {
      toastError("获取单价失败：" + apiErrorMessage(e));
    } finally {
      setResolvingPrice(false);
    }
  }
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
  function openCreateModel() {
    setEditingModelId(null);
    setEditingHasKey(false);
    setShowApiKey(false);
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
    setShowApiKey(false);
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
      max_tokens: m.max_tokens != null ? String(m.max_tokens) : "",
      price_input: m.price_input != null ? String(m.price_input) : "",
      price_output: m.price_output != null ? String(m.price_output) : "",
      is_default: m.is_default,
      auth_header: preset?.auth_header ?? "bearer",
      api_format: preset?.api_format ?? "chat/completions",
    });
    setMatchHint(null);
    setModelOpen(true);
  }
  // 探测（获取模型）会把 Key 塞进请求头发给这里填的地址。已存 Key 从不回显，
  // 所以后端只允许它探测该配置自己的地址；地址换了主机就必须重填 Key，这里同步同一条规则。
  const savedBaseUrl =
    editingModelId != null
      ? (llmConfigs ?? []).find((m) => m.id === editingModelId)?.base_url ?? ""
      : "";
  // 换了主机（或新配置）→ 旧 Key 不可视为可用，探测/保存都要重填 Key
  const probeBlocked =
    editingModelId == null ||
    (savedBaseUrl !== "" && !sameProbeOrigin(modelForm.base_url, savedBaseUrl));
  const storedKeyUsable = editingModelId != null && Boolean(savedBaseUrl) && !probeBlocked;
  const needsKey = currentPreset?.requires_key !== false;
  const canProbe = !needsKey || Boolean(modelForm.api_key.trim()) || storedKeyUsable;
  const needKeyForProbe =
    needsKey && editingModelId != null && editingHasKey && !canProbe && Boolean(modelForm.base_url.trim());

  async function handleSaveModel() {
    if (
      !modelForm.name.trim() ||
      !modelForm.model.trim() ||
      !modelForm.base_url.trim() ||
      (needsKey && !editingModelId && !modelForm.api_key.trim()) ||
      (needsKey && editingModelId != null && !editingHasKey && !modelForm.api_key.trim())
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
        max_tokens: parseMaxTokens(modelForm.max_tokens),
        price_input: parsePrice(modelForm.price_input),
        price_output: parsePrice(modelForm.price_output),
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
      setShowApiKey(false);
      setModelOptions([]);
      setAuthHint("");
      setModelForm(EMPTY_MODEL_FORM);
    } catch (e) {
      toastError("保存失败:" + apiErrorMessage(e));
    } finally {
      setSavingModel(false);
    }
  }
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
      toastError("获取模型失败:" + apiErrorMessage(e));
    } finally {
      setLoadingModels(false);
    }
  }
  async function handleSetDefaultModel(m: LLMConfigItem) {
    if (m.is_default) return;
    try {
      await setDefaultLLMConfig(m.id);
    } catch (e) {
      toastError("设为默认失败：" + apiErrorMessage(e));
    }
  }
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
      toastError("调整顺序失败：" + apiErrorMessage(e));
    } finally {
      setReordering(false);
    }
  }
  async function handleDeleteModel(m: LLMConfigItem) {
    if (!confirm(`删除模型配置「${m.name}」?`)) return;
    try {
      await deleteLLMConfig(m.id);
    } catch {
      toastError("删除失败");
    }
  }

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
      key: "created_by_name",
      title: "创建人",
      // 系统配置（created_by=null）没有创建人，显示「系统」而不是留空
      render: (m) => (
        <span className="text-small text-muted-foreground">{m.created_by_name || "系统"}</span>
      ),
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
          {m.editable === false ? (
            // 后端 editable=false：既非本人（或系统配置），或没有 llm:manage。
            // 这里只做体验禁用——真正的边界在后端，点了也必然 403。
            <span className="text-small text-faint-foreground">只读</span>
          ) : (
            <>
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
              <button
                onClick={() => handleDeleteModel(m)}
                className="text-faint-foreground transition-colors hover:text-destructive"
                aria-label="删除"
                title="删除"
              >
                <Trash2 className="h-4 w-4" />
              </button>
            </>
          )}
        </span>
      ),
    },
  ];

  const editingModelRef = useRef(editingModelId); editingModelRef.current = editingModelId;
  async function bulkDeleteModel(m: LLMConfigItem) {
    await deleteLLMConfig(m.id);
    if (editingModelRef.current === m.id) { setModelOpen(false); setEditingModelId(null); }
  }
  const bulk = useBulkSelection((llmConfigs ?? []).filter((m) => m.editable !== false), "llm-configs");
  const setBulkEnabled = (m: LLMConfigItem, enabled: boolean) => updateLLMConfig(m.id, {
    name: m.name, provider: m.provider, model: m.model, base_url: m.base_url ?? "",
    user_agent: m.user_agent ?? "", is_default: m.is_default, priority: m.priority,
    max_tokens: m.max_tokens, price_input: m.price_input, price_output: m.price_output,
    enabled,
  });
  const llmWithId = (llmConfigs ?? []).map((m) => ({ ...m, id: m.id }));
  const hasModelKey = Boolean(modelForm.api_key.trim()) || (editingModelId != null && editingHasKey);
  const canSaveModel = Boolean(
    modelForm.name.trim() &&
    modelForm.model.trim() &&
    modelForm.base_url.trim() &&
    (!needsKey || hasModelKey)
  );

  return (
    <>
        <div className="space-y-5">
          {!llmConfigs || llmConfigs.length === 0 ? (
            <EmptyState
              title="暂无大模型配置,点击新增"
              action={
                <div className="flex items-center gap-2">
                  <Button variant="default" size="sm" onClick={onOpenCcImport}>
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
                    <Button variant="default" size="sm" onClick={() => setUsageOpen(true)}>
                      <BarChart3 className="h-3.5 w-3.5" /> 用量统计
                    </Button>
                    <Button variant="default" size="sm" onClick={onOpenCcImport}>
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
              <BulkToolbar selection={bulk} actions={[
                { label: "批量启用", eligible: (m) => m.editable !== false && !m.enabled, run: (m) => setBulkEnabled(m, true) },
                { label: "批量停用", eligible: (m) => m.editable !== false && m.enabled, confirm: "停用所选配置？使用这些配置的对话与向量化可能不可用。", run: (m) => setBulkEnabled(m, false) },
                { label: "批量删除", danger: true, eligible: (m) => m.editable !== false, confirm: "删除所选模型配置？此操作不可恢复。", run: bulkDeleteModel },
              ]} />
              <Table columns={modelColumns} data={llmWithId} selection={bulk} />
            </>
          )}
        </div>

      {/* 用量统计弹窗：复用 /ai/usage 页面主体（embedded 模式隐藏自带标题） */}
      <Modal
        open={usageOpen}
        onClose={() => setUsageOpen(false)}
        title="AI 用量统计"
        width="max-w-6xl"
      >
        <div className="max-h-[75vh] overflow-auto">
          <AiUsagePanel embedded />
        </div>
      </Modal>

      {/* 新增/编辑大模型弹窗（复用同一 Modal，editingModelId 区分） */}
      <Modal
        open={modelOpen}
        onClose={() => { setModelOpen(false); setEditingModelId(null); setShowApiKey(false); }}
        title={editingModelId != null ? "编辑大模型配置" : "新增大模型配置"}
        footer={
          <>
            <Button variant="default" onClick={() => { setModelOpen(false); setEditingModelId(null); setShowApiKey(false); }}>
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
            <div className="mb-1.5 flex items-center justify-between">
              <label className="block text-small text-muted-foreground">提供商</label>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={handleAutoDetect}
                disabled={detecting || !modelForm.base_url.trim() || !canProbe}
                title="按 base_url + Key 轮试 /models 端点，自动识别供应商并填入模型列表"
              >
                {detecting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wand2 className="h-3.5 w-3.5" />}
                自动检测
              </Button>
            </div>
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
            {detectHint && (
              <p className="mt-1 text-caption text-muted-foreground">{detectHint}</p>
            )}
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
            <label className="mb-1.5 block text-small text-muted-foreground">{needsKey ? "API Key(必填)" : "API Key(选填)"}</label>
            <div className="relative">
              <Input
                className="w-full pr-9"
                type={showApiKey ? "text" : "password"}
                value={modelForm.api_key}
                onChange={(e) => setModelForm({ ...modelForm, api_key: e.target.value })}
                onBlur={() => runProviderMatch()}
                autoComplete="off"
                placeholder={
                  editingModelId != null
                    ? "留空保留原 Key"
                    : "sk-..."
                }
              />
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 text-faint-foreground transition-colors hover:text-foreground"
                onClick={() => setShowApiKey((v) => !v)}
                aria-label={showApiKey ? "隐藏 API Key" : "显示 API Key"}
                title={showApiKey ? "隐藏 API Key" : "显示 API Key"}
              >
                {showApiKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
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
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">单轮生成上限 max_tokens(可选)</label>
            <Input
              className="w-full"
              type="number"
              min={1}
              max={200000}
              step={1}
              value={modelForm.max_tokens}
              onChange={(e) => setModelForm({ ...modelForm, max_tokens: e.target.value })}
              placeholder="如:8192 或 16384"
            />
            <p className="mt-1.5 text-caption text-muted-foreground">
              留空则不覆盖供应商默认。Anthropic 未填时仍发 2048；长列表/长文建议填 8192 或 16384。
            </p>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-small text-muted-foreground">模型单价</span>
            <Button
              variant="default"
              size="sm"
              onClick={autoResolvePrice}
              disabled={resolvingPrice || !modelForm.model.trim()}
            >
              {resolvingPrice ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              自动获取
            </Button>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">输入单价(可选)</label>
              <Input
                className="w-full"
                type="number"
                min={0}
                step="any"
                value={modelForm.price_input}
                onChange={(e) => setModelForm({ ...modelForm, price_input: e.target.value })}
                placeholder="每 100 万 token，如 2.5"
              />
            </div>
            <div>
              <label className="mb-1.5 block text-small text-muted-foreground">输出单价(可选)</label>
              <Input
                className="w-full"
                type="number"
                min={0}
                step="any"
                value={modelForm.price_output}
                onChange={(e) => setModelForm({ ...modelForm, price_output: e.target.value })}
                placeholder="每 100 万 token，如 10"
              />
            </div>
          </div>
          <p className="-mt-2 text-caption text-faint-foreground">
            「自动获取」按模型名从公开价格表（LiteLLM）查美元单价填入；查不到就手填。单价按「每 100 万 token」计，用量统计据此算费用趋势；留空则费用计 0。
          </p>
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

    </>
  );
}
