import React,{useState,useEffect,useRef} from 'react'

export function RaPool({api}){
 const [data,set]=useState<any>(),[saving,busy]=useState(false),[error,fail]=useState('')
 const seq=useRef(0),pending=useRef(false)
 async function load(body?){
  if(!body&&pending.current)return
  const n=++seq.current
  try{
   const result=await api('ra-pool',body)
   if(n===seq.current){set(result);fail('')}
  }catch(e){if(n===seq.current)fail(String(e))}
 }
 useEffect(()=>{
  if(saving)return
  load()
  const id=setInterval(()=>load(),5000)
  return ()=>{clearInterval(id);seq.current++}
 },[])
 async function change(t,floor){
  pending.current=true;busy(true)
  try{await load({id:t.id,owner:t.owner,floor})}finally{pending.current=false;busy(false)}
 }
 return <section>
  <div className="between"><h3>RA 并发调度</h3>{data&&<strong>保底 {data.total} / {data.cap} 批 · 共享 {Math.max(0,data.cap-data.total)} 批</strong>}</div>
  <p className="muted">选择档位即加入自动调度。先满足保底，闲置槽位可借用；调整后在途批次正常完成。仅借用表示保底为 0。</p>
  {error&&<p className="danger-text">{error}</p>}
  {data?.items.map(t=><div key={t.id} className="between task">
   <div><strong>{t.title}</strong><p>{t.owner} · {t.label} · 在途 {t.running} 批 · 排队 {t.queued} 批{t.enabled&&t.running>t.floor?' · 超出保底 '+(t.running-t.floor)+' 批':''}</p></div>
   <select aria-label={t.title+' 并发保底'} disabled={saving} value={t.enabled?t.floor:-1} onChange={e=>change(t,Number(e.target.value))}>
    <option value={-1}>退出调度</option><option value={0}>仅借用</option>
    {Array.from({length:data.cap},(_,i)=>i+1).map(n=><option key={n} value={n} disabled={n>t.floor&&data.total-t.floor+n>data.cap}>保底 {n} 批</option>)}
   </select>
  </div>)}
  {data&&!data.items.length&&<p>认领 RA 研究任务后，可在这里分配并发。</p>}
 </section>
}
