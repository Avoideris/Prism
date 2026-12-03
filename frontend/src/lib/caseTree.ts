export interface CaseFolderItem {
  id: number;
  project_id: number;
  parent_id: number | null;
  name: string;
  keywords: string[];
}

export function folderCounts(
  folders: CaseFolderItem[],
  cases: Array<{ folder_id: number | null }>
): Map<number, number> {
  const counts = new Map<number, number>([[0, 0]]);
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  for (const folder of folders) counts.set(folder.id, 0);
  for (const item of cases) {
    if (item.folder_id === null || !byId.has(item.folder_id)) {
      counts.set(0, (counts.get(0) ?? 0) + 1);
      continue;
    }
    let current: number | null = item.folder_id;
    const seen = new Set<number>();
    while (current !== null && byId.has(current) && !seen.has(current)) {
      seen.add(current);
      counts.set(current, (counts.get(current) ?? 0) + 1);
      current = byId.get(current)?.parent_id ?? null;
    }
  }
  return counts;
}

export function folderPath(folderId: number | null, folders: CaseFolderItem[]): string {
  if (folderId === null) return "未分类";
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  const parts: string[] = [];
  const seen = new Set<number>();
  let current: number | null = folderId;
  while (current !== null && byId.has(current) && !seen.has(current)) {
    seen.add(current);
    const folder: CaseFolderItem = byId.get(current)!;
    parts.unshift(folder.name);
    current = folder.parent_id;
  }
  return parts.length ? parts.join(" / ") : "未分类";
}

export function isDescendant(candidate: number, ancestor: number, folders: CaseFolderItem[]): boolean {
  const byId = new Map(folders.map((folder) => [folder.id, folder]));
  const seen = new Set<number>();
  let current: number | null = candidate;
  while (current !== null && byId.has(current) && !seen.has(current)) {
    if (current === ancestor) return true;
    seen.add(current);
    current = byId.get(current)?.parent_id ?? null;
  }
  return false;
}
