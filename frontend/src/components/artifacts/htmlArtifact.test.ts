/** prepareHtmlArtifact：HTML 产物在 iframe 里跑之前的隔离预处理。
 *
 * 这段逻辑是整个产物预览里风险最高的一处：HTML 产物带 `allow-scripts` 在
 * iframe 里执行，脚本一旦碰到真的 `localStorage`，读写的就是**本站源**的存储
 * ——token 就在那里。垫片把脚本里的 localStorage 全部改写成一个内存对象，
 * 产物照常"能存能取"，但存的是自己那份沙堆。
 *
 * 改写靠正则，正则的边界最容易在后续重构里被悄悄改坏，且坏了以后产物功能
 * 完全正常（照样能存能取），只是存到了真 localStorage 上——没有任何肉眼可见
 * 的症状。所以这里逐条钉死边界。
 */
import { describe, it, expect } from "vitest";

import { prepareHtmlArtifact } from "./htmlArtifact";

const SHIM = "__prismArtifactStorage";

describe("prepareHtmlArtifact", () => {
  it("把裸 localStorage 换成内存垫片", () => {
    const out = prepareHtmlArtifact(
      `<html><body><script>localStorage.setItem("k", "v");</script></body></html>`
    );
    expect(out).toContain(`${SHIM}.setItem("k", "v")`);
    // 改写后不得再有"裸"的 localStorage 调用
    expect(out).not.toMatch(/(^|[^\w$.])localStorage\s*\./);
  });

  it("把 window/globalThis/self 前缀的 localStorage 一并换掉", () => {
    for (const prefix of ["window", "globalThis", "self"]) {
      const out = prepareHtmlArtifact(
        `<script>${prefix}.localStorage.getItem("t");</script>`
      );
      expect(out).toContain(`window.${SHIM}.getItem("t")`);
      expect(out).not.toContain(`${prefix}.localStorage`);
    }
  });

  it("容忍前缀与点号之间的空白（window . localStorage）", () => {
    const out = prepareHtmlArtifact(`<script>window . localStorage .clear();</script>`);
    // 必须断言**改写后的脚本原文**：垫片自己那段就含
    // "window.__prismArtifactStorage"，只写 toContain 会被垫片喂饱，
    // 前缀正则坏掉（不再容忍空白）也测不出来。
    expect(out).toContain(`<script>window.${SHIM} .clear();</script>`);
  });

  it("不碰 myLocalStorage / obj.localStorage 这类同名成员", () => {
    // `[^\w$.]` 的作用：前面是字母或点号就不算裸 localStorage。
    // 放宽成 \b 会把 store.localStorage 一起改掉，产物自己的对象被改名，直接崩。
    const src = `<script>var myLocalStorage = 1; store.localStorage.get();</script>`;
    const out = prepareHtmlArtifact(src);
    expect(out).toContain("myLocalStorage");
    expect(out).toContain("store.localStorage.get()");
  });

  it("外链脚本（有 src）原样放过，不去改它的 body", () => {
    const src = `<script src="https://cdn.example.com/a.js">localStorage.x</script>`;
    const out = prepareHtmlArtifact(src);
    expect(out).toContain(`<script src="https://cdn.example.com/a.js">localStorage.x</script>`);
  });

  it("垫片插在第一个 script 之前，保证脚本运行时它已就位", () => {
    // 样本必须把 script 写在 <head> 里（真实产物就是这个形态）。
    // 若样本无 head，删掉“script 优先”后会落到“插最前面”的兜底分支，
    // 垫片依旧在脚本之前——用例就失去了牙（变异测试实测未捕获）。
    const out = prepareHtmlArtifact(
      `<html><head><title>t</title><script>localStorage.a</script></head><body>x</body></html>`
    );
    const shimAt = out.indexOf("var __prismArtifactStorage");
    const scriptAt = out.indexOf(`${SHIM}.a`);
    expect(shimAt).toBeGreaterThanOrEqual(0);
    expect(shimAt).toBeLessThan(scriptAt);
  });

  it("没有 script 时插进 </head> 之前", () => {
    const out = prepareHtmlArtifact(`<html><head><title>x</title></head><body>y</body></html>`);
    const shimAt = out.indexOf("var __prismArtifactStorage");
    // 必须落在 head **内部**。只断言“在 </head> 之前”是没牙的：
    // 删掉 head 分支后垫片被插到最前面（位置 0），照样满足那个断言。
    expect(shimAt).toBeGreaterThan(out.indexOf("<head>"));
    expect(shimAt).toBeLessThan(out.indexOf("</head>"));
  });

  it("既无 script 又无 head 时插在最前面", () => {
    const out = prepareHtmlArtifact(`<div>纯片段</div>`);
    expect(out.startsWith("<script>")).toBe(true);
    expect(out).toContain("<div>纯片段</div>");
  });

  it("垫片本身可用：存取删清与 length/key 都对得上", () => {
    // 直接把垫片那段 IIFE 抠出来跑，验证它真是个能用的 Storage，
    // 而不只是"存在"。产物拿它当 localStorage 使，缺一个方法就报错。
    const shim = prepareHtmlArtifact("<div/>").match(
      /<script>([\s\S]*?)<\/script>/
    )?.[1];
    expect(shim).toBeTruthy();
    const win: Record<string, unknown> = {};
    new Function("window", shim!)(win);
    const s = win.__prismArtifactStorage as Storage;

    expect(s.getItem("nope")).toBeNull();
    s.setItem("a", "1");
    s.setItem("b", 2 as unknown as string); // 产物可能塞非字符串
    expect(s.getItem("a")).toBe("1");
    expect(s.getItem("b")).toBe("2");
    expect(s.length).toBe(2);
    expect(s.key(0)).toBe("a");
    expect(s.key(9)).toBeNull();
    s.removeItem("a");
    expect(s.getItem("a")).toBeNull();
    expect(s.length).toBe(1);
    s.clear();
    expect(s.length).toBe(0);
  });

  it("多个 script 全部改写，不是只改第一个", () => {
    const out = prepareHtmlArtifact(
      `<script>localStorage.a</script><script>localStorage.b</script>`
    );
    expect(out).toContain(`${SHIM}.a`);
    expect(out).toContain(`${SHIM}.b`);
  });

  it("大写 <SCRIPT> 一样改写", () => {
    // HTML 标签大小写不敏感，产物里真会出现 <SCRIPT>。
    // 正则一旦丢了 i 标志，这类脚本会整个绕过改写直接摸到真 localStorage，
    // 而产物功能看着完全正常——没有任何肉眼可见的症状。
    const out = prepareHtmlArtifact(`<SCRIPT>localStorage.setItem("k","v")</SCRIPT>`);
    expect(out).toContain(`${SHIM}.setItem("k","v")`);
  });
});
