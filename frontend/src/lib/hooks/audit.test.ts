import { describe, expect, it } from "vitest";
import {
  AUDIT_ACTOR_TYPES,
  AUDIT_OUTCOMES,
  activeFilterCount,
  actorLabel,
  actorTypeLabel,
  buildAuditQuery,
  buildSelectedAuditExportUrl,
  outcomeLabel,
  targetLabel,
  toIsoFromLocalInput,
  type AuditLogItem,
} from "./audit";

/**
 * 审计数据层（§1.12e）。
 *
 * 这里测的全是**纯函数**，因为它们是"请求发出去了、结果不对"那类错的高发区：
 * 空值被当成筛选条件（后端静默返回空列表）、时间丢了时区（差 8 小时）、
 * 认不出的取值渲染成空白（与"这条没有结果"分不出来）。
 * 这些错都不会抛异常，只会在界面上呈现成"看起来很正常"的样子。
 */

function makeItem(overrides: Partial<AuditLogItem> = {}): AuditLogItem {
  return {
    id: 1,
    created_at: "2026-09-16T02:00:00+00:00",
    request_id: null,
    trace_id: null,
    actor_type: "user",
    actor_id: null,
    actor_name: null,
    action: null,
    target_type: null,
    target_id: null,
    method: "POST",
    path: "/api/v1/x",
    status_code: 200,
    outcome: "success",
    summary: null,
    detail: null,
    ip: null,
    user_agent: null,
    duration_ms: 1,
    ...overrides,
  };
}

describe("buildAuditQuery", () => {
  it("没有过滤条件时只有分页参数", () => {
    expect(buildAuditQuery({}, 1, 20)).toBe("page=1&page_size=20");
  });

  it("空串过滤条件不出现（不能变成 `?action=`）", () => {
    // `?action=` 在后端是**空串而不是 None** → `WHERE action = ''` → 静默空列表。
    // 用户会读成"这段时间没人做过这个动作"。
    expect(buildAuditQuery({ action: "", path: "   ", outcome: "" }, 1, 20)).toBe(
      "page=1&page_size=20"
    );
  });

  it("过滤值 trim 后发送", () => {
    expect(buildAuditQuery({ path: " /api/v1/x " }, 2, 50)).toBe(
      "path=%2Fapi%2Fv1%2Fx&page=2&page_size=50"
    );
  });

  it("page / page_size 由参数说了算，filter 里的同名键劫持不了", () => {
    // 分页口径只有一处（调用方传进来的 page/pageSize）。让 filters 里的同名键
    // 覆盖过去，就会出现"翻页翻不动"而没有任何报错。
    const qs = buildAuditQuery(
      { page: "999", page_size: "1" } as unknown as Record<string, string>,
      3,
      20
    );
    const sp = new URLSearchParams(qs);
    expect(sp.get("page")).toBe("3");
    expect(sp.get("page_size")).toBe("20");
  });
});

describe("toIsoFromLocalInput", () => {
  it("本地时间串 → 带时区的 ISO，且表示同一时刻", () => {
    const local = "2026-09-16T10:00";
    const iso = toIsoFromLocalInput(local);
    expect(iso).toBeDefined();
    // 核心不变量：转换后解析出来的**时刻**必须与本地串解析出来的一致
    expect(new Date(iso as string).getTime()).toBe(new Date(local).getTime());
  });

  it("输出必须带时区标记（不带就是差 8 小时的那个 bug）", () => {
    // 后端 `Query(None)` 的 datetime 对**不带偏移量**的串按 UTC 解释。
    // `datetime-local` 给的正是那种串，所以原样发出去就是 8 小时时差。
    expect(/(Z|[+-]\d{2}:?\d{2})/.test("2026-09-16T10:00")).toBe(false);
    expect(toIsoFromLocalInput("2026-09-16T10:00")).toMatch(/(Z|[+-]\d{2}:?\d{2})/);
  });

  it("空输入 → undefined（整个条件不出现，而不是发一个空串）", () => {
    expect(toIsoFromLocalInput("")).toBeUndefined();
    expect(toIsoFromLocalInput("   ")).toBeUndefined();
  });

  it("解析不出来的值 → undefined，绝不发 Invalid Date", () => {
    expect(toIsoFromLocalInput("不是时间")).toBeUndefined();
    expect(toIsoFromLocalInput("2026-13-45T99:99")).toBeUndefined();
  });
});

