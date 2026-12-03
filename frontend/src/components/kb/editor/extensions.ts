/** TipTap 扩展集合（Notion 式 Markdown 编辑器内核）。
 *
 * 与后端切片口径（docarchive / markdownBlocks）对齐的块：
 *   标题 h1-h6、无序/有序列表、表格（带表头）、代码块、引用、任务列表、图片、水平线。
 * CodeBlockLowlight 走 lowlight common 语言集（37 种），覆盖高频语言的语法高亮。
 *
 * 真相源是 PM JSON：这里只负责「编辑体验」，与 `.md` 的互转在 mdPm.ts。
 */
import StarterKit from "@tiptap/starter-kit";
import { Table } from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableHeader from "@tiptap/extension-table-header";
import TableCell from "@tiptap/extension-table-cell";
import Image from "@tiptap/extension-image";
import TaskList from "@tiptap/extension-task-list";
import TaskItem from "@tiptap/extension-task-item";
import Placeholder from "@tiptap/extension-placeholder";
import Link from "@tiptap/extension-link";
import CodeBlockLowlight from "@tiptap/extension-code-block-lowlight";
import { common, createLowlight } from "lowlight";
import type { Extensions } from "@tiptap/react";

const lowlight = createLowlight(common);

export function buildKBEditorExtensions(): Extensions {
  return [
    StarterKit.configure({
      // 用带高亮的代码块替掉 StarterKit 自带的朴素版
      codeBlock: false,
      link: false,
    }),
    CodeBlockLowlight.configure({ lowlight }),
    Table.configure({ resizable: true }),
    TableRow,
    TableHeader,
    TableCell,
    Image.configure({ inline: false, allowBase64: true }),
    TaskList,
    TaskItem.configure({ nested: true }),
    Link.configure({ openOnClick: false, autolink: true }),
    Placeholder.configure({
      placeholder: "输入正文，或按「/」插入标题、列表、表格、代码块…",
    }),
  ];
}
