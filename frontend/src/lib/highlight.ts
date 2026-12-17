"use client";

import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import cpp from "highlight.js/lib/languages/cpp";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import dos from "highlight.js/lib/languages/dos";
import go from "highlight.js/lib/languages/go";
import ini from "highlight.js/lib/languages/ini";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";

hljs.registerLanguage("bash", bash);
hljs.registerLanguage("cpp", cpp);
hljs.registerLanguage("css", css);
hljs.registerLanguage("diff", diff);
hljs.registerLanguage("dos", dos);
hljs.registerLanguage("go", go);
hljs.registerLanguage("ini", ini);
hljs.registerLanguage("java", java);
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("json", json);
hljs.registerLanguage("markdown", markdown);
hljs.registerLanguage("python", python);
hljs.registerLanguage("rust", rust);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("xml", xml);
hljs.registerLanguage("yaml", yaml);

const ALIAS: Record<string, string> = {
  bat: "dos",
  batch: "dos",
  c: "cpp",
  cc: "cpp",
  "c++": "cpp",
  h: "cpp",
  golang: "go",
  htm: "xml",
  html: "xml",
  js: "javascript",
  jsx: "javascript",
  md: "markdown",
  py: "python",
  sh: "bash",
  shell: "bash",
  svg: "xml",
  ts: "typescript",
  tsx: "typescript",
  yml: "yaml",
  zsh: "bash",
};

function normalizeLang(lang?: string): string | null {
  if (!lang) return null;
  const key = lang.trim().toLowerCase();
  return ALIAS[key] ?? key;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** 高亮一段代码，返回已转义、可交给 dangerouslySetInnerHTML 的安全 HTML。未注册语言原样转义。 */
export function highlightCode(code: string, lang?: string): string {
  const language = normalizeLang(lang);
  if (language && hljs.getLanguage(language)) {
    try {
      return hljs.highlight(code, { language, ignoreIllegals: true }).value;
    } catch {
      // fall through to escaped plain text
    }
  }
  return escapeHtml(code);
}

/** token 配色：走 Prism 语义 token，主题切换自动适配（不引 highlight.js 整包 CSS）。 */
export const tokenStyles = `
.hljs-comment,.hljs-quote{color:hsl(var(--muted-foreground));font-style:italic}
.hljs-keyword,.hljs-literal,.hljs-doctag,.hljs-meta,.hljs-selector-tag{color:hsl(var(--primary))}
.hljs-string,.hljs-regexp,.hljs-addition{color:hsl(var(--success))}
.hljs-number,.hljs-symbol,.hljs-bullet{color:hsl(var(--warning))}
.hljs-title,.hljs-section,.hljs-name,.hljs-built_in,.hljs-type,.hljs-class .hljs-title{color:hsl(var(--foreground));font-weight:600}
.hljs-attr,.hljs-attribute,.hljs-variable,.hljs-template-variable,.hljs-params{color:hsl(var(--foreground))}
.hljs-deletion{color:hsl(var(--vermilion))}
.hljs-emphasis{font-style:italic}
.hljs-strong{font-weight:600}
`;
