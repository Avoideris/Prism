import { describe, it, expect } from "vitest";
import { toggleSelection, visibleSelection, selectionState, executeBulk } from "./bulkActions";
describe("bulk selection", () => {
 it("toggles without mutating original", () => {const s = new Set([1]); expect([...toggleSelection(s,2)]).toEqual([1,2]); expect([...s]).toEqual([1]); expect([...toggleSelection(s,1)]).toEqual([]);});
 it("prunes hidden ids", () => {expect([...visibleSelection(new Set([1,2,9]),[2,3])]).toEqual([2]);});
 it("computes empty all and partial states", () => {expect(selectionState(new Set<number>(),[])).toEqual({all:false,partial:false});expect(selectionState(new Set([1]),[1,2])).toEqual({all:false,partial:true});expect(selectionState(new Set([1,2]),[1,2])).toEqual({all:true,partial:false});});
 it("continues after failures with exact rows", async () => {const seen:number[]=[];const result=await executeBulk([{id:1},{id:2},{id:3}],async r=>{seen.push(r.id);if(r.id===2)throw Error("被引用");});expect(seen).toEqual([1,2,3]);expect(result.succeeded.map(r=>r.id)).toEqual([1,3]);expect(result.failed[0].row.id).toBe(2);expect(result.failed[0].error).toBeInstanceOf(Error);});
 it("snapshots and deduplicates ids before executing", async () => {const rows=[{id:1},{id:1},{id:2}];const seen:number[]=[];await executeBulk(rows,async r=>{seen.push(r.id); rows.pop();});expect(seen).toEqual([1,2]);});
});
