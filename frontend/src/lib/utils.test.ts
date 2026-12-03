import { describe, expect, it } from "vitest";
import {
  TRIGGER_LABEL,
  cn,
  formatDate,
  formatDateTime,
  formatRelativeTime,
  parseServerTime,
  triggerLabel,
} from "./utils";

describe("parseServerTime", () => {
  const utcMs = Date.UTC(2026, 7, 19, 2, 37, 39, 172);

  it("不带时区的后端时间按 UTC 解析（不按本地时区）", () => {
    // 本机是东八区：按本地解释会差 8 小时，页面上就是「处理中 · 28802s」
    expect(parseServerTime("2026-08-19T02:37:39.172325")).toBe(utcMs);
    expect(parseServerTime("2026-08-19T02:37:39.172")).toBe(utcMs);
  });

  it("已经带时区的照原样解析", () => {
    expect(parseServerTime("2026-08-19T02:37:39.172Z")).toBe(utcMs);
    // +08:00 的 10:37:39 就是 UTC 的 02:37:39
    expect(parseServerTime("2026-08-19T10:37:39.172+08:00")).toBe(utcMs);
  });

  it("空值/垃圾值给 null，让调用方自己兜底", () => {
    expect(parseServerTime(null)).toBeNull();
    expect(parseServerTime(undefined)).toBeNull();
    expect(parseServerTime("")).toBeNull();
    expect(parseServerTime("不是时间")).toBeNull();
  });
});

describe("formatDateTime", () => {
  // 断言全部写成"同一时刻的几种写法必须渲染成同一个串"，不写死 08:00 之类的绝对值：
  // 取证机器与 CI 的 TZ 不一定相同，写死就成了测试环境断言而不是行为断言。
  it("不带时区的后端时间按 UTC 解释，与显式 Z / +08:00 渲染一致", () => {
    const naive = formatDateTime("2026-08-19T02:37:39.172325");
    expect(naive).toBe(formatDateTime("2026-08-19T02:37:39.172Z"));
    expect(naive).toBe(formatDateTime("2026-08-19T10:37:39.172+08:00"));
  });

  it("渲染成年月日时分秒，不是把 ISO 串原样吐出来", () => {
    // 「Skills 产物库 → 生成时间」原本直接渲染 a.created_at，页面上就是 2026-08-19T02:37:39
    const text = formatDateTime("2026-08-19T02:37:39.172Z");
    expect(text).not.toContain("T");
    expect(text).toMatch(/^\d{4}\/\d{2}\/\d{2}\s+\d{2}:\d{2}:\d{2}$/);
  });

  it("空值给占位符，可自定义", () => {
    expect(formatDateTime(null)).toBe("—");
    expect(formatDateTime("")).toBe("—");
    expect(formatDateTime("不是时间")).toBe("—");
    expect(formatDateTime(null, "未生成")).toBe("未生成");
  });

  it("formatDate 只到天", () => {
    expect(formatDate("2026-08-19T02:37:39.172Z")).toMatch(/^\d{4}\/\d{2}\/\d{2}$/);
    expect(formatDate(null)).toBe("—");
  });
});

describe("formatRelativeTime", () => {
  // 基准时刻显式传入：不然测试跟着挂钟走，跑到整点边界就飘
  const now = Date.UTC(2026, 7, 19, 12, 0, 0);
  const at = (offsetMs: number) => new Date(now - offsetMs).toISOString();

  it("一分钟内是刚刚", () => {
    expect(formatRelativeTime(at(0), now)).toBe("刚刚");
    expect(formatRelativeTime(at(59_000), now)).toBe("刚刚");
  });

  it("分钟 / 小时 / 昨天 逐级进位", () => {
    expect(formatRelativeTime(at(60_000), now)).toBe("1 分钟前");
    expect(formatRelativeTime(at(59 * 60_000), now)).toBe("59 分钟前");
    expect(formatRelativeTime(at(60 * 60_000), now)).toBe("1 小时前");
    expect(formatRelativeTime(at(23 * 3600_000), now)).toBe("23 小时前");
    expect(formatRelativeTime(at(24 * 3600_000), now)).toBe("昨天");
    expect(formatRelativeTime(at(47 * 3600_000), now)).toBe("昨天");
  });

  it("超过两天给日期，不再数天数", () => {
    const text = formatRelativeTime(at(72 * 3600_000), now);
    expect(text).toMatch(/^\d{2}\/\d{2}$/);
    expect(text).not.toContain("前");
  });

  it("未来时间按刚刚处理，不出现负数", () => {
    // 后端与浏览器时钟不同步时真会拿到"未来"的 created_at
    expect(formatRelativeTime(at(-5 * 60_000), now)).toBe("刚刚");
  });

  it("不带时区的后端时间按 UTC 解释（与显式 Z 一致）", () => {
    // 差 8 小时在相对时间里会离谱到「8 小时前」写在刚发生的事上
    expect(formatRelativeTime("2026-08-19T11:59:30", now)).toBe("刚刚");
    expect(formatRelativeTime("2026-08-19T11:59:30Z", now)).toBe("刚刚");
  });

  it("空值给占位符", () => {
    expect(formatRelativeTime(null, now)).toBe("—");
    expect(formatRelativeTime("不是时间", now)).toBe("—");
    expect(formatRelativeTime(undefined, now, "")).toBe("");
  });
});

describe("triggerLabel", () => {
  it("后端枚举全部有中文译名（漏一个就是界面上露一个英文）", () => {
    expect(triggerLabel("manual")).toBe("手动");
    expect(triggerLabel("ci")).toBe("CI");
    expect(triggerLabel("schedule")).toBe("定时");
    // 后端 execution_records.triggered_by 的注释就写着这三个值，一个不许漏
    for (const raw of ["manual", "ci", "schedule"]) {
      expect(Object.keys(TRIGGER_LABEL)).toContain(raw);
    }
  });

  it("认不出的值原样透出，不藏成占位符", () => {
    // 后端以后加了新枚举值，界面上露出原值才有人来补一行；显示成「—」就藏没了
    expect(triggerLabel("webhook_v2")).toBe("webhook_v2");
  });

  it("空值才给占位符", () => {
    expect(triggerLabel(null)).toBe("—");
    expect(triggerLabel(undefined)).toBe("—");
    expect(triggerLabel("")).toBe("—");
    expect(triggerLabel(null, "")).toBe("");
  });
});


describe("cn", () => {
  it("自定义字号类不覆盖前景色（主色/危险按钮文字不能丢）", () => {
    expect(cn("bg-primary text-primary-foreground", "text-body")).toContain(
      "text-primary-foreground"
    );
    expect(cn("bg-primary text-primary-foreground", "text-body")).toContain("text-body");
    expect(cn("bg-destructive text-destructive-foreground", "text-small")).toContain(
      "text-destructive-foreground"
    );
    expect(cn("text-caption text-muted-foreground")).toContain("text-muted-foreground");
  });

  it("相同语义类取后值、不同语义类共存", () => {
    expect(cn("p-2 p-4")).toBe("p-4");
    expect(cn("text-primary-foreground text-muted-foreground")).toBe(
      "text-muted-foreground"
    );
  });
});
