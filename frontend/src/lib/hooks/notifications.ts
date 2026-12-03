// 从 lib/hooks.ts 拆分（2026-09-06）：站内通知（右上角铃铛）。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

// ==================== 站内通知（右上角铃铛） ====================

export interface NotificationItem {
  id: number;
  /** execution（执行完成）| ai_chat（AI 生成终态） */
  category: "execution" | "ai_chat";
  level: "success" | "failure";
  title: string;
  body: string | null;
  /** execution_records.id 或 chat_sessions.id，用于点击跳转；可能为空 */
  source_id: number | null;
  /**
   * true = **当初有源、现在没了**（记录被删，或 SQLite 把它的 id 让给了新记录）。
   * 与 `source_id === null`（从来就没有源）是两件事：只有前者该在行尾写明「已删除」。
   * 后端在读的时候算，见 `services/inbox.resolve_dead_sources`。
   */
  source_deleted: boolean;
  /** null = 未读 */
  read_at: string | null;
  created_at: string | null;
}

export interface NotificationFeed {
  items: NotificationItem[];
  /** 未读总数（统计全部未读，不只是 items 这一页内的） */
  unread: number;
}

/**
 * 铃铛的 SWR key。抽成常量是因为 `useApi` 与下面的 `mutate` 必须用**同一个字面量**
 * ——两处各写一遍时，改了 limit 只改一处就会 mutate 不到实际在用的那份缓存。
 *
 * limit=10 与后端 `inbox.RETENTION_PER_USER` 是同一个数（业务定的"铃铛最多保存显示十条"）。
 * 后端那边 limit 的默认值也取自同一常量，所以真正定这个数的地方只有一处；
 * 这里写死是因为 SWR key 必须是字面量，改的时候两边一起改。
 */
export const NOTIFY_KEY = "/notifications?limit=10";

/**
 * 铃铛列表 + 未读数。20 秒一轮。
 *
 * 刻意不上 SSE：执行跑完与 AI 生成结束都是分钟量级的事，铃铛晚 20 秒亮起完全可接受，
 * 而多一条长连接要连带处理鉴权、重连、多标签页去重。轮询间隔比 `useChatSessions`
 * 的 3 秒宽得多，因为这是全站每页都挂着的请求。
 */
export function useNotifications() {
  return useApi<NotificationFeed>(NOTIFY_KEY, { refreshInterval: 20000 });
}

/** 标记一条已读，并立刻刷新铃铛（不等下一轮轮询，否则红点会赖着不走）。 */
export async function markNotificationRead(id: number) {
  await api.post(`/notifications/${id}/read`);
  await mutate(NOTIFY_KEY);
}

/**
 * 全部已读，返回这次真正标掉的条数。
 *
 * 返回 0 是正常的，不是失败：20 秒的轮询窗口里，另一个标签页或另一次点击可能已经
 * 把未读清空了。调用方据此别弹"标记失败"。
 */
export async function markAllNotificationsRead(): Promise<number> {
  const res = (await api.post("/notifications/read-all")) as {
    code: number;
    message: string;
    data: { updated: number };
  };
  await mutate(NOTIFY_KEY);
  return res.data?.updated ?? 0;
}