describe("activeFilterCount", () => {
  it("只数真的填了的条件", () => {
    expect(activeFilterCount({})).toBe(0);
    expect(activeFilterCount({ outcome: "", path: "  " })).toBe(0);
    expect(activeFilterCount({ outcome: "denied", path: "  " })).toBe(1);
    expect(activeFilterCount({ outcome: "denied", actor_type: "user", method: "DELETE" })).toBe(3);
  });

  it("计数的键集合覆盖所有过滤字段（漏一个会让空态文案说少）", () => {
    // 每个字段都给一个真值，计数必须等于字段总数 —— 加了新过滤字段却忘了
    // 加进 FILTER_KEYS 时这条会红（空态会谎报"已应用 3 个筛选条件"）。
    const all = {
      outcome: "denied",
      actor_type: "user",
      method: "POST",
      action: "user.create",
      path: "/api/v1/x",
      request_id: "req-1",
      start: "2026-09-16T02:00:00.000Z",
      end: "2026-09-16T03:00:00.000Z",
    };
    expect(activeFilterCount(all)).toBe(Object.keys(all).length);
  });
});

describe("取值文案", () => {
  it("认不出的取值原样显示，不留白", () => {
    // 后端新增一个 outcome 时，界面上看得见那个值；渲染成空白的话
    // 与"这条记录没有结果"分不出来。
    expect(outcomeLabel("success")).toBe("成功");
    expect(outcomeLabel("partial")).toBe("partial");
    expect(actorTypeLabel("ci_token")).toBe("CI 令牌");
    expect(actorTypeLabel("robot")).toBe("robot");
  });

  it("取值域是数组且非空（空数组会让筛选下拉只剩「全部」）", () => {
    expect(AUDIT_OUTCOMES.length).toBeGreaterThan(0);
    expect(AUDIT_ACTOR_TYPES.length).toBeGreaterThan(0);
  });
});

describe("actorLabel", () => {
  it("优先用 actor_name（后端存的当时快照）", () => {
    // 用户改名/删号后，审计行里的名字不该跟着变 —— 审计的意义就是"当时是谁"。
    expect(actorLabel(makeItem({ actor_name: "alice", actor_id: 7 }))).toBe("alice");
  });

  it("没有名字时退到「类型 #id」", () => {
    expect(actorLabel(makeItem({ actor_type: "user", actor_id: 7 }))).toBe("用户 #7");
    expect(actorLabel(makeItem({ actor_type: "ci_token", actor_id: 3 }))).toBe("CI 令牌 #3");
  });

  it("连 id 都没有（匿名/系统）只给类型", () => {
    expect(actorLabel(makeItem({ actor_type: "anonymous", actor_id: null }))).toBe("匿名");
    expect(actorLabel(makeItem({ actor_type: "system", actor_id: null }))).toBe("系统");
  });
});

describe("targetLabel", () => {
  it("没有目标时给空串（调用方自己决定画不画占位符）", () => {
    expect(targetLabel(makeItem())).toBe("");
  });

  it("有目标时给 type#id", () => {
    expect(targetLabel(makeItem({ target_type: "user", target_id: "7" }))).toBe("user#7");
    // 只缺一半也要看得见，不能整段吞掉
    expect(targetLabel(makeItem({ target_type: "user", target_id: null }))).toBe("user#?");
  });
});

describe("buildSelectedAuditExportUrl", () => {
  it("sends each selected ID as a separate query parameter", () => {
    expect(buildSelectedAuditExportUrl([5, 2], "csv")).toBe(
      "/api/v1/audit-logs/export?ids=5&ids=2"
    );
    expect(buildSelectedAuditExportUrl([5, 2], "json")).toBe(
      "/api/v1/audit-logs/export?ids=5&ids=2&format=json"
    );
  });
  it("rejects empty selection", () => {
    expect(() => buildSelectedAuditExportUrl([], "csv")).toThrow("至少选择");
  });
});
