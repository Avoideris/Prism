"use client";

import { useId, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Search, Sparkles } from "lucide-react";
import { Button, Input, Modal } from "@/components/ui";
import type { SkillInputParameter, SkillItem } from "@/lib/hooks";
import { filterSkillItems, toggleAllSkillNames, toggleSkillName } from "@/lib/skillPicker";
import { skillSourceKey, skillSourceName } from "@/lib/utils";

export function SkillPickerDialog({ open, onClose, skills, selected, onChange, skillInputs = {}, setSkillInputs = () => undefined, max = Infinity }: {
  open: boolean;
  onClose: () => void;
  skills: SkillItem[] | undefined;
  selected: string[];
  onChange: (names: string[]) => void;
  skillInputs?: Record<number, Record<string, string>>;
  setSkillInputs?: React.Dispatch<React.SetStateAction<Record<number, Record<string, string>>>>;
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

  return <Modal open={open} onClose={() => { setQuery(""); setSearchCollapsed(new Set()); onClose(); }} title="引用技能" width="max-w-2xl" footer={<div className="flex w-full items-center justify-between gap-3">
    <span className="text-caption text-muted-foreground">已选 {selected.length}{Number.isFinite(max) ? ` / ${max}` : ""}</span>
    <Button onClick={() => { setQuery(""); setSearchCollapsed(new Set()); onClose(); }}>完成</Button>
  </div>}>
    <div className="space-y-4">
      <div className="rounded-lg border border-primary/20 bg-primary/5 px-3 py-2 text-caption text-muted-foreground">
        引用技能会把技能说明提供给 AI 作为本轮参考；只有支持导出的技能，才会在回复后生成文件。
      </div>
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <Input autoFocus aria-label="搜索技能" value={query} onChange={(e) => { setQuery(e.target.value); setSearchCollapsed(new Set()); }} placeholder="搜索名称、描述或来源" className="w-full pl-9" />
      </div>
      <div className="flex items-center justify-between gap-3 border-b border-border pb-3 text-caption text-muted-foreground">
        <span>已选 {selected.length}{Number.isFinite(max) ? ` / ${max}` : ""} 项</span>
        <div className="flex items-center gap-3">
          <button data-ui-control="button" type="button" disabled={selectableNames.length === 0} onClick={() => onChange(toggleAllSkillNames(selected, visibleNames, max))} className="text-foreground hover:text-primary disabled:cursor-not-allowed disabled:opacity-50">
            {allVisibleSelected ? "取消全选" : "全选当前" + (selectableNames.length < visibleNames.length ? "（可选 " + selectableNames.length + " 项）" : "")}
          </button>
          {selected.length > 0 && <button data-ui-control="button" type="button" onClick={() => onChange([])} className="text-foreground hover:text-destructive">清空选择</button>}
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
            <button data-ui-control="button" type="button" className="flex w-full items-center gap-2 border-b border-border px-1 py-2 text-left text-caption font-medium text-muted-foreground hover:bg-muted/40"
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
                const parameters = skill.input_parameters ?? [];
                const updateValue = (parameter: SkillInputParameter, value: string) => setSkillInputs((previous) => ({
                  ...previous,
                  [skill.id]: { ...(previous[skill.id] ?? {}), [parameter.name]: value },
                }));
                return <div key={skill.id} className="rounded-md px-2 py-2 hover:bg-muted/40">
                  <label className="flex cursor-pointer items-start gap-3">
                    <input data-ui-control="checkbox" type="checkbox" className="mt-1 accent-foreground" checked={checked} disabled={!checked && selected.length >= max} onChange={() => onChange(toggleSkillName(selected, skill.name, max))} />
                    <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
                    <span className="min-w-0 flex-1"><span className="block truncate text-small font-medium text-foreground">{skill.name}</span>{skill.description && <span className="mt-0.5 block line-clamp-2 text-caption text-muted-foreground">{skill.description}</span>}</span>
                  </label>
                  {checked && parameters.length > 0 && <div className="ml-9 mt-3 grid gap-3 sm:grid-cols-2">
                    {parameters.map((parameter) => {
                      const value = skillInputs[skill.id]?.[parameter.name] ?? "";
                      const label = `${skill.name}：${parameter.label}${parameter.required ? "（必填）" : ""}`;
                      return <label key={parameter.name} className="grid gap-1 text-caption text-muted-foreground">
                        <span>{parameter.label}{parameter.required ? " *" : ""}</span>
                        {parameter.type === "select" ? <select aria-label={label} required={parameter.required} value={value} onChange={(e) => updateValue(parameter, e.target.value)} className="h-9 rounded-md border border-input bg-background px-2 text-small text-foreground">
                          <option value="">请选择</option>{(parameter.options ?? []).map((option) => <option key={option} value={option}>{option}</option>)}
                        </select> : parameter.type === "boolean" ? <select aria-label={label} required={parameter.required} value={value} onChange={(e) => updateValue(parameter, e.target.value)} className="h-9 rounded-md border border-input bg-background px-2 text-small text-foreground">
                          <option value="">请选择</option><option value="true">是</option><option value="false">否</option>
                        </select> : <input aria-label={label} required={parameter.required} type={parameter.sensitive ? "password" : parameter.type === "integer" || parameter.type === "number" ? "number" : "text"} step={parameter.type === "integer" ? "1" : parameter.type === "number" ? "any" : undefined} pattern={parameter.pattern} value={value} onChange={(e) => updateValue(parameter, e.target.value)} className="h-9 rounded-md border border-input bg-background px-2 text-small text-foreground" />}
                        {parameter.hint && <span className="text-faint-foreground">{parameter.hint}</span>}
                      </label>;
                    })}
                  </div>}
                </div>;
              })}
            </div>
          </section>;
        })}
      </div>
    </div>
  </Modal>;
}
