// XMind 产物预览：多画布页签 + 可折叠思维导图（中心主题居左，子层级向右展开）。
import { useMemo, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight } from "lucide-react";
import { parseXmind, type XmindNode } from "./xmindParse";

export function XmindPreview({ bytes, onDownload }: { bytes: Uint8Array; onDownload?: () => void }) {
  const parsed = useMemo(() => {
    try {
      return { data: parseXmind(bytes), error: null as string | null };
    } catch (e) {
      return {
        data: null,
        error: e instanceof Error ? e.message : "无法解析这个 XMind 文件，请下载查看。",
      };
    }
  }, [bytes]);

  const [sheetIdx, setSheetIdx] = useState(0);
  const sheet = parsed.data?.sheets[Math.min(sheetIdx, (parsed.data?.sheets.length ?? 1) - 1)];

  if (parsed.error) {
    return (
      <div className="flex h-full min-h-[16rem] flex-col items-center justify-center gap-3 p-8 text-center text-muted-foreground">
        <AlertTriangle className="h-8 w-8 text-amber-500" />
        <p>{parsed.error}</p>
        {onDownload && (
          <button
            type="button"
            onClick={onDownload}
            className="rounded-md border border-border px-4 py-1.5 text-small text-foreground transition-colors hover:bg-muted/60"
          >
            下载查看
          </button>
        )}
      </div>
    );
  }
  if (!sheet) return null;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {parsed.data!.sheets.length > 1 && (
        <div className="flex flex-wrap gap-1 border-b border-border px-4 py-2">
          {parsed.data!.sheets.map((s, i) => (
            <button
              key={i}
              type="button"
              onClick={() => setSheetIdx(i)}
              className={`rounded-md px-3 py-1 text-small transition-colors ${
                i === sheetIdx
                  ? "bg-primary/10 font-medium text-primary"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {s.title || `画布 ${i + 1}`}
            </button>
          ))}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-auto p-6">
        <div className="flex min-h-full items-center">
          <MindNode node={sheet.root} depth={0} isRoot />
        </div>
      </div>
    </div>
  );
}

const NODE_STYLES = [
  "bg-primary/10 border-primary/40 text-primary font-medium text-base",
  "bg-muted/70 border-border text-foreground",
  "bg-background border-border text-foreground",
];

function MindNode({ node, depth, isRoot }: { node: XmindNode; depth: number; isRoot?: boolean }) {
  const [open, setOpen] = useState(depth < 2);
  const hasChildren = node.children.length > 0;
  return (
    <div className="flex items-center gap-3">
      <div
        className={`flex items-center gap-1 rounded-lg border px-3 py-1.5 ${
          NODE_STYLES[Math.min(depth, NODE_STYLES.length - 1)]
        } ${isRoot ? "px-4 py-2 text-lg" : ""}`}
      >
        {hasChildren ? (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-label={open ? "折叠分支" : "展开分支"}
            className="rounded p-0.5 text-muted-foreground transition-colors hover:text-foreground"
          >
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          </button>
        ) : (
          <span className="w-[18px]" />
        )}
        <span className="whitespace-pre-wrap">{node.title || "（未命名）"}</span>
        {hasChildren && (
          <span className="text-caption text-muted-foreground">{node.children.length}</span>
        )}
      </div>
      {hasChildren && open && (
        <div className="flex flex-col gap-2 border-l-2 border-border/70 pl-3">
          {node.children.map((c, i) => (
            <MindNode key={i} node={c} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
}
