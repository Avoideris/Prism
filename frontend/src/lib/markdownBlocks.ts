/** markdown 块解析：与后端 app/services/skill_export.py 的 parse_blocks 同口径。
 * 同一段回复走「对话渲染」与「导出」两条路，判定分歧会让屏上表格导出后变成竖线文本；
 * 五条正则与 _clean 是从 skill_export.py 逐字符移植的。
 *
 * 本模块只解析、不产出 HTML/JSX（便于 node 环境单测）。与后端两处有意差异（不改判定口径）：
 * 表格块用独立 rows 字段；每个块带 start/end 源行号，供渲染器按原始行还原非表格部分。
 */

// —— 以下五条正则与 skill_export.py:21-27 逐字符一致，改动必须两边同步 ——
/** markdown 表格行的最简单形态：| a | b |。分隔行 |---|---| 单独识别。 */
const TABLE_ROW = /^\s*\|(.+)\|\s*$/;
const TABLE_SEP = /^\s*\|?\s*:?-{3,}/;
const HEADING = /^(#{1,6})\s+(.+)$/;
const BULLET = /^\s*[-*+]\s+(.+)$/;
const ORDERED = /^\s*\d+[.、)]\s+(.+)$/;
/** 表内与正文共用的清理：去行内代码/加粗/斜体。 */
const INLINE = /`([^`]*)`|\*\*([^*]+)\*\*|\*([^*]+)\*/g;

/** <br> 的各种写法变体（</br>、带属性、转义形 &lt;br&gt;）。与后端 skill_export._BR_ALL 同口径。 */
const BR_VARIANTS = /<\s*(?:br|\/br)\b[^<>]*\/?\s*>?|<\/\s*br\s*>/gi;
/** 常见 HTML 实体（模型偶尔输出转义后的文本）。 */
const ENTITY = /&(lt|gt|amp|quot|#39|#x27);/gi;
const ENTITY_MAP: Record<string, string> = {
  lt: "<", gt: ">", amp: "&", quot: '"', "#39": "'", "#x27": "'",
};

export type BlockKind =
  | "h1"
  | "h2"
  | "h3"
  | "h4"
  | "h5"
  | "h6"
  | "table"
  | "bullet"
  | "oli"
  | "para";

interface Span {
  /** 起始源行号，含。 */
  start: number;
  /** 结束源行号，不含。 */
  end: number;
}

export interface TextBlock extends Span {
  kind: Exclude<BlockKind, "table">;
  text: string;
}

export interface TableBlock extends Span {
  kind: "table";
  rows: string[][];
}

export type Block = TextBlock | TableBlock;

/** 去行内标记（`code`、**粗**、*斜*），并把 <br> 还原成真实换行。
 * <br> 先于行内标记替换（它承载换行结构）；三个捕获组用 || 依次兜底，与后端等价。
 */
export function cleanInline(text: string): string {
  return text
    .replace(ENTITY, (_m, name: string) => ENTITY_MAP[name.toLowerCase()] ?? _m)
    .replace(BR_VARIANTS, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .replace(INLINE, (_m, code, bold, italic) => code || bold || italic || "")
    .trim();
}

export interface InlineSeg {
  text: string;
  /** 无 kind = 纯文本；code/bold/italic 对应 `code`、**bold**、*italic* */
  kind?: "code" | "bold" | "italic";
}

/** 把一行拆成带样式的行内片段（富渲染用）。
 * 顺序与后端 _clean 同口径：实体还原 → <br> 变体 → \n → 行内标记；\n 原样留在 text 里。
 */
export function parseInline(text: string): InlineSeg[] {
  const restored = text
    .replace(ENTITY, (_m, name: string) => ENTITY_MAP[name.toLowerCase()] ?? _m)
    .replace(BR_VARIANTS, "\n");
  const out: InlineSeg[] = [];
  const re = /`([^`]*)`|\*\*([^*]+)\*\*|\*([^*]+)\*/g;
  let last = 0;
  let m: RegExpExecArray | null;
  const push = (t: string, kind?: InlineSeg["kind"]) => {
    if (t) out.push({ text: t, kind });
  };
  while ((m = re.exec(restored)) !== null) {
    push(restored.slice(last, m.index));
    push(m[1] || m[2] || m[3] || "", m[1] !== undefined ? "code" : m[2] !== undefined ? "bold" : "italic");
    last = re.lastIndex;
  }
  push(restored.slice(last));
  return out;
}

/** 按 Python `str.splitlines()` 的口径切行（\r\n / \r / \n 都算）。 */
export function splitLines(md: string): string[] {
  return md.split(/\r\n|\r|\n/);
}

/** 把 markdown 切成标题/表格/列表/段落的扁平块序列。
 * 只切模型高频产出的四种结构，其余整块按段落兜底。para 已过 cleanInline，想要原文用 start/end 回取。
 */
export function parseBlocks(md: string): Block[] {
  const blocks: Block[] = [];
  const lines = splitLines(md);
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    const hm = HEADING.exec(line);
    if (hm) {
      blocks.push({
        kind: `h${hm[1].length}` as Exclude<BlockKind, "table">,
        text: cleanInline(hm[2]),
        start: i,
        end: i + 1,
      });
      i += 1;
      continue;
    }

    if (TABLE_ROW.test(line)) {
      const start = i;
      const rows: string[][] = [];
      let m: RegExpExecArray | null;
      while (i < lines.length && (m = TABLE_ROW.exec(lines[i])) !== null) {
        if (!TABLE_SEP.test(lines[i])) {
          // 单元格按 | 切。行内转义的 \| 先换成占位再切回来。
          const raw = m[1].split("\\|").join("\u0000");
          rows.push(raw.split("|").map((c) => cleanInline(c.split("\u0000").join("|"))));
        }
        i += 1;
      }
      if (rows.length > 0) {
        // 补齐各行列数：渲染成 <table> 时行宽不一致会错位。
        const width = Math.max(...rows.map((r) => r.length));
        blocks.push({
          kind: "table",
          rows: rows.map((r) => [...r, ...Array(width - r.length).fill("")]),
          start,
          end: i,
        });
      }
      continue;
    }

    const bm = BULLET.exec(line);
    if (bm) {
      blocks.push({ kind: "bullet", text: cleanInline(bm[1]), start: i, end: i + 1 });
      i += 1;
      continue;
    }

    const om = ORDERED.exec(line);
    if (om) {
      blocks.push({ kind: "oli", text: cleanInline(om[1]), start: i, end: i + 1 });
      i += 1;
      continue;
    }

    if (line.trim()) {
      blocks.push({ kind: "para", text: cleanInline(line), start: i, end: i + 1 });
    }
    i += 1;
  }

  return blocks;
}

export type Segment =
  | { table: false; text: string }
  | { table: true; rows: string[][] };

/** 把正文切成「原样文本」与「表格」交替的片段。
 * 渲染器只把表格换成 <table>，其余按原始行拼回、一字不动（纯文本回退逐像素不变）。
 */
export function splitByTable(md: string): Segment[] {
  const lines = splitLines(md);
  const tables = parseBlocks(md).filter((b): b is TableBlock => b.kind === "table");
  if (tables.length === 0) return [{ table: false, text: md }];

  const out: Segment[] = [];
  let cursor = 0;
  const pushText = (from: number, to: number) => {
    if (to <= from) return;
    const text = lines.slice(from, to).join("\n");
    // 表格前后往往只剩一个空行，单独渲染成一段空文本没有意义。
    if (text.trim()) out.push({ table: false, text });
  };

  for (const t of tables) {
    pushText(cursor, t.start);
    out.push({ table: true, rows: t.rows });
    cursor = t.end;
  }
  pushText(cursor, lines.length);
  return out;
}
