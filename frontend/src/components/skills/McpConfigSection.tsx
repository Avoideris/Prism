"use client";

import { useState } from "react";
import { Loader2, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { apiErrorMessage } from "@/lib/api";
import { error as toastError, success } from "@/lib/toast";
import {
  createMcpServer,
  deleteMcpServer,
  probeMcpServer,
  updateMcpServer,
  useMcpServers,
  type McpServerItem,
} from "@/lib/hooks";
import { Button, EmptyState, Input, Modal, SectionLabel, Switch, Textarea } from "@/components/ui";

type FormState = {
  name: string;
  url: string;
  headers: string;
  enabled: boolean;
  allowPrivate: boolean;
  verifyTls: boolean;
  timeout: string;
  allowedTools: string;
};

const EMPTY_FORM: FormState = {
  name: "",
  url: "",
  headers: "",
  enabled: true,
  allowPrivate: false,
  verifyTls: true,
  timeout: "30",
  allowedTools: "",
};

function parseHeaders(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const index = line.indexOf(":");
    if (index <= 0) throw new Error(`认证 Header 格式错误：${line}`);
    const name = line.slice(0, index).trim();
    const value = line.slice(index + 1).trim();
    if (!name || !value) throw new Error(`认证 Header 格式错误：${line}`);
    headers[name] = value;
  }
  return headers;
}

