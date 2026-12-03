// Notification configuration hooks.
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

export interface NotifyItem {
  id: number;
  project_id: number | null;
  name: string;
  channel: string;
  config: Record<string, unknown> & { has_secret?: boolean };
  enabled: boolean;
}

/** 规则/模板的可选值与占位符，由后端 GET /notify/meta 给（前端不抄词表，免得与后端分岔）。 */
export interface NotifyMeta {
  when_values: string[];
  when_labels: Record<string, string>;
  placeholders: Record<string, string>;
}

export function useNotifyMeta() {
  return useApi<NotifyMeta>("/notify/meta");
}

export function useNotifyConfigs() {
  return useApi<NotifyItem[]>("/notify");
}

export async function createNotify(data: {
  project_id?: number;
  name: string;
  channel: string;
  config: Record<string, unknown>;
  enabled?: boolean;
}) {
  await api.post("/notify", data);
  await mutate("/notify");
}

export async function updateNotify(
  id: number,
  data: {
    name?: string;
    channel?: string;
    config?: Record<string, unknown>;
    enabled?: boolean;
  },
) {
  await api.put(`/notify/${id}`, data);
  await mutate("/notify");
}

export async function deleteNotify(id: number) {
  await api.delete(`/notify/${id}`);
  await mutate("/notify");
}

export async function testNotify(id: number, content?: string) {
  return (await api.post(`/notify/${id}/test`, {
    content: content ?? "【ATP 自动化测试平台】这是一条测试通知。",
  })) as { code: number; message: string; data: { success: boolean } };
}
