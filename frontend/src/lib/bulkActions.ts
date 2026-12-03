export type BulkId = number | string;
export function toggleSelection<I extends BulkId>(selected: ReadonlySet<I>, id: I): Set<I> {
 const next = new Set(selected); if (next.has(id)) next.delete(id); else next.add(id); return next;
}
export function visibleSelection<I extends BulkId>(selected: ReadonlySet<I>, ids: readonly I[]): Set<I> {
 return new Set(ids.filter(id => selected.has(id)));
}
export function selectionState<I extends BulkId>(selected: ReadonlySet<I>, ids: readonly I[]) {
 const count = ids.filter(id => selected.has(id)).length;
 return {all: ids.length > 0 && count === ids.length, partial: count > 0 && count < ids.length};
}
export async function executeBulk<T extends {id: BulkId}>(rows: readonly T[], run: (row:T)=>Promise<unknown>) {
 const succeeded:T[]=[]; const failed:{row:T;error:unknown}[]=[];
 const snapshot = [...new Map(rows.map(row => [row.id,row])).values()];
 for (const row of snapshot) {try {await run(row);succeeded.push(row);} catch(error) {failed.push({row,error});}}
 return {succeeded,failed};
}
