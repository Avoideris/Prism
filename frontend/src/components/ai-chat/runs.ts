/**
 * AI 会话页的「并行 run」状态：每个会话一条，互不干扰。
 *
 * 改之前页面是**单值**流式态（`sending` / `streamText` / `sentAt` / `lastDiag` 各一份），
 * 于是 A 会话在生成时 B 发不出去、切到 B 还会看到 A 的流式文字、A 的诊断会显示在 B 下面。
 * 这里把那些单值换成按 key 索引的 map，所有函数都是纯函数（复制后改），
 * 方便 `runs.test.ts` 直接钉住"A 跑着 B 也能发""文字不串会话"这类回归。
 *
 * key 的两种形态：
 * * `s:<id>` —— 从已有会话发起 / 重新挂上后台生成时用；
 * * `new:<n>` —— 新会话发第一句时后端还没分配 id，只能先用草稿号。
 *
 * **key 一旦建出来就不再变**：拿到头帧后只把 `sessionId` 写进那条 run（`bindSession`），
 * 不搬 key。这不是风格问题——之前的版本会把 `new:1` 搬到 `s:3`，于是页面那边要跟着
 * 改一个可变的 `let key`；而 `setState(prev => ...)` 的更新函数是**延迟执行**的，
 * 等 React 真跑它时读到的已经是改过的 key，`bindSession` 于是在一个不存在的 key 上
 * 静默空转：草稿 run 永远绑不上会话、发送按钮一直显示"停止"、下一条消息也发不出去。
 * 让 key 不变，页面每个回调都能捕获同一个常量，这类竞态就没有立足之地。
 *
 * 生成本身跑在后端（见 `app/services/chat_runs.py`），本模块只是"这一页当下看到了什么"，
 * 刷新后由数据库和重新挂流补齐，不是唯一真相。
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
 * 头帧到了：把会话 id 写进这条 run。**key 保持不变**（原因见模块开头）。
 *
 * 同一个会话上若已有别的条目（上一轮的终态残留），一并清掉。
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
 * 取「新对话」视图自己那条 run。
 *
 * 必须按 key 精确取：不能"随便找一条还没绑定的草稿"——用户在草稿还没拿到 id 时
 * 又点了一次「新建对话」，那条草稿就不属于眼前这个空白页了，借过来会让新页面显示
 * 别人的"停止"按钮、还把这一页的发送给挡住。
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
