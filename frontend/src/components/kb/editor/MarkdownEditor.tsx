"use client";

/** Markdown / Notion 式块编辑器（阶段2）。
 *
 * 真相源是 ProseMirror JSON。本组件：
 *   - 用 TipTap 渲染块编辑（标题/列表/表格/代码块/引用/任务列表/图片）。
 *   - 悬浮工具条：常用行内与块级格式一键切换。
 *   - 斜杠命令：行首输入「/」弹出块插入菜单（标题/列表/表格/代码/引用/分割线）。
 *   - 源码视图切换：直接看/编原始 markdown（经 mdPm 与 PM JSON 互转，往返不丢）。
 *
 * 保存由父组件驱动：editor 变更 → onChange 把最新 PM JSON 透出；父组件带 base_version
 * 走乐观锁保存 + 触发 reindex。SSR 关闭（dynamic ssr:false），避免 ProseMirror 命中 window。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { EditorContent, useEditor, type JSONContent } from "@tiptap/react";
import {
  Bold,
  Italic,
  Strikethrough,
  Code,
  List,
  ListOrdered,
  ListChecks,
  Quote,
  Table as TableIcon,
  Heading1,
  Heading2,
  Heading3,
  Minus,
  Image as ImageIcon,
  Code2,
  Eye,
  Pencil,
} from "lucide-react";

import { buildKBEditorExtensions } from "./extensions";
import { mdToPm, pmToMd } from "@/lib/kb/mdPm";

export interface MarkdownEditorProps {
  /** 初始 PM JSON（content_json 真相源）；老文档可能为 null。 */
  value: JSONContent | null;
  /** 变更回调：透出最新 PM JSON，供父组件保存。 */
  onChange: (doc: JSONContent) => void;
  editable?: boolean;
  /** Word 模式：套 A4 纸张视图（居中、投影、白底），对标腾讯文档的"页"观感。 */
  paper?: boolean;
}

interface SlashItem {
  label: string;
  icon: React.ReactNode;
  run: (editor: NonNullable<ReturnType<typeof useEditor>>) => void;
}

/** 顶部工具条按钮。 */
function TBtn({
  active,
  onClick,
  title,
  children,
  disabled,
}: {
  active?: boolean;
  onClick: () => void;
  title: string;
  children: React.ReactNode;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={onClick}
      disabled={disabled}
      className={
        "flex h-7 w-7 items-center justify-center rounded-sm transition-colors disabled:opacity-40 " +
        (active ? "bg-primary/12 text-primary" : "text-faint-foreground hover:bg-muted hover:text-foreground")
      }
    >
      {children}
    </button>
  );
}

