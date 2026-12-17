"use client";

import { useEffect, useRef, useState } from "react";
import { executeBulk, selectionState, toggleSelection, visibleSelection, type BulkId } from "@/lib/bulkActions";
import { apiErrorMessage } from "@/lib/api";

export type BulkAction<T> = {
 label:string;
 run:(row:T)=>Promise<unknown>;
 confirm?:string | ((rows:T[])=>string|Promise<string>);
 danger?:boolean;
 eligible?:(row:T)=>boolean;
};
export function useBulkSelection<T extends {id:BulkId}>(items:readonly T[], scope:string) {
 const [state,setState]=useState<{scope:string;ids:Set<BulkId>}>({scope,ids:new Set()});
 const [busy,setBusy]=useState(false);
 const lock=useRef(false);
 const current=useRef({items,scope});current.current={items,scope};
 const [receipt,setReceipt]=useState<{scope:string;text:string;failures:string[]}|null>(null);
 const ids=items.map(row=>row.id);
 const selected=visibleSelection(state.scope===scope?state.ids:new Set<BulkId>(),ids);
 const rows=items.filter(row=>selected.has(row.id));
 const fingerprint=JSON.stringify(ids);
 useEffect(()=>{setState(previous=>({scope,ids:visibleSelection(previous.scope===scope?previous.ids:new Set<BulkId>(),ids)}));},[scope,fingerprint]);
 const clear=()=>{if(!lock.current)setState({scope,ids:new Set()});};
 const canSelect=(id:BulkId)=>ids.includes(id);
 const toggle=(id:BulkId)=>{if(!lock.current && canSelect(id))setState({scope,ids:toggleSelection(selected,id)});};
 const status=selectionState(selected,ids);
 const toggleAll=()=>{if(!lock.current)setState({scope,ids:status.all?new Set():new Set(ids)});};
 async function run(action:BulkAction<T>, resolveCurrentAction?:()=>BulkAction<T>|undefined) {
  if(lock.current || !rows.length)return;
  lock.current=true;setBusy(true);setReceipt(null);
  const startedScope=scope;
  try {
   // Eligibility may refer to selected ancestors: freeze it before confirmation and SWR updates.
   const eligibility=rows.map(row=>!action.eligible || action.eligible(row));
   const snapshot=JSON.stringify(rows.map((row,index)=>[row,eligibility[index]]));
   const targets=rows.filter((_row,index)=>eligibility[index]);
   const stillCurrent=()=>{
    const latest=current.current;
    const liveAction=resolveCurrentAction?resolveCurrentAction():action;
    const visible=latest.items.filter(row=>selected.has(row.id));
    if(latest.scope===startedScope && liveAction && liveAction.label===action.label && JSON.stringify(visible.map(row=>[row,!liveAction.eligible || liveAction.eligible(row)]))===snapshot)return true;
    setReceipt({scope:latest.scope,text:`${action.label}未执行：列表或可执行状态已变化，请重新选择并确认`,failures:[]});
    return false;
   };
   const skipped=rows.length-targets.length;
   if(!targets.length){setReceipt({scope,text:"没有可执行的选中项（正在运行或受保护）",failures:[]});return;}
   const message=typeof action.confirm==="function"?await action.confirm(targets):action.confirm;
   if(!stillCurrent())return;
   if(!window.confirm(message || `确认${action.label}选中的 ${targets.length} 项？`))return;
   if(!stillCurrent())return;
   const result=await executeBulk(targets,action.run);
   setState(previous=>previous.scope===startedScope?{scope:startedScope,ids:new Set(result.failed.map(item=>item.row.id))}:previous);
   setReceipt({scope:startedScope,text:`${action.label}：成功 ${result.succeeded.length} 项，失败 ${result.failed.length} 项${skipped?`，跳过 ${skipped} 项`:""}`,failures:result.failed.map(item=>`#${item.row.id}：${apiErrorMessage(item.error,"操作失败")}`)});
  } catch(error) {setReceipt({scope:startedScope,text:`${action.label}未执行`,failures:[apiErrorMessage(error,"确认或预检查失败")]});}
  finally {lock.current=false;setBusy(false);}
 }
 return {selected,rows,busy,canSelect,toggle,toggleAll,clear,...status,run,receipt:receipt?.scope===scope?receipt:null};
}
export function BulkCheckbox({checked,partial=false,onChange,label,disabled=false}:{checked:boolean;partial?:boolean;onChange:()=>void;label:string;disabled?:boolean}) {
 const ref=useRef<HTMLInputElement>(null);
 useEffect(()=>{if(ref.current)ref.current.indeterminate=partial;},[partial]);
 return <input data-ui-control="checkbox" ref={ref} type="checkbox" checked={checked} aria-checked={partial?"mixed":checked} aria-label={label} disabled={disabled} onClick={event=>event.stopPropagation()} onChange={onChange} className="h-4 w-4 shrink-0 cursor-pointer accent-current disabled:cursor-not-allowed disabled:opacity-40" />;
}
export function BulkToolbar<T extends {id:BulkId}>({selection,actions}:{selection:ReturnType<typeof useBulkSelection<T>>;actions:BulkAction<T>[]}) {
 const latestActions=useRef(actions);latestActions.current=actions;
 return <div className="space-y-2" data-bulk-toolbar>
 <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/30 px-3 py-2 text-small">
 <label className="inline-flex items-center gap-2"><BulkCheckbox checked={selection.all} partial={selection.partial} onChange={selection.toggleAll} label="选择当前列表全部" disabled={selection.busy}/>全选当前列表</label>
 <span aria-live="polite">已选 {selection.rows.length} 项</span>
 {actions.map((action,index)=><button key={`${action.label}-${index}`} type="button" data-ui-control="button" disabled={selection.busy || !selection.rows.some(row=>!action.eligible || action.eligible(row))} onClick={()=>void selection.run(action,()=>latestActions.current[index])} className={`rounded border border-border px-2 py-1 transition-colors hover:bg-muted disabled:opacity-40 ${action.danger?"text-destructive":"text-foreground"}`}>{action.label}</button>)}
 <button data-ui-control="button" type="button" disabled={selection.busy || !selection.rows.length} onClick={selection.clear} className="text-muted-foreground disabled:opacity-40">取消选择</button>
 {selection.busy && <span role="status">正在执行，请勿重复操作…</span>}
 </div>
 {selection.receipt && <div role="status" className="rounded border border-border px-3 py-2 text-small"><p>{selection.receipt.text}</p>{selection.receipt.failures.length>0 && <ul className="max-h-48 overflow-auto text-destructive">{selection.receipt.failures.map((failure,index)=><li key={index}>{failure}</li>)}</ul>}</div>}
 </div>;
}
