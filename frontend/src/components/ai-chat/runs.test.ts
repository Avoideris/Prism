import { describe, expect, it } from "vitest";
import type { ChatStreamDiag } from "@/lib/hooks";
import {
  appendToken,
  bindSession,
  draftKey,
  dropRun,
  elapsedSeconds,
  EMPTY_RUNS,
  finishRun,
  markStopping,
  quietSeconds,
  runForKey,
  runForSession,
  sessionKey,
  setDiag,
  setError,
  settleRun,
  startRun,
  streamingSessionIds,
} from "./runs";

const T0 = 1_700_000_000_000;

function diag(model: string | null): ChatStreamDiag {
  return {
    succeeded: model ? "主配置" : null,
    model,
    attempts: [],
    chars: 12,
    duration_ms: 3400,
    skill: null,
    skill_chars: 0,
    skill_error: null,
    candidate_count: model ? 1 : 0,
  };
}

describe("AI 会话的并行 run 状态", () => {
  it("新会话拿到 id 后就地绑定，已收到的文字不丢", () => {
    let runs = startRun(EMPTY_RUNS, draftKey(1), { startedAt: T0 });
    runs = appendToken(runs, draftKey(1), "开头几个字", T0 + 200);
    // 头帧 data:{"session_id":9} 到达
    runs = bindSession(runs, draftKey(1), 9);

    expect(runForSession(runs, 9)?.text).toBe("开头几个字");
    // 按会话能取到，但 key 没变——这是下一条断言要钉的东西
    expect(runForSession(runs, 9)?.key).toBe(draftKey(1));
  });

  it("绑定会话不换 key：回调里捕获的那个 key 之后照样有效", () => {
    // 这条钉的是真实事故：以前绑定会把 `new:1` 搬成 `s:9`，页面那边得跟着改一个
    // 可变的 `let key`，而 setState 的更新函数是延迟执行的——等它真跑起来读到的
    // 已经是新 key，于是 bindSession 在不存在的 key 上空转，草稿永远绑不上。
    let runs = startRun(EMPTY_RUNS, draftKey(1), { startedAt: T0 });
    const captured = draftKey(1); // 页面回调捕获的常量
    runs = bindSession(runs, captured, 9);

    // 绑定之后，用同一个 key 继续喂增量/诊断/收尾都必须落得进去
    runs = appendToken(runs, captured, "后续增量", T0 + 400);
    runs = setDiag(runs, captured, diag("gpt-4o"));
    expect(runForSession(runs, 9)?.text).toBe("后续增量");
    expect(runForSession(runs, 9)?.diag?.model).toBe("gpt-4o");

    runs = finishRun(runs, captured);
    expect(runForSession(runs, 9)?.status).toBe("done");
  });

  it("A 会话在跑的时候 B 照样能发，两边文字互不串", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(1), { sessionId: 1, startedAt: T0 });
    runs = appendToken(runs, sessionKey(1), "A 的回答", T0 + 100);

    // 关键断言：A 在生成 ≠ B 不能发（改之前单值 sending 就是在这卡住的）
    expect(runForSession(runs, 1)?.status).toBe("streaming");
    expect(runForSession(runs, 2)).toBeNull();

    runs = startRun(runs, sessionKey(2), { sessionId: 2, startedAt: T0 + 500 });
    runs = appendToken(runs, sessionKey(2), "B 的回答", T0 + 600);

    expect(runForSession(runs, 1)?.text).toBe("A 的回答");
    expect(runForSession(runs, 2)?.text).toBe("B 的回答");
    expect(streamingSessionIds(runs)).toEqual([1, 2]);
    // 切到一个没在跑的会话时，不该借用别人的 run
    expect(runForSession(runs, 3)).toBeNull();
  });

  it("两条新会话可以同时在草稿态，各自绑定各自的 id", () => {
    let runs = startRun(EMPTY_RUNS, draftKey(1), { startedAt: T0 });
    runs = startRun(runs, draftKey(2), { startedAt: T0 + 100 });
    runs = appendToken(runs, draftKey(1), "甲", T0 + 200);
    runs = appendToken(runs, draftKey(2), "乙", T0 + 300);

    runs = bindSession(runs, draftKey(2), 12);
    runs = bindSession(runs, draftKey(1), 11);
    expect(runForSession(runs, 11)?.text).toBe("甲");
    expect(runForSession(runs, 12)?.text).toBe("乙");
  });

  it("「新对话」视图只认自己那条草稿", () => {
    const runs = startRun(EMPTY_RUNS, draftKey(1), { startedAt: T0 });
    expect(runForKey(runs, draftKey(1))?.status).toBe("streaming");
    // 草稿还在跑时又点了「新建对话」：新页面没有自己的 run，不许借上一条
    expect(runForKey(runs, null)).toBeNull();
    expect(runForKey(runs, draftKey(2))).toBeNull();
    // 草稿没有 id，不该出现在「另有 N 个会话在后台生成」里
    expect(streamingSessionIds(runs)).toEqual([]);
  });

  it("同一个会话再发一轮时，上一轮的残留条目被清掉", () => {
    // 上一轮是草稿起头的（key 停在 new:1），这一轮从会话视图发（key 是 s:5）
    let runs = startRun(EMPTY_RUNS, draftKey(1), { startedAt: T0 });
    runs = bindSession(runs, draftKey(1), 5);
    runs = appendToken(runs, draftKey(1), "上一轮", T0 + 100);
    runs = finishRun(runs, draftKey(1));

    runs = startRun(runs, sessionKey(5), { sessionId: 5, startedAt: T0 + 9_000 });
    expect(Object.keys(runs)).toEqual([sessionKey(5)]);
    expect(runForSession(runs, 5)?.text).toBe("");
    expect(runForSession(runs, 5)?.status).toBe("streaming");
  });

  it("诊断按会话归属，不会把 A 的模型/耗时显示在 B 下面", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(1), { sessionId: 1, startedAt: T0 });
    runs = startRun(runs, sessionKey(2), { sessionId: 2, startedAt: T0 });
    runs = setDiag(runs, sessionKey(1), diag("gpt-4o"));

    expect(runForSession(runs, 1)?.diag?.model).toBe("gpt-4o");
    expect(runForSession(runs, 2)?.diag).toBeNull();
  });

  it("收尾先留文字、落库后再清，诊断留到最后", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(1), { sessionId: 1, startedAt: T0 });
    runs = appendToken(runs, sessionKey(1), "完整回答", T0 + 100);
    runs = setDiag(runs, sessionKey(1), diag("claude"));

    runs = finishRun(runs, sessionKey(1));
    expect(runForSession(runs, 1)?.status).toBe("done");
    // 消息还没从后端取回来，气泡不能先闪空
    expect(runForSession(runs, 1)?.text).toBe("完整回答");

    runs = settleRun(runs, sessionKey(1));
    expect(runForSession(runs, 1)?.text).toBe("");
    expect(runForSession(runs, 1)?.diag?.model).toBe("claude");

    runs = dropRun(runs, sessionKey(1));
    expect(runForSession(runs, 1)).toBeNull();
  });

  it("run 已清掉之后到的迟到帧不会把它复活", () => {
    const runs = appendToken(EMPTY_RUNS, sessionKey(7), "迟到的字", T0);
    expect(runs).toBe(EMPTY_RUNS);
    expect(setDiag(EMPTY_RUNS, sessionKey(7), diag("x"))).toBe(EMPTY_RUNS);
    expect(setError(EMPTY_RUNS, sessionKey(7), "炸了")).toBe(EMPTY_RUNS);
    expect(finishRun(EMPTY_RUNS, sessionKey(7))).toBe(EMPTY_RUNS);
    expect(bindSession(EMPTY_RUNS, sessionKey(7), 7)).toBe(EMPTY_RUNS);
  });

  it("重新 attach 同一个会话时从零重放，不会把文字翻倍", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(4), { sessionId: 4, startedAt: T0 });
    runs = appendToken(runs, sessionKey(4), "第一遍", T0 + 100);

    // 切走再切回来：服务端 from=0 会把之前的内容重放一遍
    runs = startRun(runs, sessionKey(4), {
      sessionId: 4,
      startedAt: T0,
      attached: true,
    });
    expect(runForSession(runs, 4)?.text).toBe("");
    expect(runForSession(runs, 4)?.attached).toBe(true);

    runs = appendToken(runs, sessionKey(4), "第一遍", T0 + 900);
    expect(runForSession(runs, 4)?.text).toBe("第一遍");
  });

  it("停止是两段式：先标记 stopping，收尾时清掉", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(1), { sessionId: 1, startedAt: T0 });
    runs = markStopping(runs, sessionKey(1));
    expect(runForSession(runs, 1)?.stopping).toBe(true);
    expect(runForSession(runs, 1)?.status).toBe("streaming"); // 后端还没确认，仍算在跑

    runs = finishRun(runs, sessionKey(1));
    expect(runForSession(runs, 1)?.stopping).toBe(false);
  });

  it("耗时按起点算，静默秒数按最后一个字算", () => {
    let runs = startRun(EMPTY_RUNS, sessionKey(1), { sessionId: 1, startedAt: T0 });
    const now = T0 + 12_400;
    // 还没出字：静默时间从起点算，「一直不出字」也要报得出来
    expect(elapsedSeconds(runForSession(runs, 1), now)).toBe(12);
    expect(quietSeconds(runForSession(runs, 1), now)).toBe(12);

    runs = appendToken(runs, sessionKey(1), "字", T0 + 10_000);
    expect(elapsedSeconds(runForSession(runs, 1), now)).toBe(12);
    expect(quietSeconds(runForSession(runs, 1), now)).toBe(2);
    // 时钟回跳（改系统时间）不该出现负秒
    expect(elapsedSeconds(runForSession(runs, 1), T0 - 5_000)).toBe(0);
  });
});
