import { describe, expect, it } from "vitest";
import { jsonPathOf, segmentToken, suggestVarName } from "./jsonpath";
import cases from "./jsonpath.cases.json";

/**
 * 这份用例文件**后端也在读**（backend/tests/test_extractors.py）：那边断同一条 expr
 * 解析得出、且从同一份 doc 上取到同一个 value。所以这里断的不只是"字符串没变"，
 * 而是"界面生成的写法后端认识"。加写法请两处都加。
 */
describe("JSONPath 生成器与后端方言同口径", () => {
  it("用例文件里的每条 segments 都生成出预期表达式", () => {
    for (const c of cases.cases) {
      expect(jsonPathOf(c.segments), c.why).toBe(c.expr);
    }
  });

  it("看起来像下标的对象键写 .0，不写 [0]（后端 [0] 只当数组下标）", () => {
    expect(segmentToken("0")).toBe(".0");
    expect(segmentToken(0)).toBe("[0]");
  });

  it("键名带点 / 中括号 / 首尾空白一律走引号形式（后端对裸键做了 strip）", () => {
    expect(segmentToken("a.b")).toBe("['a.b']");
    expect(segmentToken("a[0]")).toBe("['a[0]']");
    expect(segmentToken(" pad ")).toBe("[' pad ']");
    expect(segmentToken("\ttab")).toBe("['\ttab']");
  });

  it("键里只有单引号时仍走裸键（后端 [^.[]]+ 吃得下引号）", () => {
    expect(segmentToken("it's")).toBe(".it's");
  });

  it("带点又带引号：换成另一种引号包", () => {
    expect(segmentToken("a.b'c")).toBe('["a.b\'c"]');
    expect(segmentToken('a.b"c')).toBe("['a.b\"c']");
  });

  it("单双引号都有 / 空键：方言表达不了，返回 null 而不是拼一条恒失败的", () => {
    expect(segmentToken("a.'\"b")).toBeNull();
    expect(segmentToken("")).toBeNull();
    expect(jsonPathOf(["data", ""])).toBeNull();
    expect(jsonPathOf(["data", "a.'\"b"])).toBeNull();
  });

  it("空路径就是 $（整段响应体）", () => {
    expect(jsonPathOf([])).toBe("$");
  });
});

describe("变量名建议", () => {
  it("取末段键名，不把整条路径串起来", () => {
    expect(suggestVarName(["data", "access_token"])).toBe("access_token");
    expect(suggestVarName(["a", "b", "c"])).toBe("c");
  });

  it("末段是下标时带上下标；负下标叫 last（洗成 _1 会被误读成正数）", () => {
    expect(suggestVarName(["data", "list", 0])).toBe("list_0");
    expect(suggestVarName(["data", "list", -1])).toBe("list_last");
    expect(suggestVarName(["data", "list", 0, "id"])).toBe("id");
  });

  it("不能进变量名的字符换成下划线，中文原样留着（${姓名} 是合法变量名）", () => {
    expect(suggestVarName(["data", "a.b"])).toBe("a_b");
    expect(suggestVarName(["X-Token"])).toBe("X_Token");
    expect(suggestVarName([" pad "])).toBe("pad");
    expect(suggestVarName(["深层", "名称"])).toBe("名称");
  });

  it("数字开头补前缀，空名兜到 body（整段响应）", () => {
    expect(suggestVarName(["data", "0"])).toBe("v_0");
    expect(suggestVarName([])).toBe("body");
    expect(suggestVarName(["!!!"])).toBe("body");
  });

  it("与已有变量名撞了补 _2 / _3：变量表是 dict，同名后一条会静默盖掉前一条", () => {
    expect(suggestVarName(["token"], ["token"])).toBe("token_2");
    expect(suggestVarName(["token"], ["token", "token_2"])).toBe("token_3");
    expect(suggestVarName(["token"], ["other"])).toBe("token");
  });
});
