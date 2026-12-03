import { beforeEach, describe, expect, it, vi } from "vitest";

/** /perf/run 改后台执行后前端必须成立的几件事。
 *
 * 历史：压测曾是同步阻塞请求，前端被迫按时长放宽 axios 超时（duration*2+60），
 * 还要和后端同口径 clamp 到 30s——时长一放开这套公式必被浏览器/反代先掐断。
 * 现在启动式：POST 立刻回 result_id，进度走 SSE 逐秒帧。这条门禁钉住：
 * 1. runPerf 不再带按时长放宽的自定义超时（回到全局默认 30s 就够了）；
 * 2. SSE 分帧按 `\n\n` 切、半帧留缓冲等下一个 chunk（TCP 不保证边界对齐，
 *    这类 bug 只在网络慢时现形，必须在这里锁死）；
 * 3. keep-alive 注释帧与坏帧不掀翻整条流。
 */
const post = vi.fn(async () => ({
  code: 200,
  data: { result_id: 1, plan_id: 1, group_id: 2, status: "running", users: 2, duration_sec: 5, spawn_rate: 2 },
}));

vi.mock("./api", () => ({
  default: { post },
  api: { post },
  apiErrorMessage: (_e: unknown, fallback = "未知错误") => fallback,
}));
vi.mock("swr", () => ({ default: () => ({}), mutate: vi.fn(async () => undefined) }));
vi.mock("./swr", () => ({ useApi: () => ({}) }));

const { runPerf, stopPerfRun, streamPerfRun } = await import("./hooks");

describe("runPerf / stopPerfRun：启动式请求", () => {
  beforeEach(() => post.mockClear());

  it("只发 group_id/env_id，不再带按时长放宽的自定义超时", async () => {
    await runPerf(7, 3);
    const first = post.mock.calls[0] as unknown[];
    expect(first[0]).toBe("/perf/run");
    expect(first[1]).toEqual({ group_id: 7, env_id: 3 });
    expect(first[2]).toBeUndefined(); // 不再有 (duration*2+60)s 的自定义超时
  });

  it("stop 走 /perf/results/{id}/stop", async () => {
    await stopPerfRun(42);
    const first = post.mock.calls[0] as unknown[];
    expect(first[0]).toBe("/perf/results/42/stop");
  });

  it("线程组配置原样提交（权重数组 / rps / 数据集绑定）", async () => {
    const { createPerfGroup } = await import("./hooks");
    await createPerfGroup(9, {
      name: "g",
      users: 5,
      spawn_rate: 5,
      duration_sec: 10,
      api_ids: [1, 2],
      api_weights: [3, 1],
      rps: 50,
      param_dataset_id: 7,
    });
    const first = post.mock.calls[0] as unknown[];
    expect(first[0]).toBe("/perf/plans/9/groups");
    expect(first[1]).toEqual({
      name: "g",
      users: 5,
      spawn_rate: 5,
      duration_sec: 10,
      api_ids: [1, 2],
      api_weights: [3, 1], // 与 api_ids 等长对位
      rps: 50,
      param_dataset_id: 7,
    });
  });
});

describe("streamPerfRun：SSE 分帧解析", () => {
  it("半帧跨 chunk 也要等拼齐再解析；注释帧与坏帧不掀翻整条流", async () => {
    const events: unknown[] = [];
    const tick1 = JSON.stringify({ type: "tick", tick: { sec: 0, rps: 5, total: 5 } });
    const done = JSON.stringify({ type: "done", metrics: { total: 9 } });
    const chunk1 = `: keep-alive\n\ndata: {"type":"broken"\n\ndata: ${tick1}\n\ndata: ${done.slice(0, 12)}`;
    const chunk2 = `${done.slice(12)}\n\n`;

    const chunks = [new TextEncoder().encode(chunk1), new TextEncoder().encode(chunk2)];
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        body: new ReadableStream({
          start(controller) {
            for (const c of chunks) controller.enqueue(c);
            controller.close();
          },
        }),
      }))
    );

    await streamPerfRun(1, (evt) => events.push(evt));
    // keep-alive 与坏帧被跳过，半帧拼接后 tick 与 done 都完整解析
    expect(events).toEqual([
      { type: "tick", tick: { sec: 0, rps: 5, total: 5 } },
      { type: "done", metrics: { total: 9 } },
    ]);
    vi.unstubAllGlobals();
  });

  it("HTTP 非 2xx 直接报错（连接失败不能静默成「没有进度」）", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 500, body: null })));
    await expect(streamPerfRun(1, () => {})).rejects.toThrow("500");
    vi.unstubAllGlobals();
  });
});
