// xmindParse 测试：现场用 fflate 造两种版本的 .xmind 包再解析回来。
import { describe, expect, it } from "vitest";
import { strToU8, zipSync } from "fflate";
import { isXmindFile, parseXmind } from "./xmindParse";

const XMIND_2021 = [
  {
    id: "sheet1",
    title: "测试方案",
    rootTopic: {
      title: "登录模块",
      children: {
        attached: [
          {
            title: "账号密码",
            children: {
              attached: [{ title: "正确登录" }, { title: "密码错误" }],
            },
          },
          { title: "验证码" },
        ],
      },
    },
  },
  { id: "sheet2", title: "第二画布", rootTopic: { title: "根2" } },
];

const XMIND_8_XML = `<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2" timestamp="1" version="2.0">
  <sheet id="s1" timestamp="1">
    <topic id="t1" timestamp="1">
      <title>中心主题</title>
      <children>
        <topics type="attached">
          <topic id="t2"><title>分支一</title>
            <children><topics type="attached"><topic id="t3"><title>孙子</title></topic></topics></children>
          </topic>
          <topic id="t4"><title>分支二</title></topic>
        </topics>
        <topics type="detached">
          <topic id="t5"><title>游离主题不应出现</title></topic>
        </topics>
      </children>
    </topic>
    <title>画布标题</title>
  </sheet>
</xmap-content>`;

describe("parseXmind · XMind 2021（content.json）", () => {
  const doc = parseXmind(zipSync({ "content.json": strToU8(JSON.stringify(XMIND_2021)) }));

  it("识别为 2021 格式并解析多画布", () => {
    expect(doc.format).toBe("xmind-2021");
    expect(doc.sheets.map((s) => s.title)).toEqual(["测试方案", "第二画布"]);
  });

  it("主题树按 children.attached 递归", () => {
    const root = doc.sheets[0].root;
    expect(root.title).toBe("登录模块");
    expect(root.children.map((c) => c.title)).toEqual(["账号密码", "验证码"]);
    expect(root.children[0].children.map((c) => c.title)).toEqual(["正确登录", "密码错误"]);
  });
});

describe("parseXmind · XMind 8（content.xml）", () => {
  const doc = parseXmind(zipSync({ "content.xml": strToU8(XMIND_8_XML) }));

  it("识别为 xmind-8 格式，画布标题取 <sheet><title>", () => {
    expect(doc.format).toBe("xmind-8");
    expect(doc.sheets).toHaveLength(1);
    expect(doc.sheets[0].title).toBe("画布标题");
  });

  it("attached 分支进树，detached 不进", () => {
    const root = doc.sheets[0].root;
    expect(root.title).toBe("中心主题");
    expect(root.children.map((c) => c.title)).toEqual(["分支一", "分支二"]);
    expect(root.children[0].children[0].title).toBe("孙子");
  });
});

describe("parseXmind · 非法输入", () => {
  it("不是 ZIP 抛明话错误", () => {
    expect(() => parseXmind(new Uint8Array([1, 2, 3, 4, 5]))).toThrow(/不是有效的 XMind/);
  });

  it("ZIP 里没有 content.* 也抛错", () => {
    const zip = zipSync({ "meta.json": strToU8("{}") });
    expect(() => parseXmind(zip)).toThrow(/content\.json/);
  });
});

describe("isXmindFile", () => {
  it("按扩展名识别", () => {
    expect(isXmindFile("方案.xmind")).toBe(true);
    expect(isXmindFile("方案.XMIND")).toBe(true);
    expect(isXmindFile("方案.xlsx")).toBe(false);
  });
});
