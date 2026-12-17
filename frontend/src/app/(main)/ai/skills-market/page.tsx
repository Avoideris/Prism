"use client";

import { useBulkSelection, BulkToolbar, BulkCheckbox } from "@/components/ui/BulkActions";
import { useEffect, useMemo, useRef, useState } from "react";
import { Download, Github, Upload, Trash2, Pencil, Star, Cpu, Plus, Loader2, CheckCircle2, RefreshCw, ArrowUp, ArrowDown, AlertTriangle, Shuffle, ArrowUpCircle, ExternalLink, FileDown, ChevronDown, ChevronRight, FilePen, ClipboardList } from "lucide-react";
import { LlmConfigSection } from "@/components/skills/LlmConfigSection";
import { McpConfigSection } from "@/components/skills/McpConfigSection";
import { hasPerm, useAuth } from "@/lib/auth";
import { CcSwitchImportDialog } from "@/components/skills/CcSwitchImportDialog";
import { GithubImportDialog } from "@/components/skills/GithubImportDialog";
import { SkillEditDialog } from "@/components/skills/SkillEditDialog";
import { PageHeader, Button, Modal, Input, Select, Switch, Tabs, StatusBadge, EmptyState, SectionLabel, Table, Textarea, type Column } from "@/components/ui";
import {
  useSkills,
  importSkillFromGithub,
  importSkillLocal,
  deleteSkill,
  checkSkillUpdates,
  updateSkill,
  renameSkill,
  EXPORT_FORMAT_OPTIONS,
  useExportDefaultFormats,
  saveExportDefaultFormats,
  getSkillSourceNote,
  saveSkillSourceNote,
  getSkillRuns,
  type SkillRunItem,
  type SkillItem,
} from "@/lib/hooks";
import { success, error as toastError } from "@/lib/toast";
import { apiErrorMessage } from "@/lib/api";
import { skillSourceKey, skillSourceName, isGithubSourceKey, skillSourceUrl } from "@/lib/utils";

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
  const { user } = useAuth();
  // §3.3「大模型配置」页签按 llm:manage 收口：后端已断 ai:manage 别名，两边判据一致。
  const canManageLlm = hasPerm(user, "llm:manage");
  const canManageMcp = hasPerm(user, "mcp:manage");
  const [tab, setTab] = useState("installed");
  const [ghOpen, setGhOpen] = useState(false);
  const [runsOpen, setRunsOpen] = useState(false);
  const [runs, setRuns] = useState<SkillRunItem[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);

  const { data: skills, isLoading } = useSkills();
  // 全局默认导出格式（聊天完成后弹框的预勾选来源），本页勾选即存。
  const { data: exportDefault } = useExportDefaultFormats();
  // 技能编辑弹框：editingSkill 非 null = 打开。改名/改描述/导出覆盖内聚在 SkillEditDialog。
  const [editingSkill, setEditingSkill] = useState<SkillItem | null>(null);
  const [importProgress, setImportProgress] = useState<{ percent: number; label: string } | null>(null);
  const importTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const localFileRef = useRef<HTMLInputElement>(null);

  // 故障转移顺序调整中 / pending 技能重试导入中
  const [reordering, setReordering] = useState(false);
  const [retryingSkillId, setRetryingSkillId] = useState<number | null>(null);
  // 检查更新：探测中 / 单条更新中 / 本次探测的结果摘要与逐条失败原因。
  // 失败原因只存在内存里——它是"这一次网络怎么样"，不是技能的属性，刷新页面就该消失。
  const [checkingUpdates, setCheckingUpdates] = useState(false);
  const [updatingSkillId, setUpdatingSkillId] = useState<number | null>(null);
  const [checkSummary, setCheckSummary] = useState("");
  const [probeErrors, setProbeErrors] = useState<Record<number, string>>({});

  // §3.1 从 cc-switch 导入：弹窗已抽到 components/skills/CcSwitchImportDialog（open 控制挂载）
  const [ccOpen, setCcOpen] = useState(false);
  // 来源备注编辑弹窗：{来源分组键, 展示名}；保存走 saveSkillSourceNote
  const [noteEdit, setNoteEdit] = useState<{ key: string; name: string } | null>(null);
  const [noteDraft, setNoteDraft] = useState("");
  const [noteSaving, setNoteSaving] = useState(false);

  function openNoteEdit(key: string, name: string) {
    setNoteEdit({ key, name });
    setNoteDraft("");
    getSkillSourceNote(key)
      .then(setNoteDraft)
      .catch(() => setNoteDraft(""));
  }

  async function openRuns() {
    setRunsOpen(true); setRunsLoading(true);
    try { setRuns(await getSkillRuns()); }
    catch (e) { toastError("运行记录读取失败：" + (e instanceof Error ? e.message : "未知错误")); }
    finally { setRunsLoading(false); }
  }

  async function handleSaveNote() {
    if (!noteEdit) return;
    setNoteSaving(true);
    try {
      await saveSkillSourceNote(noteEdit.key, noteDraft.trim());
      success("来源备注已保存");
      setNoteEdit(null);
    } catch (e) {
      toastError(apiErrorMessage(e, "保存备注失败"));
    } finally {
      setNoteSaving(false);
    }
  }

  // 运行期真正生效的形态：认证字段 / api 格式两个下拉都**不入库**，请求怎么发只看选中的供应商预设。
  // 所以这里把预设的形态显式回显出来——用户选了 x-api-key 却落到一个发 Bearer 的供应商上时，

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

  /** §3.1 反查供应商：把用户填的 base_url / api_key / 认证字段 / api 格式一并交给后端匹配预设。
   *
   *  patch  —— 触发本次反查的那个字段的新值（setState 是异步的，不能等状态回读）。
   *  force  —— true 表示用户刚改了认证字段 / api 格式，这是对"接口长什么样"的明确声明，
   *            命中即套用；false（base_url 失焦）沿用保守规则：已手选非 custom 的供应商只提示不覆盖。
   *
   *  命中 fallback → 仅提示「未识别，按通用 OpenAI 兼容形态」，不动表单。 */
  /** GitHub 导入弹框的回调：只管进度条与真实导入，表单/开关状态归弹框。 */
  async function handleGithubImport(params: { url: string; description?: string; name?: string }) {
    beginImportProgress("github");
    try {
      await importSkillFromGithub(params.url, params.description, undefined, params.name);
      finishImportProgress();
    } catch (e) {
      failImportProgress();
      throw e instanceof Error ? e : new Error("导入失败");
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
      toastError("本地导入失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      e.target.value = "";
    }
  }

  async function handleDeleteSkill(s: SkillItem) {
    if (!confirm(`删除技能「${s.name}」?`)) return;
    try {
      await deleteSkill(s.id);
    } catch {
      toastError("删除失败");
    }
  }







  // 探测（获取模型）会把 Key 塞进请求头发给这里填的地址。已存 Key 从不回显，
  // 所以后端只允许它探测该配置自己的地址；地址换了主机就必须重填 Key，这里同步同一条规则，
  // 免得按钮点得下去、请求却必被拒。
  /** §3.4 既有配置一键设为默认（is_default 互斥由后端清除其它默认项）。 */

  /** 调整故障转移顺序：把该行与相邻行交换后整单提交（后端按 10 步长重排 priority）。
   *  整单提交而非两条 PUT——中途失败不会留下两行同优先级的半成品状态。 */

  /** 重试导入（pending 技能）：同 URL 再跑一次导入，后端就地更新记录不产生重复条目。 */
  async function handleRetryImport(s: SkillItem) {
    if (!s.source_url) {
      toastError("该技能没有记录来源地址，无法重试；请用「本地导入」上传技能包。");
      return;
    }
    setRetryingSkillId(s.id);
    try {
      const res = await importSkillFromGithub(s.source_url, s.description ?? undefined);
      success(res.message || "已重试");
    } catch (e) {
      toastError("重试失败：" + (e instanceof Error ? e.message : "未知错误"));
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
        success(`已更新：${short(data.from)} → ${short(data.to)}${extra}`);
      } else {
        // 重装成功但 sha 没变：说明本来就是最新的，不能报"已更新"骗人
        success(`${message || "已重新安装"}（版本没有变化，本来就是最新的）${extra}`);
      }
      setProbeErrors((prev) => {
        const next = { ...prev };
        delete next[s.id];
        return next;
      });
    } catch (e) {
      toastError("更新失败：" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setUpdatingSkillId(null);
    }
  }



  // ---------- cc-switch 导入 ----------
  function openCcImport() {
    // 重置逻辑内聚在 CcSwitchImportDialog（open 挂载即重新读取）
    setCcOpen(true);
  }

  /** 预览。默认勾选所有"可导入"的条目——已存在与需处理的不预勾，避免一路点确定就覆盖掉现有配置。 */

  const skillColumns: Column<SkillItem & { id: number }>[] = [
    {
      key: "name",
      title: "技能名称",
      render: (s) => (
        <span className="flex items-center gap-1.5 font-medium text-foreground">
          {s.name}
          {s.version ? <span className="text-caption text-faint-foreground">v{s.version}</span> : null}
          <button data-ui-control="button"
            onClick={() => setEditingSkill(s)}
            className="text-faint-foreground transition-colors hover:text-foreground"
            aria-label="重命名或修改描述"
            title="重命名 / 修改描述"
          >
            <Pencil className="h-3.5 w-3.5" />
          </button>
        </span>
      ),
    },
    {
      key: "source",
      title: "来源",
      render: (s) =>
        s.source_url ? (
          <a
            href={s.source_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-muted-foreground transition-colors hover:text-foreground"
            title={s.source_url}
          >
            {s.source}
            <ExternalLink className="h-3 w-3" />
          </a>
        ) : (
          <span className="text-muted-foreground">{s.source}</span>
        ),
    },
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
            <button data-ui-control="button"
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
            <button data-ui-control="button"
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
          <button data-ui-control="button" onClick={() => handleDeleteSkill(s)} className="text-faint-foreground transition-colors hover:text-destructive" aria-label="删除">
            <Trash2 className="h-4 w-4" />
          </button>
        </span>
      ),
    },
  ];


  // ---- 来源分组树：按 source_url（GitHub 仓库）分组，本地导入单组 ----
  const sourceGroups = useMemo(() => {
    const map = new Map<string, SkillItem[]>();
    for (const s of skills ?? []) {
      const key = skillSourceKey(s.source_url, s.source);
      const list = map.get(key);
      if (list) list.push(s);
      else map.set(key, [s]);
    }
    // 组按来源名排序，组内按名称排序：树形展示要有稳定顺序
    return Array.from(map.entries())
      .map(([key, items]) => ({
        key,
        name: skillSourceName(key),
        isGithub: isGithubSourceKey(key),
        repoUrl: skillSourceUrl(key),
        updates: items.filter((x) => x.update_available).length,
        items: [...items].sort((a, b) => a.name.localeCompare(b.name)),
      }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [skills]);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  /** 单技能组不折叠直接平铺（避免"点开树只有一行"的噪音），多技能组才可折叠。 */
  const isGroupCollapsed = (g: (typeof sourceGroups)[number]) =>
    g.items.length > 1 && collapsed.has(g.key);



  const visibleSkills = tab === "installed" ? sourceGroups.filter((g) => !isGroupCollapsed(g)).flatMap((g) => g.items) : [];
  const bulk = useBulkSelection(visibleSkills, `skills-market:${tab}:${[...collapsed].sort().join(",")}`);
  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow="04 / AI"
        title="Skills 市场"
        description="从 GitHub 或本地导入 Skills,管理技能与大模型配置"
        actions={
          <>
            <Button variant="default" onClick={() => void openRuns()}><ClipboardList className="h-4 w-4" />运行记录</Button>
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
          ...(canManageLlm ? [{ key: "models", label: "大模型配置" }] : []),
          ...(canManageMcp ? [{ key: "mcp", label: "MCP 服务" }] : []),
        ]}
        active={tab}
        onChange={setTab}
      />

      {tab === "models" && canManageLlm && <LlmConfigSection onOpenCcImport={openCcImport} />}
      {tab === "mcp" && canManageMcp && <McpConfigSection />}

      {tab === "installed" && (
        <div className="space-y-5">
          {/* 全局默认导出格式：所有技能通用（技能级覆盖优先于它）。勾选即存。 */}
          <div className="rounded-lg border border-border bg-muted/30 px-4 py-3">
            <div className="mb-2 flex items-center gap-2">
              <FileDown className="h-4 w-4 text-muted-foreground" />
              <span className="text-small font-medium text-foreground">默认导出格式（全局）</span>
              <span className="text-caption text-faint-foreground">
                AI 对话引用技能生成回复后，导出弹框默认勾选这些格式；单个技能可在「编辑」里覆盖
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {EXPORT_FORMAT_OPTIONS.map((opt) => {
                const current = exportDefault?.formats ?? [];
                const checked = current.includes(opt.value);
                return (
                  <label
                    key={opt.value}
                    className={`flex cursor-pointer items-center gap-2 rounded-md border px-3 py-1.5 text-small transition-colors ${
                      checked
                        ? "border-accent bg-accent/10 text-foreground"
                        : "border-border text-muted-foreground hover:bg-muted/60"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() =>
                        saveExportDefaultFormats(
                          checked ? current.filter((x) => x !== opt.value) : [...current, opt.value]
                        )
                      }
                      className="accent-foreground"
                    />
                    {opt.label}
                  </label>
                );
              })}
            </div>
          </div>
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
          <BulkToolbar selection={bulk} actions={[
            { label: "批量删除技能", danger: true, confirm: "删除所选技能？技能安装文件也将移除，此操作不可恢复。", run: (s) => deleteSkill(s.id) },
            { label: "批量更新", eligible: (s) => Boolean(s.update_available) && updatingSkillId !== s.id && s.source === "github", confirm: "更新所选技能？将重装整个来源仓库，连带重装同仓库技能，原目录先备份为 .backup。", run: (s) => updateSkill(s.id) },
          ]} />
          {isLoading ? (
            <div className="flex items-center justify-center py-20 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" /> 加载中…
            </div>
          ) : !skills || skills.length === 0 ? (
            <EmptyState title="暂无已安装 Skills,点击右上角导入" />
          ) : (
            <div className="space-y-2">
              {sourceGroups.map((g) => {
                const collapsedGroup = isGroupCollapsed(g);
                const multi = g.items.length > 1;
                return (
                  <div key={g.key} data-surface="panel" data-lift className="overflow-hidden rounded-lg border border-border bg-card">
                    <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-3 py-2">
                      {multi ? (
                        <button data-ui-control="button"
                          type="button"
                          onClick={() =>
                            setCollapsed((prev) => {
                              const next = new Set(prev);
                              if (next.has(g.key)) next.delete(g.key);
                              else next.add(g.key);
                              return next;
                            })
                          }
                          className="rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                          aria-label={collapsedGroup ? "展开来源" : "折叠来源"}
                          aria-expanded={!collapsedGroup}
                        >
                          {collapsedGroup ? <ChevronRight className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
                        </button>
                      ) : (
                        <span className="w-[21px]" />
                      )}
                      <span className="text-small font-medium text-foreground">{g.name}</span>
                      <span className="text-caption text-faint-foreground">
                        {multi ? `${g.items.length} 个技能` : ""}
                        {g.updates > 0 ? ` · ${g.updates} 待更新` : ""}
                      </span>
                      <span className="flex-1" />
                      {g.repoUrl ? (
                        <a
                          href={g.repoUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-caption text-muted-foreground transition-colors hover:text-foreground"
                          title={g.repoUrl}
                        >
                          <Github className="h-3.5 w-3.5" />
                        </a>
                      ) : null}
                      <button data-ui-control="button"
                        type="button"
                        onClick={() => openNoteEdit(g.key, g.name)}
                        className="inline-flex h-6 items-center gap-1 rounded px-1.5 text-caption text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                        title="编辑来源备注"
                        aria-label="编辑来源备注"
                      >
                        <FilePen className="h-3.5 w-3.5" />
                        备注
                      </button>
                    </div>
                    {!collapsedGroup && (
                      <div className={multi ? "pl-6" : ""}>
                        <Table columns={skillColumns} data={g.items.map((s) => ({ ...s }))} selection={bulk} />
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          <p className="text-caption text-muted-foreground">共 {skills?.length ?? 0} 个技能</p>
        </div>
      )}


      <GithubImportDialog
        open={ghOpen}
        onClose={() => setGhOpen(false)}
        onImport={async ({ url, description, name }) => {
          await importSkillFromGithub(url, description, undefined, name);
        }}
      />

      <SkillEditDialog skill={editingSkill} onClose={() => setEditingSkill(null)} />
      <CcSwitchImportDialog open={ccOpen} onClose={() => setCcOpen(false)} />

      {/* 来源备注编辑弹窗 */}
      <Modal
        open={noteEdit != null}
        onClose={() => setNoteEdit(null)}
        title={`来源备注 · ${noteEdit?.name ?? ""}`}
        footer={
          <>
            <Button variant="default" onClick={() => setNoteEdit(null)}>
              取消
            </Button>
            <Button onClick={handleSaveNote} disabled={noteSaving}>
              {noteSaving ? "保存中…" : "保存"}
            </Button>
          </>
        }
      >
        <Textarea
          value={noteDraft}
          onChange={(e) => setNoteDraft(e.target.value)}
          rows={6}
          placeholder="这个仓库是干嘛的、装了哪些技能、注意事项……（选填）"
          className="w-full"
        />
        <p className="mt-1.5 text-caption text-faint-foreground">
          备注按「来源」保存（同一 GitHub 仓库的所有技能共享一条）；AI 对话的技能下拉里，鼠标悬停来源名可看到这条备注。
        </p>
      </Modal>
      {runsOpen && <Modal open onClose={() => setRunsOpen(false)} title="Skill 运行记录" width="max-w-4xl">
        {runsLoading ? <div className="py-8 text-center text-small text-muted-foreground">正在读取…</div> : runs.length === 0 ? <div className="py-8 text-center text-small text-muted-foreground">暂无运行记录</div> : <div className="max-h-[65vh] space-y-3 overflow-auto">
          {runs.map((run) => <article key={run.id} className="rounded-lg border border-border p-3 text-small">
            <div className="flex flex-wrap items-center justify-between gap-2"><strong>运行 #{run.id}</strong><span className={run.status === "success" ? "text-success" : run.status === "failed" ? "text-destructive" : "text-muted-foreground"}>{run.status === "success" ? "成功" : run.status === "failed" ? "失败" : run.status}</span><span className="text-caption text-muted-foreground">{run.duration_ms == null ? "运行中" : `${run.duration_ms} ms`}</span><time className="text-caption text-muted-foreground">{run.created_at ? new Date(run.created_at).toLocaleString() : ""}</time></div>
            {run.inputs && <pre className="mt-2 whitespace-pre-wrap rounded bg-muted/40 p-2 text-caption">参数：{JSON.stringify(JSON.parse(run.inputs), null, 2)}</pre>}
            {run.error && <pre className="mt-2 whitespace-pre-wrap break-words text-caption text-destructive">{run.error}</pre>}
            {run.output && <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-muted/40 p-2 font-mono text-caption">{run.output}</pre>}
          </article>)}
        </div>}
      </Modal>}
    </div>
  );
}
