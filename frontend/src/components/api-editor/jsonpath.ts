/**
 * 「响应体里点中的那个字段」→ JSONPath 表达式（§5.37 右键提取变量的生成器）。
 *
 * 方言由**后端唯一定义**（`backend/app/runner/api_runner.py` 的 `_PATH_TOKEN` /
 * `_parse_path`）：只认 `$`、`.key`、`['key']`、`["key"]`、`[0]`、`[-1]` 六种记号，
 * 没有通配、过滤、递归下降。这里生成的每一条都必须落在那个集合里——生成一条后端认不出的
 * 表达式，症状是发送后「JSONPath 格式不对」或「响应体里取不到」，而人明明是从真实响应上
 * 点出来的，第一反应必然是怀疑后端取值坏了。
 *
 * 所以规则逐条对着后端那份正则写，几个反直觉的点记在下面的注释里。跨语言一致性靠
 * `jsonpath.cases.json` 钉住：前端单测断"生成的字符串等于用例"，后端
 * `tests/test_extractors.py` 读**同一份文件**断"这条表达式解析得出、且从同一份 doc 上
 * 取到同一个值"。少了后半截，前端就只是在跟自己的实现对答案。
 */

/** 一段路径：对象键（字符串）或数组下标（整数，可负）。 */
export type PathSegment = string | number;

/**
 * 一段路径的记号。返回 `null` = 后端方言表达不了这一段（调用方应把菜单项置灰并说明）。
 */
export function segmentToken(seg: PathSegment): string | null {
  if (typeof seg === "number") {
    // 数组下标。非整数不可能来自 JSON 结构，这里只是防调用方乱传
    return Number.isSafeInteger(seg) ? `[${seg}]` : null;
  }
  // 空键（`{"": 1}` 是合法 JSON）：后端 `if not key: return None` 判成格式错，
  // 引号形式也救不了（`['']` 同样解析成空键），所以没有写法能表达它
  if (seg === "") return null;
  // 裸键的正则是 `[^.\[\]]+`，而且取到之后**做了 strip()**：
  // 键里带 `.` `[` `]` 会被切成好几段，首尾带空白会被 strip 掉——这两类必须走引号形式，
  // 否则就是"生成得出、取不到"，而错误信息只会说「响应体里取不到」，人看不出是写法问题。
  // 引号本身不影响裸键（`[^.\[\]]+` 吃得下 `it's`），所以这一支优先判。
  if (!/[.[\]]/.test(seg) && seg.trim() === seg) return `.${seg}`;
  // 引号形式不 strip，键里有什么原样保留；只是同名引号不能出现在里面
  if (!seg.includes("'")) return `['${seg}']`;
  if (!seg.includes('"')) return `["${seg}"]`;
  // 单双引号都有：`[^']*` / `[^"]*` 两种都会被截断，方言里也没有转义写法。
  // 硬拼一条只能换回「格式不对」，不如让菜单说清"这个键名表达不了"。
  return null;
}

/**
 * 整条表达式。空数组 → `"$"`（整段响应体）。任一段表达不了则返回 `null`。
 */
export function jsonPathOf(segments: PathSegment[]): string | null {
  let out = "$";
  for (const seg of segments) {
    const token = segmentToken(seg);
    if (token === null) return null;
    out += token;
  }
  return out;
}

/**
 * 变量名建议：取末段的键名，尾随下标拼上去（`$.data.list[0]` → `list_0`）。
 *
 * 只把**不能进变量名**的字符换成下划线，中日韩字符原样留着：后端的替换是
 * `text.replace("${%s}" % key, ...)` 字面替换，`${姓名}` 是完全合法的变量名，
 * 按 ASCII 洗一遍会把中文键洗成一串下划线。
 *
 * `taken` 里已有同名时补 `_2` / `_3`：变量表是个 dict，同名的后一条会静默盖掉前一条，
 * 而界面上两行看起来都"配好了"。
 */
export function suggestVarName(
  segments: PathSegment[],
  taken: Iterable<string> = []
): string {
  const parts: string[] = [];
  for (let i = segments.length - 1; i >= 0; i -= 1) {
    const seg = segments[i];
    if (typeof seg === "number") {
      // 负下标写成 `_-1` 会被下面洗成 `_1`（看着像正数），直接叫 last 更不容易误读
      parts.unshift(seg < 0 ? "last" : String(seg));
      continue;
    }
    parts.unshift(seg);
    break; // 只取最近的一个键名：`$.a.b.c` 叫 c，不叫 a_b_c
  }
  let name = parts
    .join("_")
    .replace(/[^\p{L}\p{N}_]+/gu, "_")
    .replace(/^_+|_+$/g, "");
  if (/^\p{N}/u.test(name)) name = `v_${name}`; // `${0}` 这种名字读起来像下标
  if (!name) name = "body"; // 整段（`$` / 响应原文）
  const used = new Set(taken);
  if (!used.has(name)) return name;
  for (let i = 2; i < 1000; i += 1) {
    if (!used.has(`${name}_${i}`)) return `${name}_${i}`;
  }
  return name;
}
