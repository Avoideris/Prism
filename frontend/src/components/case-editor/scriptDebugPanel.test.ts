import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ScriptDebugPanel } from "./ScriptDebugPanel";
import type { ScriptDebugResult } from "@/lib/hooks";

/** 本仓没装 jsdom/testing-library，组件断言走 react-dom/server 的静态标记
 *  （标签文字、命中的色 class 在里面全有）。见 §5.42 的同一手法。 */
const base: ScriptDebugResult = {
  ok: true,
  skipped: false,
  error: null,
  output: "",
  elapsed_ms: 12,
  available: [],
  set_vars: [],
};

const html = (patch: Partial<ScriptDebugResult>, stale = false, language?: string) =>
  renderToStaticMarkup(
    createElement(ScriptDebugPanel, { result: { ...base, ...patch }, stale, language })
  );

describe("ScriptDebugPanel 的判定词", () => {
  it("跳过既不显示成功也不显示失败", () => {
    // 语言不认 / 部署机器没装 quickjs 时脚本一行都没跑：说"失败"会让人去改脚本，说"成功"是撒谎
    const out = html({ ok: false, skipped: true, error: "未安装 quickjs（pip install quickjs）" });
    expect(out).toContain("跳过");
    expect(out).not.toContain(">成功<");
    expect(out).not.toContain(">失败<");
    expect(out).toContain('data-verdict="skipped"');
    expect(out).toContain("text-warning");
  });

  it("成功走 success 色，失败走 destructive 色，两者不混", () => {
    const good = html({ ok: true });
    expect(good).toContain("成功");
    expect(good).toContain("text-success");
    expect(good).toContain('data-verdict="ok"');

    const bad = html({ ok: false, error: "RuntimeError: 库里没这条数据" });
    expect(bad).toContain("失败");
    expect(bad).toContain("text-destructive");
    expect(bad).toContain('data-verdict="failed"');
    // 报错原文要在面板里，不能只剩一个"失败"
    expect(bad).toContain("库里没这条数据");
  });
});

describe("ScriptDebugPanel 的变量清单", () => {
  it("三种 kind 全是中文，后端枚举原值不外泄", () => {
    const out = html({
      set_vars: [
        { name: "订单号", value: "A1", kind: "new" },
        { name: "env", value: "prod", kind: "changed" },
        { name: "flag", value: "1", kind: "same" },
      ],
    });
    expect(out).toContain("新增");
    expect(out).toContain("覆盖原值");
    expect(out).toContain("值未变");
    // §5.42 那三处漏译的形状：存英文、显示时缺一层翻译。这里连原值一起挡住。
    for (const raw of [">new<", ">changed<", ">same<"]) {
      expect(out).not.toContain(raw);
    }
  });

  it("一个变量都没赋时明说后续取不到东西（不是留一片空白）", () => {
    const out = html({ set_vars: [] });
    expect(out).toContain("没有给任何变量赋值");
  });

  it("非字符串值按 JSON 显示，不显示成 [object Object]", () => {
    const out = html({ set_vars: [{ name: "obj", value: { a: 1 }, kind: "new" }] });
    expect(out).toContain("{&quot;a&quot;:1}");
    expect(out).not.toContain("[object Object]");
  });

  it("认不出的 kind 原样透出（漏译要看得见，不许悄悄显示成别的）", () => {
    const out = html({
      set_vars: [{ name: "x", value: "1", kind: "deleted" as ScriptDebugResult["set_vars"][number]["kind"] }],
    });
    expect(out).toContain("deleted");
  });
});

describe("ScriptDebugPanel 的其余诊断位", () => {
  it("可用变量只报名字与个数（值由后端就不回，这里也不该有位置放）", () => {
    const out = html({ available: ["token", "base_url"] });
    expect(out).toContain("2 个项目变量");
    expect(out).toContain("token");
    expect(out).toContain("不回显值");
  });

  it("改了脚本还没重跑时，面板自己声明结果是旧的", () => {
    const fresh = html({ ok: true }, false);
    expect(fresh).not.toContain("改动前那一版");

    const stale = html({ ok: true }, true);
    expect(stale).toContain("改动前那一版");
  });

  it("print 有输出就原样贴，没有就明说没有", () => {
    expect(html({ output: "准备订单\n" })).toContain("准备订单");
    expect(html({ output: "" })).toContain("没有 print 任何内容");
  });

  it("JS 不许说成子进程隔离，输出也不许只叫 print", () => {
    // §5.46 装上 quickjs 之后 JS 真的在跑，但它跑在**本进程内**的 QuickJS 上下文里。
    // 沿用 Python 那句"子进程隔离"是会让人误判安全边界的假话。
    const js = html({ output: "" }, false, "javascript");
    expect(js).toContain("QuickJS");
    expect(js).not.toContain("子进程隔离");
    expect(js).toContain("console.log");
    // 反向对照：不传 language（默认 python）时那句必须还在，否则上面那条断言什么都没量
    const py = html({ output: "" });
    expect(py).toContain("子进程隔离");
    expect(py).not.toContain("QuickJS");
  });
});