export function McpConfigSection() {
  const { data: servers, isLoading } = useMcpServers();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<McpServerItem | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [probingId, setProbingId] = useState<number | null>(null);

  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setOpen(true);
  }

  function openEdit(server: McpServerItem) {
    setEditing(server);
    setForm({
      name: server.name,
      url: server.url,
      headers: "",
      enabled: server.enabled,
      allowPrivate: server.allow_private,
      verifyTls: server.verify_tls,
      timeout: String(server.timeout_seconds),
      allowedTools: server.allowed_tools.join(", "),
    });
    setOpen(true);
  }

  async function save() {
    if (!form.name.trim() || !form.url.trim()) {
      toastError("请填写名称和 MCP 地址");
      return;
    }
    setSaving(true);
    try {
      const headers = parseHeaders(form.headers);
      const payload = {
        name: form.name.trim(),
        transport: "streamable_http" as const,
        url: form.url.trim(),
        headers,
        keep_headers: Boolean(editing) && Object.keys(headers).length === 0,
        enabled: form.enabled,
        allow_private: form.allowPrivate,
        verify_tls: form.verifyTls,
        timeout_seconds: Math.max(1, Math.min(120, Number(form.timeout) || 30)),
        allowed_tools: form.allowedTools
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean),
      };
      if (editing) await updateMcpServer(editing.id, payload);
      else await createMcpServer(payload);
      success(editing ? "MCP 服务已更新" : "MCP 服务已创建");
      setOpen(false);
    } catch (error) {
      toastError(apiErrorMessage(error, "保存 MCP 服务失败"));
    } finally {
      setSaving(false);
    }
  }

  async function probe(server: McpServerItem) {
    setProbingId(server.id);
    try {
      const response = await probeMcpServer(server.id);
      success(response.message);
    } catch (error) {
      toastError(apiErrorMessage(error, "MCP 连接测试失败"));
    } finally {
      setProbingId(null);
    }
  }

  async function remove(server: McpServerItem) {
    if (!confirm(`删除 MCP 服务「${server.name}」？`)) return;
    try {
      await deleteMcpServer(server.id);
      success("MCP 服务已删除");
    } catch (error) {
      toastError(apiErrorMessage(error, "删除 MCP 服务失败"));
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <SectionLabel title="MCP 服务" />
          <p className="mt-1 text-small text-muted-foreground">
            一期支持远程 Streamable HTTP。认证 Header 仅加密保存在后端。
          </p>
        </div>
        <Button onClick={openCreate} className="gap-1.5">
          <Plus className="h-4 w-4" /> 新增 MCP
        </Button>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-12 text-muted-foreground">
          <Loader2 className="h-5 w-5 animate-spin" />
        </div>
      ) : (servers ?? []).length === 0 ? (
        <EmptyState title="尚未配置 MCP 服务；新增并测试连接后即可在 AI 对话中选择使用。" />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          {(servers ?? []).map((server) => (
            <div key={server.id} className="rounded-lg border border-border bg-card p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <h3 className="truncate text-body font-medium text-foreground">{server.name}</h3>
                    <span className={server.enabled ? "text-caption text-success" : "text-caption text-muted-foreground"}>
                      {server.enabled ? "已启用" : "已停用"}
                    </span>
                  </div>
                  <p className="mt-1 truncate text-caption text-muted-foreground" title={server.url}>{server.url}</p>
                  <p className="mt-2 text-caption text-muted-foreground">
                    工具 {server.tool_count} 个
                    {server.header_names.length ? ` · 认证：${server.header_names.join("、")}` : " · 无认证 Header"}
                  </p>
                  {server.last_error ? <p className="mt-2 line-clamp-2 text-caption text-destructive">{server.last_error}</p> : null}
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button size="sm" variant="ghost" className="h-8 w-8 p-0" onClick={() => void probe(server)} disabled={probingId === server.id} aria-label="测试连接">
                    {probingId === server.id ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
                  </Button>
                  <Button size="sm" variant="ghost" className="h-8 w-8 p-0" onClick={() => openEdit(server)} aria-label="编辑">
                    <Pencil className="h-4 w-4" />
                  </Button>
                  <Button size="sm" variant="ghost" className="h-8 w-8 p-0 text-destructive" onClick={() => void remove(server)} aria-label="删除">
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <Modal open={open} onClose={() => setOpen(false)} title={editing ? "编辑 MCP 服务" : "新增 MCP 服务"} footer={
        <><Button variant="ghost" onClick={() => setOpen(false)}>取消</Button><Button onClick={() => void save()} disabled={saving}>{saving ? "保存中…" : "保存"}</Button></>
      }>
        <div className="space-y-4">
          <label className="block text-small text-foreground">名称<Input className="mt-1" value={form.name} onChange={(event) => setForm((value) => ({ ...value, name: event.target.value }))} /></label>
          <label className="block text-small text-foreground">Streamable HTTP 地址<Input className="mt-1" placeholder="https://example.com/mcp" value={form.url} onChange={(event) => setForm((value) => ({ ...value, url: event.target.value }))} /></label>
          <label className="block text-small text-foreground">认证 Header（每行一项，名称: 值）<Textarea className="mt-1 min-h-24 w-full text-small" placeholder={editing?.has_headers ? "留空则保留现有认证 Header" : "Authorization: Bearer ..."} value={form.headers} onChange={(event) => setForm((value) => ({ ...value, headers: event.target.value }))} /></label>
          <label className="block text-small text-foreground">允许工具（逗号分隔；留空表示全部）<Input className="mt-1" value={form.allowedTools} onChange={(event) => setForm((value) => ({ ...value, allowedTools: event.target.value }))} /></label>
          <label className="block text-small text-foreground">超时秒数<Input className="mt-1" type="number" min={1} max={120} value={form.timeout} onChange={(event) => setForm((value) => ({ ...value, timeout: event.target.value }))} /></label>
          <div className="grid gap-3 sm:grid-cols-3">
            <label className="flex items-center justify-between gap-2 text-small">启用<Switch checked={form.enabled} onChange={(checked) => setForm((value) => ({ ...value, enabled: checked }))} /></label>
            <label className="flex items-center justify-between gap-2 text-small">校验 TLS<Switch checked={form.verifyTls} onChange={(checked) => setForm((value) => ({ ...value, verifyTls: checked }))} /></label>
            <label className="flex items-center justify-between gap-2 text-small">允许内网<Switch checked={form.allowPrivate} onChange={(checked) => setForm((value) => ({ ...value, allowPrivate: checked }))} /></label>
          </div>
        </div>
      </Modal>
    </div>
  );
}