export default function MarkdownEditor({ value, onChange, editable = true, paper = false }: MarkdownEditorProps) {
  const [sourceMode, setSourceMode] = useState(false);
  const [sourceText, setSourceText] = useState("");
  const extensions = useMemo(() => buildKBEditorExtensions(), []);

  const editor = useEditor({
    extensions,
    content: value ?? { type: "doc", content: [{ type: "paragraph" }] },
    editable,
    editorProps: {
      attributes: {
        class: paper
          ? "kb-prose focus:outline-none min-h-[500px] bg-white text-neutral-900 shadow-sm mx-auto my-6 px-[76px] py-[60px] w-[794px] max-w-full"
          : "kb-prose focus:outline-none min-h-[360px] px-4 py-3",
      },
    },
    onUpdate: ({ editor: e }) => {
      onChange(e.getJSON());
    },
  });

  // 外部 value 变化（切换文档）时重置内容——避免把上一篇残留在编辑器里。
  const lastDocId = useRef<JSONContent | null>(value);
  useEffect(() => {
    if (editor && value !== lastDocId.current) {
      lastDocId.current = value;
      editor.commands.setContent(value ?? { type: "doc", content: [{ type: "paragraph" }] }, { emitUpdate: false });
    }
  }, [editor, value]);

  // —— 斜杠命令：行首「/」触发的块插入菜单 ——
  const [slashOpen, setSlashOpen] = useState(false);
  const [slashPos, setSlashPos] = useState<{ top: number; left: number } | null>(null);

  const slashItems: SlashItem[] = useMemo(
    () => [
      { label: "一级标题", icon: <Heading1 className="h-4 w-4" />, run: (e) => e.chain().focus().toggleHeading({ level: 1 }).run() },
      { label: "二级标题", icon: <Heading2 className="h-4 w-4" />, run: (e) => e.chain().focus().toggleHeading({ level: 2 }).run() },
      { label: "三级标题", icon: <Heading3 className="h-4 w-4" />, run: (e) => e.chain().focus().toggleHeading({ level: 3 }).run() },
      { label: "无序列表", icon: <List className="h-4 w-4" />, run: (e) => e.chain().focus().toggleBulletList().run() },
      { label: "有序列表", icon: <ListOrdered className="h-4 w-4" />, run: (e) => e.chain().focus().toggleOrderedList().run() },
      { label: "任务列表", icon: <ListChecks className="h-4 w-4" />, run: (e) => e.chain().focus().toggleTaskList().run() },
      { label: "引用", icon: <Quote className="h-4 w-4" />, run: (e) => e.chain().focus().toggleBlockquote().run() },
      { label: "代码块", icon: <Code2 className="h-4 w-4" />, run: (e) => e.chain().focus().toggleCodeBlock().run() },
      { label: "表格", icon: <TableIcon className="h-4 w-4" />, run: (e) => e.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run() },
      { label: "分割线", icon: <Minus className="h-4 w-4" />, run: (e) => e.chain().focus().setHorizontalRule().run() },
      {
        label: "图片",
        icon: <ImageIcon className="h-4 w-4" />,
        run: (e) => {
          const url = window.prompt("图片地址（URL）");
          if (url) e.chain().focus().setImage({ src: url }).run();
        },
      },
    ],
    []
  );

  // 监听「/」：在空块行首输入时弹菜单。
  const onKeyDown = useCallback(
    (ev: React.KeyboardEvent) => {
      if (!editor || !editable) return;
      if (ev.key === "/" ) {
        const { $from, empty } = editor.state.selection;
        const atLineStart = $from.parentOffset === 0;
        if (empty && atLineStart) {
          const coords = editor.view.coordsAtPos($from.pos);
          const rect = editor.view.dom.getBoundingClientRect();
          setSlashPos({ top: coords.bottom - rect.top + 4, left: coords.left - rect.left });
          setSlashOpen(true);
        }
      } else if (ev.key === "Escape") {
        setSlashOpen(false);
      }
    },
    [editor, editable]
  );

  function runSlash(item: SlashItem) {
    if (!editor) return;
    // 删掉刚输入的「/」再执行块命令。
    const { $from } = editor.state.selection;
    const from = $from.pos - 1;
    editor.chain().focus().deleteRange({ from, to: $from.pos }).run();
    item.run(editor);
    setSlashOpen(false);
  }

  function toggleSource() {
    if (!editor) return;
    if (!sourceMode) {
      setSourceText(pmToMd(editor.getJSON()));
      setSourceMode(true);
    } else {
      const doc = mdToPm(sourceText);
      editor.commands.setContent(doc, { emitUpdate: true }); // emitUpdate → onChange 透出
      setSourceMode(false);
    }
  }

  if (!editor) {
    return <div className="min-h-[360px] rounded-md border border-border p-4 text-small text-muted-foreground">编辑器加载中…</div>;
  }

  return (
    <div className="rounded-md border border-border">
      {/* 工具条 */}
      <div className="flex flex-wrap items-center gap-0.5 border-b border-border px-2 py-1.5">
        <TBtn title="加粗" active={editor.isActive("bold")} onClick={() => editor.chain().focus().toggleBold().run()} disabled={sourceMode}>
          <Bold className="h-4 w-4" />
        </TBtn>
        <TBtn title="斜体" active={editor.isActive("italic")} onClick={() => editor.chain().focus().toggleItalic().run()} disabled={sourceMode}>
          <Italic className="h-4 w-4" />
        </TBtn>
        <TBtn title="删除线" active={editor.isActive("strike")} onClick={() => editor.chain().focus().toggleStrike().run()} disabled={sourceMode}>
          <Strikethrough className="h-4 w-4" />
        </TBtn>
        <TBtn title="行内代码" active={editor.isActive("code")} onClick={() => editor.chain().focus().toggleCode().run()} disabled={sourceMode}>
          <Code className="h-4 w-4" />
        </TBtn>
        <span className="mx-1 h-5 w-px bg-border" />
        <TBtn title="一级标题" active={editor.isActive("heading", { level: 1 })} onClick={() => editor.chain().focus().toggleHeading({ level: 1 }).run()} disabled={sourceMode}>
          <Heading1 className="h-4 w-4" />
        </TBtn>
        <TBtn title="二级标题" active={editor.isActive("heading", { level: 2 })} onClick={() => editor.chain().focus().toggleHeading({ level: 2 }).run()} disabled={sourceMode}>
          <Heading2 className="h-4 w-4" />
        </TBtn>
        <TBtn title="三级标题" active={editor.isActive("heading", { level: 3 })} onClick={() => editor.chain().focus().toggleHeading({ level: 3 }).run()} disabled={sourceMode}>
          <Heading3 className="h-4 w-4" />
        </TBtn>
        <span className="mx-1 h-5 w-px bg-border" />
        <TBtn title="无序列表" active={editor.isActive("bulletList")} onClick={() => editor.chain().focus().toggleBulletList().run()} disabled={sourceMode}>
          <List className="h-4 w-4" />
        </TBtn>
        <TBtn title="有序列表" active={editor.isActive("orderedList")} onClick={() => editor.chain().focus().toggleOrderedList().run()} disabled={sourceMode}>
          <ListOrdered className="h-4 w-4" />
        </TBtn>
        <TBtn title="任务列表" active={editor.isActive("taskList")} onClick={() => editor.chain().focus().toggleTaskList().run()} disabled={sourceMode}>
          <ListChecks className="h-4 w-4" />
        </TBtn>
        <TBtn title="引用" active={editor.isActive("blockquote")} onClick={() => editor.chain().focus().toggleBlockquote().run()} disabled={sourceMode}>
          <Quote className="h-4 w-4" />
        </TBtn>
        <TBtn title="代码块" active={editor.isActive("codeBlock")} onClick={() => editor.chain().focus().toggleCodeBlock().run()} disabled={sourceMode}>
          <Code2 className="h-4 w-4" />
        </TBtn>
        <TBtn title="插入表格" onClick={() => editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()} disabled={sourceMode}>
          <TableIcon className="h-4 w-4" />
        </TBtn>
        <TBtn title="分割线" onClick={() => editor.chain().focus().setHorizontalRule().run()} disabled={sourceMode}>
          <Minus className="h-4 w-4" />
        </TBtn>
        <TBtn
          title="插入图片"
          onClick={() => {
            const url = window.prompt("图片地址（URL）");
            if (url) editor.chain().focus().setImage({ src: url }).run();
          }}
          disabled={sourceMode}
        >
          <ImageIcon className="h-4 w-4" />
        </TBtn>
        <span className="ml-auto" />
        <TBtn title={sourceMode ? "回到可视编辑" : "查看/编辑 Markdown 源码"} active={sourceMode} onClick={toggleSource}>
          {sourceMode ? <Eye className="h-4 w-4" /> : <Pencil className="h-4 w-4" />}
        </TBtn>
      </div>

      {/* 正文：可视编辑 or 源码 */}
      {sourceMode ? (
        <textarea
          className="min-h-[360px] w-full resize-y border-0 bg-transparent px-4 py-3 font-mono text-small text-foreground focus:outline-none"
          value={sourceText}
          onChange={(e) => setSourceText(e.target.value)}
          placeholder="Markdown 源码"
        />
      ) : (
        <div className={"relative" + (paper ? " bg-muted/40 overflow-auto max-h-[70vh]" : "")} onKeyDown={onKeyDown}>
          <EditorContent editor={editor} />
          {slashOpen && slashPos ? (
            <>
              <div className="fixed inset-0 z-10" onClick={() => setSlashOpen(false)} aria-hidden />
              <div
                data-surface="overlay"
                className="absolute z-20 max-h-72 w-44 overflow-auto rounded-md border border-border bg-background py-1 shadow-lg"
                style={{ top: slashPos.top, left: slashPos.left }}
              >
                {slashItems.map((it) => (
                  <button
                    key={it.label}
                    type="button"
                    onClick={() => runSlash(it)}
                    className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-small text-foreground transition-colors hover:bg-muted"
                  >
                    <span className="text-faint-foreground">{it.icon}</span>
                    {it.label}
                  </button>
                ))}
              </div>
            </>
          ) : null}
        </div>
      )}
    </div>
  );
}
