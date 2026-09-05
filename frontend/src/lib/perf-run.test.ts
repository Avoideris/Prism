import { beforeEach, describe, expect, it, vi } from "vitest";

/** 压测请求的超时必须按本次时长算，不能吃全局 30s。
 *
 * 真机取证：5s 的压测墙钟 8.2s（locust 子进程要起、指标要汇总），界面允许配到 30s，
 * 于是最大档必然超过 axios 实例的 30s——后端跑完并存了结果，界面却弹「请求超时」。
 * 这条门禁只看**发出去的那个 timeout**：这是判据里唯一不依赖真机时序的部分。
 */
const post = vi.fn(async () => ({
  code: 200,
  data: { result_id: 1, plan_id: 1, users: 8, duration_sec: 5, metrics: {} },
}));

vi.mock("./api", () => ({
  default: { post },
  api: { post },
  apiErrorMessage: (_e: unknown, fallback = "未知错误") => fallback,
}));
vi.mock("swr", () => ({ default: () => ({}), mutate: vi.fn(async () => undefined) }));
vi.mock("./swr", () => ({ useApi: () => ({}) }));

const { runPerf } = await import("./hooks");

function timeoutOf(call: unknown[]): number {
  return (call[2] as { timeout: number }).timeout;
}

describe("runPerf 的超时", () => {
  beforeEach(() => post.mockClear());

  it("按本次时长放宽，不吃全局 30s", async () => {
    await runPerf(1, undefined, 30);
    const timeout = timeoutOf(post.mock.calls[0]);
    expect(timeout).toBeGreaterThan(30_000); // 全局那档就是 30s，等于它就是没修
    // 后端最坏路径：locust 子进程等到超时（时长+60s）再降级 httpx 重跑一遍（再一个时长）
    expect(timeout).toBeGreaterThanOrEqual((30 * 2 + 60) * 1000);
  });

  it("时长越长超时越长（不是写死的一个大数）", async () => {
    await runPerf(1, undefined, 5);
    await runPerf(1, undefined, 30);
    expect(timeoutOf(post.mock.calls[0])).toBeLessThan(timeoutOf(post.mock.calls[1]));
  });

  it("与后端同口径 clamp 到 30s：库里存着更长的时长也不会算出离谱的超时", async () => {
    await runPerf(1, undefined, 600);
    await runPerf(1, undefined, 30);
    expect(timeoutOf(post.mock.calls[0])).toBe(timeoutOf(post.mock.calls[1]));
  });

  it("没传时长时按最大档算（宁可等，不可把跑完的结果判成超时）", async () => {
    await runPerf(1);
    await runPerf(1, undefined, 30);
    expect(timeoutOf(post.mock.calls[0])).toBe(timeoutOf(post.mock.calls[1]));
  });
});
