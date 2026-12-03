/**
 * AI 会话页的「并行 run」状态：每个会话一条，互不干扰。用按 key 索引的 map 取代单值流式态，
 * 让 A 会话生成时 B 也能发、切会话文字/诊断不串。所有函数都是纯函数（复制后改）。
 *
 * key 两种形态：`s:<id>`（已有会话/重新挂流）、`new:<n>`（新会话未分配 id 时的草稿号）。
 * key 一旦建出就不再变——拿到头帧只把 sessionId 写进那条 run（bindSession），不搬 key：
 * setState 更新函数延迟执行，搬 key 会让回调在不存在的 key 上空转。
 *
 * 生成本身跑在后端（app/services/chat_runs.py），本模块只是"这一页当下看到了什么"。
 */
import type { ChatStreamDiag } from "@/lib/hooks";

/** streaming = 还在收字；done = 这一轮收尾了（正常结束/出错/被停止都算）。 */
export type RunStatus = "streaming" | "done";

export interface ChatRunView {
  /** 建出来就固定，绑定会话时也不变（见模块开头那段）。 */
  key: string;
  /** 新会话在拿到 id 之前是 null。 */
  sessionId: number | null;
  /** 已收到的流式正文。落库后由 `settleRun` 清空，改由数据库那条消息接手显示。 */
  text: string;
  /** 本地起点（ms）。重新挂流时传服务端的 generation_started_at，秒数才不会从 0 重来。 */
  startedAt: number;
  lastTokenAt: number | null;
  diag: ChatStreamDiag | null;
  error: string | null;
  status: RunStatus;
  /** 已经点过停止、正在等后端确认。 */
  stopping: boolean;
  /** true = 订阅已有的后台生成（切回页面补齐）；false = 本页这次发起的。 */
  attached: boolean;
}

export type RunMap = Readonly<Record<string, ChatRunView>>;

export const EMPTY_RUNS: RunMap = {};

export function sessionKey(sessionId: number): string {
  return `s:${sessionId}`;
}

export function draftKey(seq: number): string {
  return `new:${seq}`;
}

/** 同一个会话只留一条 run：把别的 key 上挂着同一个会话的旧条目清掉。 */
function pruneSession(map: Record<string, ChatRunView>, sessionId: number, keep: string) {
  for (const [k, run] of Object.entries(map)) {
    if (k !== keep && run.sessionId === sessionId) delete map[k];
  }
}

export function startRun(
  map: RunMap,
  key: string,
  opts: {
    sessionId?: number | null;
    startedAt: number;
    attached?: boolean;
  }
): RunMap {
  // 不复用旧条目：重复 attach 同一个会话时要从零开始重放，否则文字会翻倍。
  const run: ChatRunView = {
    key,
    sessionId: opts.sessionId ?? null,
    text: "",
    startedAt: opts.startedAt,
    lastTokenAt: null,
    diag: null,
    error: null,
    status: "streaming",
    stopping: false,
    attached: opts.attached ?? false,
  };
  const next: Record<string, ChatRunView> = { ...map, [key]: run };
  // 上一轮结束后残留的终态条目会顶掉：留着它会让上一轮的文字/诊断盖在这一轮头上
  if (run.sessionId !== null) pruneSession(next, run.sessionId, key);
  return next;
}

/**
 * 头帧到了：把会话 id 写进这条 run（key 不变，原因见模块开头）。
 * 同会话上若有别的残留条目，一并清掉。
 */
export function bindSession(map: RunMap, key: string, sessionId: number): RunMap {
  const run = map[key];
  if (!run) return map;
  if (run.sessionId === sessionId && !hasOtherRunFor(map, sessionId, key)) return map;
  const next: Record<string, ChatRunView> = { ...map, [key]: { ...run, sessionId } };
  pruneSession(next, sessionId, key);
  return next;
}

function hasOtherRunFor(map: RunMap, sessionId: number, keep: string): boolean {
  return Object.entries(map).some(([k, run]) => k !== keep && run.sessionId === sessionId);
}

export function appendToken(map: RunMap, key: string, txt: string, now: number): RunMap {
  const run = map[key];
  if (!run) return map; // run 已被清掉（切走/停止后到的迟到帧）：丢掉，别复活它
  return { ...map, [key]: { ...run, text: run.text + txt, lastTokenAt: now } };
}

export function setDiag(map: RunMap, key: string, diag: ChatStreamDiag): RunMap {
  const run = map[key];
  if (!run) return map;
  return { ...map, [key]: { ...run, diag } };
}

export function setError(map: RunMap, key: string, message: string): RunMap {
  const run = map[key];
  if (!run) return map;
  return { ...map, [key]: { ...run, error: message } };
}

export function markStopping(map: RunMap, key: string): RunMap {
  const run = map[key];
  if (!run) return map;
  return { ...map, [key]: { ...run, stopping: true } };
}

/** 收尾：状态转 done，**文字先留着**，避免落库消息还没取回来时气泡闪空。 */
export function finishRun(map: RunMap, key: string): RunMap {
  const run = map[key];
  if (!run) return map;
  return { ...map, [key]: { ...run, status: "done", stopping: false } };
}

/** 消息已从后端取回：清掉本地流式文字，只留诊断（模型/耗时那一行还要显示）。 */
export function settleRun(map: RunMap, key: string): RunMap {
  const run = map[key];
  if (!run) return map;
  if (!run.text) return map;
  return { ...map, [key]: { ...run, text: "" } };
}

export function dropRun(map: RunMap, key: string): RunMap {
  if (!(key in map)) return map;
  const next = { ...map };
  delete next[key];
  return next;
}

// ------------------------------------------------------------------ 选择器

/** 取某会话的 run（按 sessionId 找，不按 key——草稿绑定后 key 仍是 `new:<n>`）。 */
export function runForSession(map: RunMap, sessionId: number): ChatRunView | null {
  return Object.values(map).find((r) => r.sessionId === sessionId) ?? null;
}

/**
 * 取「新对话」视图自己那条 run。必须按 key 精确取：用户在草稿未拿到 id 时又点「新建对话」，
 * 那条草稿就不属于眼前这个空白页，借过来会串到别的页面。
 */
export function runForKey(map: RunMap, key: string | null): ChatRunView | null {
  if (!key) return null;
  return map[key] ?? null;
}

/** 正在生成的会话 id（不含还没拿到 id 的草稿）。用于「另有 N 个会话在后台生成」。 */
export function streamingSessionIds(map: RunMap): number[] {
  return Object.values(map)
    .filter((r) => r.status === "streaming" && r.sessionId !== null)
    .map((r) => r.sessionId as number)
    .sort((a, b) => a - b);
}

export function elapsedSeconds(run: ChatRunView | null, now: number): number {
  if (!run) return 0;
  return Math.max(0, Math.floor((now - run.startedAt) / 1000));
}

/** 距上一个字多久了。没收到过字时按起点算——「一直没出字」也是要报的情况。 */
export function quietSeconds(run: ChatRunView | null, now: number): number {
  if (!run) return 0;
  return Math.max(0, Math.floor((now - (run.lastTokenAt ?? run.startedAt)) / 1000));
}
