export interface SkillSearchItem {
  name: string;
  description?: string | null;
  source?: string | null;
  source_url?: string | null;
}

export function filterSkillItems<T extends SkillSearchItem>(items: T[], query: string): T[] {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return items;
  return items.filter((item) =>
    [item.name, item.description, item.source, item.source_url]
      .some((value) => value?.toLocaleLowerCase().includes(needle))
  );
}

export function toggleSkillName(selected: string[], name: string, max = Infinity): string[] {
  if (selected.includes(name)) return selected.filter((item) => item !== name);
  return selected.length >= max ? selected : [...selected, name];
}

export function toggleAllSkillNames(selected: string[], names: string[], max = Infinity): string[] {
  const selectedSet = new Set(selected);
  const allSelected = names.length > 0 && names.every((name) => selectedSet.has(name));
  if (allSelected) {
    const visibleNames = new Set(names);
    return selected.filter((name) => !visibleNames.has(name));
  }
  for (const name of names) {
    if (selectedSet.has(name) || selectedSet.size < max) selectedSet.add(name);
  }
  return [...selectedSet];
}
