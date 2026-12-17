"use client";
import { useEffect, useState } from "react";
import { Button, Input } from "@/components/ui";
import { deleteAiCaseCredential, getAiCaseCredentials, saveAiCaseCredential, type AiCaseCredential } from "@/lib/hooks/aiCaseGeneration";

export function CredentialRoleManager({ projectId, onChange }: { projectId:number; onChange:(rows:AiCaseCredential[])=>void }) {
  const [rows,setRows]=useState<AiCaseCredential[]>([]); const [editing,setEditing]=useState<number|null>(null);
  const [label,setLabel]=useState(""); const [username,setUsername]=useState(""); const [password,setPassword]=useState("");
  const [busy,setBusy]=useState(false); const [error,setError]=useState("");
  async function reload(){const data=await getAiCaseCredentials(projectId);setRows(data);onChange(data);}
  useEffect(()=>{let live=true;getAiCaseCredentials(projectId).then(data=>{if(live){setRows(data);onChange(data);}}).catch(e=>{if(live)setError(e instanceof Error?e.message:"读取角色失败");});return()=>{live=false;};},[projectId,onChange]);
  function edit(row:AiCaseCredential){setEditing(row.id);setLabel(row.role);setUsername("");setPassword("");setError("");}
  async function save(){if(!label.trim()||!username.trim()||(!password&&editing===null)){setError("请填写角色、账号和密码；修改角色时可留空密码保持不变");return;}setBusy(true);setError("");try{await saveAiCaseCredential({project_id:projectId,label:label.trim(),...(username?{username}:{}),...(password?{password}:{})},editing??undefined);setEditing(null);setLabel("");setUsername("");setPassword("");await reload();}catch(e){setError(e instanceof Error?e.message:"保存角色失败");}finally{setBusy(false);}}
  async function remove(id:number){if(!window.confirm("删除此角色凭据？已发布用例的绑定也会解除。"))return;setBusy(true);try{await deleteAiCaseCredential(projectId,id);await reload();}catch(e){setError(e instanceof Error?e.message:"删除失败");}finally{setBusy(false);}}
  return <section className="space-y-3 rounded-xl border border-border bg-card p-4" aria-label="项目登录角色管理"><div><h2 className="text-h3">项目登录角色</h2><p className="text-small text-muted-foreground">账号凭据加密保存，不会发送给 AI；可将角色绑定到发布的用例，执行器再注入环境变量。</p></div>
    {rows.length>0?<ul className="space-y-2">{rows.map(row=><li key={row.id} className="flex items-center justify-between gap-3 rounded-lg bg-muted/40 px-3 py-2"><span className="font-medium">{row.role}</span><span className="flex gap-2"><Button type="button" variant="ghost" onClick={()=>edit(row)}>编辑</Button><Button type="button" variant="ghost" onClick={()=>remove(row.id)} disabled={busy}>删除</Button></span></li>)}</ul>:<p className="text-caption text-muted-foreground">尚未配置登录角色；不需要登录的用例无需配置。</p>}
    <div className="grid gap-2 md:grid-cols-4"><Input aria-label="角色名称" placeholder="角色，如：管理员" value={label} onChange={e=>setLabel(e.target.value)}/><Input aria-label="登录账号" autoComplete="off" placeholder="登录账号" value={username} onChange={e=>setUsername(e.target.value)}/><Input aria-label="登录密码" type="password" autoComplete="new-password" placeholder={editing===null?"登录密码":"新密码（可留空）"} value={password} onChange={e=>setPassword(e.target.value)}/><div className="flex gap-2"><Button type="button" onClick={save} disabled={busy}>{editing===null?"添加角色":"保存修改"}</Button>{editing!==null&&<Button type="button" variant="ghost" onClick={()=>{setEditing(null);setLabel("");setUsername("");setPassword("");}}>取消</Button>}</div></div>
    {error&&<p role="alert" className="text-small text-destructive">{error}</p>}
  </section>;
}
