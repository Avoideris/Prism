/** Markdown ⇄ ProseMirror JSON 转换（阶段2）。
 *
 * 真相源是 ProseMirror JSON（content_json），`.md` 只是导入/导出格式：
 *   - 导入 .md / 旧纯文本文档 → `mdToPm()` → 喂给 TipTap。
 *   - 导出 / 让后端切片 → `pmToMd()` → 与 `markdownBlocks.parseBlocks` 同口径的 markdown。
 *
 * 块级口径对齐 `markdownBlocks.ts`（标题/表格/列表/段落五种正则）并补齐编辑器需要的
 * 代码块(```)、引用(>)、任务列表(- [ ])、水平线(---)、图片(![]())。
 * 行内保留 **粗** / *斜* / `码` / ~~删~~ / [文](链) / ![alt](src) 标记——
 * 编辑器要往返不丢，不能像 cleanInline 那样把标记抹掉。
 */
import type { JSONContent } from "@tiptap/react";

const HEADING = /^(#{1,6})\s+(.+)$/;
const TABLE_ROW = /^\s*\|(.+)\|\s*$/;
const TABLE_SEP = /^\s*\|?\s*:?-{3,}/;
const TASK = /^\s*[-*+]\s+\[([ xX])\]\s+(.*)$/;
const BULLET = /^\s*[-*+]\s+(.+)$/;
const ORDERED = /^\s*\d+[.、)]\s+(.+)$/;
const FENCE = /^\s*```(.*)$/;
const BLOCKQUOTE = /^\s*>\s?(.*)$/;
const HR = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
const IMAGE_ONLY = /^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)\s*$/;

function splitLines(md: string): string[] {
  return md.split(/\r\n|\r|\n/);
}

// ==================== 行内解析 → PM inline nodes ====================
const INLINE = /(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)|(\*\*|__)(.+?)\5|(~~)(.+?)\7|(\*|_)(.+?)\9|`([^`]+)`/;

interface Mark {
  type: string;
  attrs?: Record<string, unknown>;
}

function textNode(text: string, marks: Mark[]): JSONContent {
  const node: JSONContent = { type: "text", text };
  if (marks.length) node.marks = marks.map((m) => ({ type: m.type, ...(m.attrs ? { attrs: m.attrs } : {}) }));
  return node;
}

/** 一行行内 markdown → PM inline 节点数组（text + 可选 image）。 */
export function parseInlineToPm(text: string, baseMarks: Mark[] = []): JSONContent[] {
  const out: JSONContent[] = [];
  let rest = text;
  while (rest.length > 0) {
    const m = INLINE.exec(rest);
    if (!m) {
      if (rest) out.push(textNode(rest, baseMarks));
      break;
    }
    if (m.index > 0) out.push(textNode(rest.slice(0, m.index), baseMarks));

    if (m[1] === "!" && m[2] !== undefined) {
      // 行内图片
      out.push({ type: "image", attrs: { src: m[3], alt: m[2] || null, title: m[4] || null } });
    } else if (m[2] !== undefined && m[1] === "") {
      // 链接
      out.push(...parseInlineToPm(m[2], [...baseMarks, { type: "link", attrs: { href: m[3], title: m[4] || null } }]));
    } else if (m[5]) {
      out.push(...parseInlineToPm(m[6], [...baseMarks, { type: "bold" }]));
    } else if (m[7]) {
      out.push(...parseInlineToPm(m[8], [...baseMarks, { type: "strike" }]));
    } else if (m[9]) {
      out.push(...parseInlineToPm(m[10], [...baseMarks, { type: "italic" }]));
    } else if (m[11] !== undefined) {
      out.push(textNode(m[11], [...baseMarks, { type: "code" }]));
    }
    rest = rest.slice(m.index + m[0].length);
  }
  return out;
}

function paragraph(text: string): JSONContent {
  const content = parseInlineToPm(text);
  return content.length ? { type: "paragraph", content } : { type: "paragraph" };
}

function listItemFrom(text: string): JSONContent {
  return { type: "listItem", content: [paragraph(text)] };
}

// ==================== markdown → ProseMirror doc ====================
export function mdToPm(md: string): JSONContent {
  const lines = splitLines(md ?? "");
  const content: JSONContent[] = [];
  let i = 0;

  const flushList = (
    kind: "bulletList" | "orderedList" | "taskList",
    items: JSONContent[]
  ) => {
    if (items.length) content.push({ type: kind, content: items });
  };

  while (i < lines.length) {
    const line = lines[i];

    // 代码围栏
    const fm = FENCE.exec(line);
    if (fm) {
      const lang = fm[1].trim();
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !FENCE.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1; // 跳过收尾 ```
      content.push({
        type: "codeBlock",
        attrs: lang ? { language: lang } : {},
        content: body.length ? [{ type: "text", text: body.join("\n") }] : undefined,
      });
      continue;
    }

    const hm = HEADING.exec(line);
    if (hm) {
      content.push({
        type: "heading",
        attrs: { level: hm[1].length },
        content: parseInlineToPm(hm[2]),
      });
      i += 1;
      continue;
    }

    // 水平线（在表格/列表前判定；注意 --- 分隔行只在表格上下文里才是分隔）
    if (HR.test(line)) {
      content.push({ type: "horizontalRule" });
      i += 1;
      continue;
    }

    // 表格
    if (TABLE_ROW.test(line)) {
      const rows: string[][] = [];
      let hasSep = false;
      let j = i;
      while (j < lines.length) {
        const rm = TABLE_ROW.exec(lines[j]);
        if (!rm) break;
        if (TABLE_SEP.test(lines[j])) {
          hasSep = true;
        } else {
          const raw = rm[1].split("\\|").join("\u0000");
          rows.push(raw.split("|").map((c) => c.split("\u0000").join("|").trim()));
        }
        j += 1;
      }
      if (rows.length > 0) {
        const width = Math.max(...rows.map((r) => r.length));
        const padded = rows.map((r) => [...r, ...Array(width - r.length).fill("")]);
        const tableRows: JSONContent[] = padded.map((r, ri) => ({
          type: "tableRow",
          content: r.map((cell) => ({
            // 有分隔行时首行当表头
            type: hasSep && ri === 0 ? "tableHeader" : "tableCell",
            content: [paragraph(cell)],
          })),
        }));
        content.push({ type: "table", content: tableRows });
        i = j;
        continue;
      }
    }

    // 引用（连续 > 行合并成一个 blockquote）
    const qm = BLOCKQUOTE.exec(line);
    if (qm) {
      const inner: string[] = [];
      while (i < lines.length) {
        const q = BLOCKQUOTE.exec(lines[i]);
        if (!q) break;
        inner.push(q[1]);
        i += 1;
      }
      content.push({ type: "blockquote", content: [paragraph(inner.join("\n"))] });
      continue;
    }

    // 任务列表
    if (TASK.test(line)) {
      const items: JSONContent[] = [];
      while (i < lines.length) {
        const t = TASK.exec(lines[i]);
        if (!t) break;
        items.push({
          type: "taskItem",
          attrs: { checked: t[1].toLowerCase() === "x" },
          content: [paragraph(t[2])],
        });
        i += 1;
      }
      flushList("taskList", items);
      continue;
    }

    // 无序列表
    if (BULLET.test(line) && !TASK.test(line)) {
      const items: JSONContent[] = [];
      while (i < lines.length) {
        if (TASK.test(lines[i])) break;
        const b = BULLET.exec(lines[i]);
        if (!b) break;
        items.push(listItemFrom(b[1]));
        i += 1;
      }
      flushList("bulletList", items);
      continue;
    }

    // 有序列表
    if (ORDERED.test(line)) {
      const items: JSONContent[] = [];
      while (i < lines.length) {
        const o = ORDERED.exec(lines[i]);
        if (!o) break;
        items.push(listItemFrom(o[1]));
        i += 1;
      }
      flushList("orderedList", items);
      continue;
    }

    // 独占一行的图片
    const im = IMAGE_ONLY.exec(line);
    if (im) {
      content.push({
        type: "paragraph",
        content: [{ type: "image", attrs: { src: im[2], alt: im[1] || null, title: im[3] || null } }],
      });
      i += 1;
      continue;
    }

    if (line.trim()) {
      content.push(paragraph(line));
    }
    i += 1;
  }

  return { type: "doc", content: content.length ? content : [{ type: "paragraph" }] };
}

// ==================== ProseMirror doc → markdown ====================
function markWrap(text: string, marks: { type: string; attrs?: Record<string, unknown> }[]): string {
  let out = text;
  // 由内向外包裹，顺序：code → link → strike → italic → bold（link 放外层保证可读）
  const has = (t: string) => marks.find((m) => m.type === t);
  if (has("code")) out = "`" + out + "`";
  if (has("strike")) out = "~~" + out + "~~";
  if (has("italic")) out = "*" + out + "*";
  if (has("bold")) out = "**" + out + "**";
  const link = has("link");
  if (link) {
    const href = (link.attrs?.href as string) || "";
    const title = link.attrs?.title ? ` "${link.attrs.title}"` : "";
    out = `[${out}](${href}${title})`;
  }
  return out;
}

function inlineToMd(nodes: JSONContent[] | undefined): string {
  if (!nodes) return "";
  let out = "";
  for (const n of nodes) {
    if (n.type === "text") {
      out += markWrap(n.text ?? "", (n.marks as { type: string; attrs?: Record<string, unknown> }[]) ?? []);
    } else if (n.type === "image") {
      const a = n.attrs ?? {};
      const title = a.title ? ` "${a.title}"` : "";
      out += `![${a.alt ?? ""}](${a.src ?? ""}${title})`;
    } else if (n.type === "hardBreak") {
      out += "\n";
    } else {
      out += inlineToMd(n.content);
    }
  }
  return out;
}

function cellToMd(cell: JSONContent): string {
  // 单元格里一般是单段落；多段用空格拼，并转义竖线
  const text = (cell.content ?? []).map((p) => inlineToMd(p.content)).join(" ");
  return text.replace(/\|/g, "\\|").trim();
}

function blockToMd(node: JSONContent): string[] {
  const kind = node.type;
  if (kind === "heading") {
    const level = (node.attrs?.level as number) || 1;
    return [`${"#".repeat(level)} ${inlineToMd(node.content)}`.trimEnd()];
  }
  if (kind === "paragraph") {
    return [inlineToMd(node.content)];
  }
  if (kind === "codeBlock") {
    const lang = (node.attrs?.language as string) || "";
    const body = (node.content ?? []).map((t) => t.text ?? "").join("");
    return ["```" + lang, ...body.split("\n"), "```"];
  }
  if (kind === "blockquote") {
    // 段落里的硬换行会以 \n 留在单个字符串里；引用需按真实行逐行加 > 前缀。
    const inner = (node.content ?? []).flatMap(blockToMd).flatMap((l) => l.split("\n"));
    return inner.map((l) => (l ? `> ${l}` : ">"));
  }
  if (kind === "bulletList") {
    return (node.content ?? []).flatMap((item) => {
      const lines = (item.content ?? []).flatMap(blockToMd);
      return lines.map((l, idx) => (idx === 0 ? `- ${l}` : `  ${l}`));
    });
  }
  if (kind === "orderedList") {
    const out: string[] = [];
    (node.content ?? []).forEach((item, i) => {
      const lines = (item.content ?? []).flatMap(blockToMd);
      lines.forEach((l, idx) => out.push(idx === 0 ? `${i + 1}. ${l}` : `   ${l}`));
    });
    return out;
  }
  if (kind === "taskList") {
    return (node.content ?? []).map((item) => {
      const checked = item.attrs?.checked ? "x" : " ";
      const text = (item.content ?? []).map((p) => inlineToMd(p.content)).join(" ");
      return `- [${checked}] ${text}`;
    });
  }
  if (kind === "table") {
    const rows = (node.content ?? []).map((row) => (row.content ?? []).map(cellToMd));
    if (!rows.length) return [];
    const width = Math.max(...rows.map((r) => r.length));
    const pad = (r: string[]) => [...r, ...Array(width - r.length).fill("")];
    const out = [`| ${pad(rows[0]).join(" | ")} |`, `| ${Array(width).fill("---").join(" | ")} |`];
    for (const r of rows.slice(1)) out.push(`| ${pad(r).join(" | ")} |`);
    return out;
  }
  if (kind === "horizontalRule") {
    return ["---"];
  }
  if (kind === "image") {
    const a = node.attrs ?? {};
    return [`![${a.alt ?? ""}](${a.src ?? ""})`];
  }
  // 兜底：取行内文本
  return [inlineToMd(node.content)];
}

export function pmToMd(doc: JSONContent | null | undefined): string {
  if (!doc || !doc.content) return "";
  const parts: string[] = [];
  for (const node of doc.content) {
    const block = blockToMd(node).join("\n");
    parts.push(block);
  }
  // 块之间空一行；代码块/列表内部换行已在块内处理
  return parts.join("\n\n").replace(/\n{3,}/g, "\n\n").trim();
}
