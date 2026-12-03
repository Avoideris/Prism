import { describe, expect, it } from "vitest";
import {
  aggregateMonthly,
  formatCompact,
  heatLevel,
  peakDay,
  sharePercent,
  tokenComposition,
  windowRange,
  type UsageDayPoint,
} from "./usageStats";

function day(day: string, total: number, extra: Partial<UsageDayPoint> = {}): UsageDayPoint {
  return {
    day,
    rows: 1,
    prompt_tokens: total / 2,
    completion_tokens: total / 2,
    total_tokens: total,
    gap_rows: 0,
    ...extra,
    cost: extra.cost ?? 0,
  };
}

describe("peakDay", () => {
  it("取 total_tokens 最大的一天", () => {
    const d = [day("2026-09-01", 10), day("2026-09-02", 99), day("2026-09-03", 50)];
    expect(peakDay(d)?.day).toBe("2026-09-02");
  });

  it("全零 / 空窗口返回 null —— 0 token 的'峰值'是假话", () => {
    expect(peakDay([day("2026-09-01", 0), day("2026-09-02", 0)])).toBeNull();
    expect(peakDay([])).toBeNull();
  });

  it("并列时取先出现的那天（确定性，不随遍历顺序飘）", () => {
    const d = [day("2026-09-01", 50), day("2026-09-02", 50)];
    expect(peakDay(d)?.day).toBe("2026-09-01");
  });
});

describe("sharePercent", () => {
  it("整数百分比；total<=0 是 0 不是 NaN", () => {
    expect(sharePercent(1, 4)).toBe(25);
    expect(sharePercent(1, 3)).toBe(33);
    expect(sharePercent(10, 0)).toBe(0);
    expect(sharePercent(10, -5)).toBe(0);
  });
});

describe("aggregateMonthly", () => {
  it("按 YYYY-MM 求和、升序；月份内各列都累加", () => {
    const d = [
      day("2026-09-02", 10, { gap_rows: 1 }),
      day("2026-08-30", 5),
      day("2026-09-01", 20, { gap_rows: 2 }),
    ];
    const m = aggregateMonthly(d);
    expect(m.map((x) => x.day)).toEqual(["2026-08", "2026-09"]);
    expect(m[1]).toMatchObject({
      rows: 2,
      prompt_tokens: 15,
      completion_tokens: 15,
      total_tokens: 30,
      gap_rows: 3,
    });
  });

  it("不改动入参数组里的行（纯函数纪律）", () => {
    const d = [day("2026-09-01", 10), day("2026-09-02", 20)];
    const before = JSON.stringify(d);
    aggregateMonthly(d);
    expect(JSON.stringify(d)).toBe(before);
  });
});

describe("tokenComposition", () => {
  it("share 是 0–1 的比例；缓存两段默认 0 但占位", () => {
    const { segments, total } = tokenComposition(30, 70);
    expect(total).toBe(100);
    expect(segments.map((s) => s.key)).toEqual([
      "input",
      "output",
      "cacheCreation",
      "cacheRead",
    ]);
    expect(segments[0].share).toBeCloseTo(0.3);
    expect(segments[1].share).toBeCloseTo(0.7);
    expect(segments[2].share).toBe(0);
  });

  it("合计为 0 时每段 share 都是 0（不出 NaN 宽度）", () => {
    const { segments, total } = tokenComposition(0, 0);
    expect(total).toBe(0);
    expect(segments.every((s) => s.share === 0)).toBe(true);
  });
});

describe("heatLevel", () => {
  it("5 档阈值与 ccusage 一致：<5%/<25%/<50%/<75%/≥75%", () => {
    expect(heatLevel(0, 100)).toBe(0);
    expect(heatLevel(4, 100)).toBe(0);
    expect(heatLevel(5, 100)).toBe(1);
    expect(heatLevel(24, 100)).toBe(1);
    expect(heatLevel(25, 100)).toBe(2);
    expect(heatLevel(49, 100)).toBe(2);
    expect(heatLevel(50, 100)).toBe(3);
    expect(heatLevel(74, 100)).toBe(3);
    expect(heatLevel(75, 100)).toBe(4);
    expect(heatLevel(100, 100)).toBe(4);
  });

  it("max<=0 一律 0（空窗口不出深色块）", () => {
    expect(heatLevel(10, 0)).toBe(0);
  });
});

describe("formatCompact", () => {
  it("K/M/B 缩写", () => {
    expect(formatCompact(0)).toBe("0");
    expect(formatCompact(999)).toBe("999");
    expect(formatCompact(1200)).toBe("1.2K");
    expect(formatCompact(3_400_000)).toBe("3.4M");
    expect(formatCompact(5_600_000_000)).toBe("5.6B");
  });
});

describe("windowRange", () => {
  it("all → 空草稿（清除时间筛选）", () => {
    expect(windowRange("all", "2026-09-15")).toEqual({ startLocal: "", endLocal: "" });
  });

  it("7d / 30d 以数据的最后一天为锚向前推（含锚日）", () => {
    expect(windowRange("7d", "2026-09-15")).toEqual({
      startLocal: "2026-09-09T00:00",
      endLocal: "2026-09-15T23:59",
    });
    expect(windowRange("30d", "2026-09-15")).toEqual({
      startLocal: "2026-08-17T00:00",
      endLocal: "2026-09-15T23:59",
    });
  });

  it("跨月/跨年的日期算术不错位", () => {
    expect(windowRange("7d", "2026-03-02")).toEqual({
      startLocal: "2026-02-24T00:00",
      endLocal: "2026-03-02T23:59",
    });
    expect(windowRange("7d", "2026-01-03")).toEqual({
      startLocal: "2025-12-28T00:00",
      endLocal: "2026-01-03T23:59",
    });
  });

  it("month → 锚日所在自然月的 1 号到锚日", () => {
    expect(windowRange("month", "2026-09-15")).toEqual({
      startLocal: "2026-09-01T00:00",
      endLocal: "2026-09-15T23:59",
    });
  });
});
