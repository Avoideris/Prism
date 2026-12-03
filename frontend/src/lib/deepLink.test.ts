import { describe, expect, it, vi } from "vitest";
import { emit, pushDeepLink, readParam, subscribe } from "./deepLink";

describe("readParam", () => {
  it("取到值", () => {
    expect(readParam("?record=12", "record")).toBe("12");
    expect(readParam("record=12", "record")).toBe("12"); // 不带问号也吃
    expect(readParam("?a=1&session=7&b=2", "session")).toBe("7");
  });

  it("缺参数 / 空串 / 空值一律给 null（调用方只需判一次）", () => {
    expect(readParam("", "record")).toBeNull();
    expect(readParam("?", "record")).toBeNull();
    expect(readParam("?other=1", "record")).toBeNull();
    // ?record= 是"有键没值"，当成没传，否则下游会拿空串去请求 /records/
    expect(readParam("?record=", "record")).toBeNull();
  });

  it("百分号编码解回原值", () => {
    expect(readParam("?q=%E6%89%A7%E8%A1%8C", "q")).toBe("执行");
  });
});

describe("pushDeepLink", () => {
  it("拼出 path?key=value 并调用传入的 push", () => {
    const push = vi.fn();
    pushDeepLink(push, "/execution/records", "record", 12);
    expect(push).toHaveBeenCalledWith("/execution/records?record=12");
  });

  it("值做编码，不把裸字符直接塞进地址", () => {
    const push = vi.fn();
    pushDeepLink(push, "/ai/chat", "session", "a b&c");
    expect(push).toHaveBeenCalledWith("/ai/chat?session=a%20b%26c");
  });

  it("push 完会 emit —— 已在目标页时 push 不重挂组件，靠它叫醒订阅者", () => {
    const push = vi.fn();
    // 没有订阅者时 emit 必须是安全的空操作（弹层关着、目标页没打开就是这种情况）
    expect(() => pushDeepLink(push, "/ai/chat", "session", 7)).not.toThrow();
    expect(() => emit("session", "7")).not.toThrow();
  });

  it("emit 自带新值，不回头读地址（本轮真 Bug 的回归）", () => {
    // 早先 emit 只是"叫订阅者重读 window.location"。但 router.push 是异步的，
    // 推完那一刻地址还是旧的 → 重读拿到上一条的 id → 值没变 → 弹窗不开，
    // 而地址栏随后才更新、再没人叫醒它。症状只在"已经停在目标页"这条路径上犯。
    //
    // 这里是 node 环境、**根本没有 window**：能跑通就意味着这条链路上没人摸 location。
    const seen: Array<[string, string | null]> = [];
    const off = subscribe((k, v) => seen.push([k, v]));
    try {
      pushDeepLink(vi.fn(), "/execution/records", "record", 24);
      expect(seen).toEqual([["record", "24"]]);
    } finally {
      off();
    }
    // 退订后不再收
    pushDeepLink(vi.fn(), "/execution/records", "record", 25);
    expect(seen).toHaveLength(1);
  });

  it("只有同名 key 的订阅者才该动（两个深链页同时挂着时不能互相串台）", () => {
    const hits: string[] = [];
    const off = subscribe((k, v) => {
      if (k === "session") hits.push(String(v));
    });
    try {
      emit("record", "99");
      expect(hits).toEqual([]);
      emit("session", "7");
      expect(hits).toEqual(["7"]);
    } finally {
      off();
    }
  });
});
