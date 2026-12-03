"use client";

import { useId, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search, Sparkles } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import type { SkillItem } from "@/lib/hooks";
import { filterSkillItems, toggleAllSkillNames, toggleSkillName } from "@/lib/skillPicker";
import { skillSourceKey, skillSourceName } from "@/lib/utils";

export function SkillPickerDialog({ open, onClose, skills, selected, onChange, max = Infinity }: {
  open: boolean;
  onClose: () => void;
  skills: SkillItem[] | undefined;
  selected: string[];
  onChange: (names: string[]) => void;
  max?: number;
}) {
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [searchCollapsed, setSearchCollapsed] = useState<Set<string>>(new Set());
  const treeId = useId();
  const searching = query.trim().length > 0;
  const groups = useMemo(() => {
    const map = new Map<string, SkillItem[]>();
    for (const skill of filterSkillItems((skills ?? []).filter((item) => item.status === "installed"), query)) {
      const source = skillSourceKey(skill.source_url, skill.source);
      map.set(source, [...(map.get(source) ?? []), skill]);
    }
    return [...map.entries()]
      .map(([source, items]) => ({ source, name: skillSourceName(source), items: items.sort((a, b) => a.name.localeCompare(b.name)) }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [skills, query]);
  const installed = (skills ?? []).filter((item) => item.status === "installed").length;
  const visibleNames = groups.flatMap((group) => group.items.map((skill) => skill.name));
  const selectableNames = visibleNames.filter((name) => selected.includes(name) || selected.length < max);
  const allVisibleSelected = visibleNames.length > 0 && visibleNames.every((name) => selected.includes(name));

  return <Modal open={open} onClose={() => { setQuery(""); setSearchCollapsed(new Set()); onClose(); }} title="选择 Skills" width="max-w-2xl" footer={<div className="flex w-full items-center justify-between gap-3">
    <span className="text-caption text-muted-foreground">已选 {selected.length}{Number.isFinite(max) ? ` / ${max}` : ""}</span>
    <Button onClick={() => { setQuery(""); setSearchCollapsed(new Set()); onClose(); }}>完成</Button>
  </div>}>
    <div className="space-y-4">
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <Input autoFocus aria-label="搜索 Skills" value={query} onChange={(e) => { setQuery(e.target.value); setSearchCollapsed(new Set()); }} placeholder="搜索名称、描述或来源" className="w-full pl-9" />
      </div>
      <div className="flex items-center justify-between gap-3 border-b border-border pb-3 text-caption text-muted-foreground">
        <span>已选 {selected.length}{Number.isFinite(max) ? ` / ${max}` : ""} 项</span>
        <div className="flex items-center gap-3">
          <button type="button" disabled={selectableNames.length === 0} onClick={() => onChange(toggleAllSkillNames(selected, visibleNames, max))} className="text-foreground hover:text-primary disabled:cursor-not-allowed disabled:opacity-50">
            {allVisibleSelected ? "取消全选" : "全选当前" + (selectableNames.length < visibleNames.length ? "（可选 " + selectableNames.length + " 项）" : "")}
          </button>
          {selected.length > 0 && <button type="button" onClick={() => onChange([])} className="text-foreground hover:text-destructive">清空选择</button>}
        </div>
      </div>
      <div className="max-h-[min(52vh,440px)] space-y-5 overflow-y-auto pr-1">
        {groups.length === 0 && <p className="py-8 text-center text-small text-muted-foreground">{installed ? "没有匹配的 Skills" : "暂无已安装 Skills"}</p>}
        {groups.map((group, index) => {
          const isExpanded = searching
            ? !searchCollapsed.has(group.source)
            : (expanded[group.source] ?? group.items.length === 1);
          const childrenId = `${treeId}-skills-${index}`;
          return <section key={group.source}>
            <button type="button" className="flex w-full items-center gap-2 border-b border-border px-1 py-2 text-left text-caption font-medium text-muted-foreground hover:bg-muted/40"
              aria-expanded={isExpanded} aria-controls={childrenId}
              onClick={() => {
                if (searching) {
                  setSearchCollapsed((previous) => {
                    const next = new Set(previous);
                    if (next.has(group.source)) next.delete(group.source);
                    else next.add(group.source);
                    return next;
                  });
                } else {
                  setExpanded((previous) => ({ ...previous, [group.source]: !isExpanded }));
                }
              }}>
              {isExpanded ? <ChevronDown className="h-4 w-4 shrink-0" /> : <ChevronRight className="h-4 w-4 shrink-0" />}
              <span className="min-w-0 flex-1 truncate" title={group.name}>{group.name}</span>
              <span className="shrink-0 text-faint-foreground">{group.items.length}</span>
            </button>
            <div id={childrenId} hidden={!isExpanded} className="ml-2 space-y-1 border-l border-border pl-3">
              {group.items.map((skill) => {
                const checked = selected.includes(skill.name);
                return <label key={skill.id} className="flex cursor-pointer items-start gap-3 rounded-md px-2 py-2 hover:bg-muted/60">
                  <input type="checkbox" className="mt-1 accent-foreground" checked={checked} disabled={!checked && selected.length >= max} onChange={() => onChange(toggleSkillName(selected, skill.name, max))} />
                  <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
                  <span className="min-w-0 flex-1"><span className="block truncate text-small font-medium text-foreground">{skill.name}</span>{skill.description && <span className="mt-0.5 block line-clamp-2 text-caption text-muted-foreground">{skill.description}</span>}</span>
                </label>;
              })}
            </div>
          </section>;
        })}
      </div>
    </div>
  </Modal>;
}
