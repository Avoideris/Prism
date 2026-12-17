"use client";

import { useEffect, useRef, useState } from "react";
import { Plug } from "lucide-react";
import type { McpAvailableItem } from "@/lib/hooks";

export function McpPicker({
  servers,
  selected,
  onChange,
}: {
  servers: McpAvailableItem[] | undefined;
  selected: number[];
  onChange: (ids: number[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function close(event: PointerEvent) {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className={
          "flex h-7 items-center gap-1 rounded-md border px-2 text-caption transition-colors " +
          (selected.length
            ? "border-primary/30 bg-primary/10 text-primary hover:bg-primary/15"
            : "border-border bg-muted/40 text-muted-foreground hover:bg-muted hover:text-foreground")
        }
        title="选择本轮可使用的 MCP 服务"
      >
        <Plug className="h-3.5 w-3.5" /> MCP{selected.length ? ` · ${selected.length}` : ""}
      </button>
      {open ? (
        <div data-surface="overlay" className="absolute bottom-full z-30 mb-1 max-h-64 w-64 overflow-y-auto rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-lg">
          {(servers ?? []).length === 0 ? (
            <div className="px-2 py-2 text-caption text-faint-foreground">暂无已启用的 MCP 服务</div>
          ) : (
            (servers ?? []).map((server) => {
              const checked = selected.includes(server.id);
              return (
                <label key={server.id} className="flex cursor-pointer items-start gap-2 rounded px-2 py-1.5 hover:bg-muted/60">
                  <input
                    type="checkbox"
                    className="mt-0.5 accent-foreground"
                    checked={checked}
                    onChange={() =>
                      onChange(
                        checked
                          ? selected.filter((id) => id !== server.id)
                          : [...selected, server.id],
                      )
                    }
                  />
                  <span className="min-w-0">
                    <span className="block truncate text-small text-foreground">{server.name}</span>
                    <span className="block text-caption text-faint-foreground">
                      {server.tool_count ? `${server.tool_count} 个工具` : "尚未测试工具"}
                    </span>
                  </span>
                </label>
              );
            })
          )}
        </div>
      ) : null}
    </div>
  );
}
