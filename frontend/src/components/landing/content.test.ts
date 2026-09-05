import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  BADGE,
  BUILTIN_COUNT,
  CTA_LABEL,
  HEADLINE,
  MODULE_COUNT,
  NAV,
  PAGE_COUNT,
  PAGE_PATHS,
  SUBTEXT,
} from "./content";
import { navigation } from "@/config/navigation";

/**
 * 门面页文案与数字的出处断言。
 *
 * 存在理由是本仓的一条硬教训：登录页立方体六面刻着 pytest 用法，其中三条平台压根没有，
 * 靠肉眼看了十几轮都没看出来。结论写进了判据 —— **界面上的技术名词与数字必须指得出出处，
 * 没有断言的文案一定会漂成假话**。所以这里做三件事：
 *   ① 数字确实是算出来的，不是手抄的（改一处源，界面跟着变）
 *   ② 那个唯一手写的数字（内置函数条数）跨语言核对后端 Python 注册表
 *   ③ 文案里不许出现口号，也不许出现平台没有的 pytest 用法
 */

/** 仓库根：本文件在 frontend/src/components/landing/ 下，往上四级。 */
const REPO_ROOT = resolve(__dirname, "../../../..");

describe("数字有出处", () => {
  it("功能页数 = 导航树叶子路径数，且路径不重复", () => {
    expect(PAGE_COUNT).toBe(PAGE_PATHS.length);
    expect(PAGE_COUNT).toBeGreaterThan(0);
    expect(new Set(PAGE_PATHS).size).toBe(PAGE_COUNT);
    // 叶子必须真的是叶子：带 children 的节点不该被数进来
    const withKids = navigation.filter((n) => n.children?.length).length;
    expect(withKids).toBeGreaterThan(0);
  });

  it("模块数 = 导航树顶层节点数", () => {
    expect(MODULE_COUNT).toBe(navigation.length);
  });

  /**
   * 跨语言那条：内置函数注册表在后端 Python 里，前端只能钉一个常量。
   * 直接解析 `builtins.py` 数 `Builtin("…"` 的出现次数 —— 加一个函数不同步这里就红。
   * 正则要容忍 `Builtin(` 与函数名之间换行（长条目在源文件里是折行写的）。
   */
  it("内置函数条数 = 后端 REGISTRY 条数", () => {
    const py = readFileSync(
      resolve(REPO_ROOT, "backend/app/runner/builtins.py"),
      "utf-8",
    );
    const names = [...py.matchAll(/Builtin\(\s*"([A-Za-z0-9_]+)"/g)].map((m) => m[1]);
    expect(new Set(names).size).toBe(names.length); // 注册表里没有重名
    expect(BUILTIN_COUNT).toBe(names.length);
  });

  /**
   * 徽标条上的两个数字必须是**算出来的那两个**。
   * 这条是防手抄：有人把 `21` 直接敲进 BADGE 字面量，加一页之后它就成了假话。
   */
  it("徽标条上的两个数字来自那两个常量", () => {
    expect(BADGE).toContain(String(PAGE_COUNT));
    expect(BADGE).toContain(String(BUILTIN_COUNT));
    // 也不许出现 "20+" 这种约数：约数没有出处
    const nums = BADGE.match(/\d+\+?/g) ?? [];
    expect(nums).toEqual([String(PAGE_COUNT), String(BUILTIN_COUNT)]);
  });
});

describe("文案不说平台没有的事", () => {
  const copy = [BADGE, HEADLINE, SUBTEXT, CTA_LABEL].join(" ");

  /**
   * 口号 + 平台没有的 pytest 用法。中间那几条是 2026-08-19 从立方体上撤下来的，
   * 撤下来的理由见 `content.ts` 头注 —— 别让它们从文案这一侧摸回来。
   */
  const BANNED = [
    "测试即代码",
    "断言即契约",
    "夹具",
    "-n auto",
    "xdist",
    "conftest",
    "fixture",
    "业界领先",
    "赋能",
    "一站式",
  ];

  it("没有口号，也没有平台不具备的用法", () => {
    for (const w of BANNED) expect(copy).not.toContain(w);
  });

  it("说到了执行链路里真实存在的两个事实", () => {
    // 用例编译成 pytest 测试项（runner/test_atp_cases.py::pytest_generate_tests）
    expect(copy).toContain("pytest 测试项");
    // 报告归档为 Allure（pytest_driver 的 --alluredir）
    expect(copy).toContain("Allure");
  });

  /**
   * 标题与副文案都是**单串**，靠容器折行。
   * 上一版是按设计稿手工断行的数组，这一版容器只有 320px 且字号随断点变，
   * 手写断行会在某一档留下孤字 —— 这条钉住"别退回数组"。
   */
  it("标题与副文案是单串，不是手工断行的数组", () => {
    for (const s of [HEADLINE, SUBTEXT, BADGE, CTA_LABEL]) {
      expect(typeof s).toBe("string");
      expect(s.trim()).toBe(s); // 首尾没有多余空白（JSX 里会渲染出来）
      expect(s).not.toContain("\n");
      expect(s.length).toBeGreaterThan(0);
    }
    // 标题得能在 320px / 28px 下折成 2~3 行：太长就不是标题了
    expect(HEADLINE.length).toBeLessThanOrEqual(34);
  });
});

describe("门面导航指向真实存在的页", () => {
  it("四条都取到了真实路径，且标题在导航树里对得上", () => {
    expect(NAV).toHaveLength(4);
    const titles = navigation.map((n) => n.title);
    for (const e of NAV) {
      // 标题必须是导航树里的顶层节点名（写错就红，不会静默落到 /dashboard）
      expect(titles).toContain(e.title);
      // 路径必须是真实存在的叶子页
      expect(PAGE_PATHS).toContain(e.path);
    }
    expect(new Set(NAV.map((e) => e.path)).size).toBe(NAV.length);
  });
});
