"use client";

/**
 * AI 对话的消息正文渲染：代码围栏 / HTML 围栏（点击渲染）/ markdown 表格 /
 * 标题与列表按块富格式化。从 chat 页面抽离——渲染与页面状态无关，只吃 content。
 */
import { memo, useState } from "react";
import { FileArchive, FileText } from "lucide-react";
import { cn } from "@/lib/utils";
import { parseBlocks, parseInline } from "@/lib/markdownBlocks";
import { highlightCode, tokenStyles } from "@/lib/highlight";


/** 把消息正文按 ``` 围栏代码块拆成段（text/code），就地轻量格式化查看。 */
function renderContent(content: string) {
  const parts: { code: boolean; text: string; lang?: string }[] = [];
  const re = /```(\w+)?\n([\s\S]*?)```/g;
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(content)) !== null) {
    if (m.index > last) parts.push({ code: false, text: content.slice(last, m.index) });
    parts.push({ code: true, text: m[2], lang: m[1] });
    last = re.lastIndex;
  }
  if (last < content.length) parts.push({ code: false, text: content.slice(last) });
  if (parts.length === 0) parts.push({ code: false, text: content });
  return parts;
}


export function artifactIcon(filename: string) {
  return /\.(md|txt|csv|json|ya?ml|html?)$/i.test(filename) ? (
    <FileText className="h-4 w-4 text-warning" />
  ) : (
    <FileArchive className="h-4 w-4 text-muted-foreground" />
  );
}
function CodeBlock({ code, lang }: { code: string; lang?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="my-1.5 overflow-hidden rounded-md border border-border bg-background/60">
      <style>{tokenStyles}</style>
      <div className="flex items-center justify-between border-b border-border px-2.5 py-1">
        <span className="font-mono text-caption text-muted-foreground">{lang || "code"}</span>
        <button
          onClick={() => {
            void navigator.clipboard?.writeText(code);
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
          className="text-caption text-muted-foreground transition-colors hover:text-foreground"
        >
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre className="overflow-x-auto px-3 py-2 text-small leading-relaxed">
        <code className="font-mono" dangerouslySetInnerHTML={{ __html: highlightCode(code.replace(/\n$/, ""), lang) }} />
      </pre>
    </div>
  );
}

/** HTML 围栏默认仍按代码显示；用户显式开启后才在无权限 iframe 中渲染。 */
function HtmlCodeBlock({ code }: { code: string }) {
  const [rendered, setRendered] = useState(false);
  return (
    <div className="my-1.5">
      <button
        type="button"
        onClick={() => setRendered((value) => !value)}
        className="mb-1 text-caption text-muted-foreground transition-colors hover:text-foreground"
      >
        {rendered ? "显示代码" : "渲染"}
      </button>
      {rendered ? (
        <iframe
          title="HTML 代码渲染预览"
          sandbox=""
          srcDoc={code}
          className="h-72 w-full rounded-md border border-border bg-white"
        />
      ) : (
        <CodeBlock code={code} lang="html" />
      )}
    </div>
  );
}

function MarkdownTable({ rows }: { rows: string[][] }) {
  const [head, ...body] = rows;
  return (
    <div className="my-2 overflow-x-auto rounded-md border border-border">
      <table className="min-w-full border-collapse text-left text-small">
        <thead className="bg-background/60">
          <tr>
            {head.map((cell, index) => (
              <th key={index} className="whitespace-pre-wrap border-b border-border px-3 py-2 font-semibold">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        {body.length > 0 ? (
          <tbody>
            {body.map((row, rowIndex) => (
              <tr key={rowIndex} className="border-b border-border last:border-b-0">
                {row.map((cell, cellIndex) => (
                  <td key={cellIndex} className="whitespace-pre-wrap px-3 py-2 align-top">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        ) : null}
      </table>
    </div>
  );
}

/**
 * 行内富渲染：**粗**、*斜*、`码`、<br> 变体 → 换行。纯文本段 React 自动转义，无 XSS 面。
 */
function InlineText({ text }: { text: string }) {
  const segs = parseInline(text);
  return (
    <span className="whitespace-pre-wrap">
      {segs.map((seg, i) => {
        if (seg.kind === "code") return <code key={i} className="rounded bg-background/70 px-1 font-mono text-caption">{seg.text}</code>;
        if (seg.kind === "bold") return <strong key={i} className="font-semibold">{seg.text}</strong>;
        if (seg.kind === "italic") return <em key={i}>{seg.text}</em>;
        return <span key={i}>{seg.text}</span>;
      })}
    </span>
  );
}

/** 标题级别 → 字号（气泡内的标题要比正文大一点但不能喧宾夺主）。 */
const HEADING_CLASS: Record<string, string> = {
  h1: "text-lg font-bold",
  h2: "text-base font-bold",
  h3: "text-small font-semibold",
  h4: "text-small font-semibold",
  h5: "text-small font-semibold",
  h6: "text-small font-semibold",
};

/**
 * 按块富渲染一段 markdown（标题/列表/表格/段落），替代旧的"表格之外原样文本"。
 * 连续的 bullet/oli 归并成 ul/ol；表格复用 MarkdownTable；段落过 InlineText。
 * memo 的比较键只有 content：流式逐 token 更新时，每个 content 版本只解析一次。
 */
const RichBlocks = memo(function RichBlocks({ md }: { md: string }) {
  const blocks = parseBlocks(md);
  const out: React.ReactNode[] = [];
  let listBuffer: { kind: "bullet" | "oli"; text: string }[] = [];
  const flushList = (key: string) => {
    if (listBuffer.length === 0) return;
    const kind = listBuffer[0].kind;
    const items = listBuffer.map((b, i) => (
      <li key={i} className="leading-relaxed">
        <InlineText text={b.text} />
      </li>
    ));
    out.push(
      kind === "bullet" ? (
        <ul key={key} className="my-1 list-disc space-y-0.5 pl-5">{items}</ul>
      ) : (
        <ol key={key} className="my-1 list-decimal space-y-0.5 pl-5">{items}</ol>
      )
    );
    listBuffer = [];
  };
  blocks.forEach((block, index) => {
    if (block.kind === "bullet" || block.kind === "oli") {
      listBuffer.push({ kind: block.kind, text: block.text });
      return;
    }
    flushList(`list-${index}`);
    if (block.kind === "table") {
      out.push(<MarkdownTable key={`t-${index}`} rows={block.rows} />);
    } else if (block.kind.startsWith("h")) {
      out.push(
        <div key={`h-${index}`} className={cn("mt-2 mb-0.5 first:mt-0", HEADING_CLASS[block.kind])}>
          <InlineText text={block.text} />
        </div>
      );
    } else {
      out.push(
        <p key={`p-${index}`} className="leading-relaxed">
          <InlineText text={block.text} />
        </p>
      );
    }
  });
  flushList("list-tail");
  return <>{out}</>;
}, (previous, next) => previous.md === next.md);

/**
 * assistant 正文渲染：代码围栏保持原样（html 围栏点击渲染），非代码部分按块富格式化。
 */
export const AssistantContent = memo(function AssistantContent({ content }: { content: string }) {
  return (
    <>
      {renderContent(content).map((part, partIndex) => {
        if (part.code) {
          return part.lang?.toLowerCase() === "html" ? (
            <HtmlCodeBlock key={partIndex} code={part.text} />
          ) : (
            <CodeBlock key={partIndex} code={part.text} lang={part.lang} />
          );
        }
        return <RichBlocks key={partIndex} md={part.text} />;
      })}
    </>
  );
}, (previous, next) => previous.content === next.content);

