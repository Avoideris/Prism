"use client";

import { useRef, useState } from "react";
import { Download, Github, Upload, Trash2, Cpu, Plus, Loader2, CheckCircle2 } from "lucide-react";
import { PageHeader, Button, Modal, Input, Select, Tabs, StatusBadge, EmptyState, SectionLabel, Table, type Column } from "@/components/ui";
import {
  useSkills,
  importSkillFromGithub,
  importSkillLocal,
  deleteSkill,
  batchDeleteSkills,
  useLLMConfigs,
  useLLMProviders,
  createLLMConfig,
  deleteLLMConfig,
  type SkillItem,
  type LLMConfigItem,
} from "@/lib/hooks";

/** Skills 市场:GitHub/本地导入 + 已安装 skills + 大模型配置。表格走 Table 原语,无 slate/indigo 字面量。 */
export default function SkillsMarketPage() {
  const [tab, setTab] = useState("installed");
  const [ghOpen, setGhOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);

  const { data: skills, isLoading } = useSkills();
  const [ghForm, setGhForm] = useState({ url: "", description: "" });
  const [importing, setImporting] = useState(false);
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
    is_default: false,
  });
  const [savingModel, setSavingModel] = useState(false);

  const currentPreset = providers?.find((p) => p.value === modelForm.provider);

  /** 切换供应商时把 base_url 同步为该供应商预设,已手填过的值不覆盖(留空即跟随预设)。 */
  function handleProviderChange(value: string) {
    const next = providers?.find((p) => p.value === value);
    const prevPreset = providers?.find((p) => p.value === modelForm.provider);
    const untouched = !modelForm.base_url.trim() || modelForm.base_url === prevPreset?.base_url;
    setModelForm((f) => ({
      ...f,
      provider: value,
      base_url: untouched ? next?.base_url ?? "" : f.base_url,
    }));
  }

  async function handleGithubImport() {
    if (!ghForm.url.trim()) return;
    setImporting(true);
    try {
      await importSkillFromGithub(ghForm.url.trim(), ghForm.description.trim() || undefined);
      setGhOpen(false);
      setGhForm({ url: "", description: "" });
    } catch (e) {
      alert("导入失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setImporting(false);
    }
  }

  async function handleLocalImport(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await importSkillLocal(file);
    } catch (e) {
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

  async function handleCreateModel() {
    if (!modelForm.name.trim() || !modelForm.model.trim()) return;
    setSavingModel(true);
    try {
      await createLLMConfig({
        name: modelForm.name,
        provider: modelForm.provider,
        model: modelForm.model,
        base_url: modelForm.base_url.trim() || undefined,
        api_key: modelForm.api_key.trim() || undefined,
        is_default: modelForm.is_default,
        enabled: true,
      });
      setModelOpen(false);
      setModelForm({ name: "", provider: "openai", model: "", base_url: "", api_key: "", is_default: false });
    } catch (e) {
      alert("保存失败:" + (e instanceof Error ? e.message : "未知错误"));
    } finally {
      setSavingModel(false);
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

  function toggleSelected(id: number) {
    setSelected((prev) => {
      const n = new Set(prev);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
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
    { key: "description", title: "描述", render: (s) => <span className="text-muted-foreground">{s.description || "—"}</span> },
    { key: "status", title: "状态", width: "90px", render: (s) => <StatusBadge status={s.status} /> },
    {
      key: "actions",
      title: "",
      width: "60px",
      render: (s) => (
        <button onClick={() => handleDeleteSkill(s)} className="text-faint-foreground transition-colors hover:text-destructive" aria-label="删除">
          <Trash2 className="h-4 w-4" />
        </button>
      ),
    },
  ];

  const skillsWithId = (skills ?? []).map((s) => ({ ...s, id: s.id }));

  const modelColumns: Column<LLMConfigItem>[] = [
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
    { key: "enabled", title: "状态", width: "90px", render: (m) => <StatusBadge status={m.enabled ? "通过" : "待执行"} /> },
    {
      key: "actions",
      title: "",
      width: "60px",
      render: (m) => (
        <button onClick={() => handleDeleteModel(m)} className="text-faint-foreground transition-colors hover:text-destructive" aria-label="删除">
          <Trash2 className="h-4 w-4" />
        </button>
      ),
    },
  ];

  const llmWithId = (llmConfigs ?? []).map((m) => ({ ...m, id: m.id }));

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
                <Button size="sm" onClick={() => setModelOpen(true)}>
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
                  <Button size="sm" onClick={() => setModelOpen(true)}>
                    <Plus className="h-3.5 w-3.5" /> 新增模型
                  </Button>
                }
              />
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

      {/* 新增大模型弹窗 */}
      <Modal
        open={modelOpen}
        onClose={() => setModelOpen(false)}
        title="新增大模型配置"
        footer={
          <>
            <Button variant="default" onClick={() => setModelOpen(false)}>
              取消
            </Button>
            <Button onClick={handleCreateModel} disabled={savingModel || !modelForm.name.trim() || !modelForm.model.trim()}>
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
            <Input
              className="w-full"
              value={modelForm.model}
              onChange={(e) => setModelForm({ ...modelForm, model: e.target.value })}
              placeholder={currentPreset ? `如:${currentPreset.model_example}` : "如:gpt-4o"}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">Base URL(可选)</label>
            <Input
              className="w-full"
              value={modelForm.base_url}
              onChange={(e) => setModelForm({ ...modelForm, base_url: e.target.value })}
              placeholder={currentPreset?.base_url || "留空走官方;自定义网关时填"}
            />
          </div>
          <div>
            <label className="mb-1.5 block text-small text-muted-foreground">
              API Key{currentPreset && !currentPreset.requires_key ? "(该供应商可留空)" : ""}
            </label>
            <Input
              className="w-full"
              type="password"
              value={modelForm.api_key}
              onChange={(e) => setModelForm({ ...modelForm, api_key: e.target.value })}
              placeholder={
                currentPreset && !currentPreset.requires_key
                  ? "本地/自建网关通常无需 Key"
                  : "sk-... / 空=本地降级模式"
              }
            />
          </div>
          <label className="flex items-center gap-2 text-small text-muted-foreground">
            <input
              type="checkbox"
              checked={modelForm.is_default}
              onChange={(e) => setModelForm({ ...modelForm, is_default: e.target.checked })}
              className="accent-foreground"
            />
            设为默认模型
          </label>
        </div>
      </Modal>
    </div>
  );
}
