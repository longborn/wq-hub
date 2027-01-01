import React,{useState,useEffect} from 'react'
import {ListChecks,ChevronRight,RefreshCw,Activity,Clock,AlertCircle,Check,Pause} from 'lucide-react'
import './work-queue.css'

const kinds={mine:'挖掘',pc:'PC 核查',screen:'筛选',check:'官方终验',data:'数据补全',submit:'提交'}
const states={failed:'检查失败',materials:'待补资料',running:'运行中',queued:'排队中',waiting:'等待回执 / 重试',attention:'待确认',paused:'已暂停',done:'已完成',accepted:'平台已接收',rejected:'平台拒绝',unsent:'未发送'}
const icons={failed:AlertCircle,materials:Pause,running:Activity,queued:Clock,waiting:Clock,attention:AlertCircle,paused:Pause,done:Check,accepted:Check,rejected:AlertCircle,unsent:Pause}
const stamp=t=>t?new Date(t).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—'

export function PcThresholds({limits,manage}:any){
 const [saving,setSaving]=useState(false)
 if(!limits)return null
 const {sh,fit,minimum}=limits
 async function save(values){
  setSaving(true)
  try{await manage('pcThresholds',values)}finally{setSaving(false)}
 }
 return <form className="pc-thresholds" key={sh+':'+fit} onSubmit={e=>{
  e.preventDefault()
  const data=new FormData(e.currentTarget)
  void save({sh:Number(data.get('sh')),fit:Number(data.get('fit'))})
 }}>
  <strong>PC 查询优先门槛</strong>
  <label>Sharpe ≥ <input name="sh" type="number" required min={minimum.sh} step="any" defaultValue={sh}/></label>
  <label>Fitness ≥ <input name="fit" type="number" required min={minimum.fit} step="any" defaultValue={fit}/></label>
  <button className="blue" disabled={saving}>保存门槛</button>
  <button type="button" disabled={saving} onClick={e=>{e.currentTarget.form?.reset();void save(minimum)}}>恢复平台标准</button>
  <small>两项均达标时优先查询，其余继续排队。最低 S {minimum.sh}、F {minimum.fit}，地区、Delay 或 SA 标准更高时按更高值执行。</small>
 </form>
}

type QueueRow={at?:string,nextPoll?:number,tries?:number,kind:string,alpha?:string,name:string}
function sortQueue(rows:QueueRow[],order:string){
 const time=(x:QueueRow)=>x.nextPoll??Date.parse(x.at||'')
 if(order==='new'||order==='old'){
  const direction=order==='new'?-1:1
  rows.sort((a,b)=>{
   const x=time(a),y=time(b)
   if(!Number.isFinite(x)||!Number.isFinite(y))return Number.isFinite(x)?-1:Number.isFinite(y)?1:0
   return direction*(x-y)
  })
 }else if(order==='tries')rows.sort((a,b)=>(b.tries??0)-(a.tries??0))
 else if(order==='kind')rows.sort((a,b)=>kinds[a.kind].localeCompare(kinds[b.kind],'zh-CN'))
 else if(order==='name')rows.sort((a,b)=>(a.alpha||a.name).localeCompare(b.alpha||b.name,'zh-CN',{numeric:true}))
}

export function WorkQueue({compact,api,go,detail,limits,manage}:any){
 const [data,setData]=useState<any>(),[error,fail]=useState(false),[tick,refresh]=useState(0)
 const [order,setOrder]=useState(()=>localStorage.getItem('workQueueOrder')||'default')
 const [type,choose]=useState(''),[state,filter]=useState(''),[term,search]=useState(''),[limit,more]=useState(40)
 useEffect(()=>{
  let alive=true,busy=false
  async function load(){
   if(busy||document.hidden)return
   busy=true
   try{const result=await api('work-queue'+(compact?'?compact=true':''));if(alive){setData(result);fail(false)}}
   catch{if(alive)fail(true)}finally{busy=false}
  }
  void load()
  const timer=setInterval(load,compact?10000:5000)
  document.addEventListener('visibilitychange',load)
  return()=>{alive=false;clearInterval(timer);document.removeEventListener('visibilitychange',load)}
 },[compact,tick])
 const warning=error?'队列未更新，请检查服务':data?.warnings.join('；')
 if(compact)return <button className="wq-summary" onClick={()=>go(7)}><ListChecks size={17}/><strong>任务队列</strong>
  {data&&<><b>运行中 {data.counts.running||0}</b>{Object.entries(kinds).map(([k,v])=><span key={k}>{v} {data.live[k]||0}</span>)}</>}
  {warning&&<span>{warning}</span>}<ChevronRight size={16}/></button>
 const rows=(data?.items||[]).filter(x=>(!type||x.kind===type)&&(!state||x.state===state)&&[x.name,x.batch,x.route,x.region,x.note].join(' ').toLowerCase().includes(term.trim().toLowerCase()))
 sortQueue(rows,order)
 return <section className="wq-sheet">
  <div className="wq-line"><strong>运行中 {data?.counts.running??0}</strong><span className="muted">近 7 天任务 · 北京时间 {stamp(data?.at)} · 每 5 秒刷新</span><button aria-label="刷新任务队列" onClick={()=>refresh(t=>t+1)}><RefreshCw size={15}/></button></div>
  {warning&&<p role="alert">{warning}</p>}
  <div className="wq-types">{Object.entries({'':'全部类型',...kinds}).map(([k,v])=><button data-variant={v} key={k} data-kind={k} aria-pressed={k===type} onClick={()=>{choose(k);more(40)}}>{v} {k&&(data?.live[k]||0)}</button>)}</div>
  {(!type||type==='mine')&&data?.runners?.map(r=><div className="wq-line" key={r.id}>
   <strong>{r.id} · {r.label}</strong><span>在途 {r.running} 批 · 排队 {r.queued} 批 · 待取回 {r.fetch} 批</span>
   <span className="muted">{r.auto?'自动续接 · ':''}心跳检查 {stamp(r.at)}</span>
  </div>)}
  {type==='pc'&&<PcThresholds limits={limits} manage={manage}/>}
  <div className="wq-line"><select aria-label="任务状态" value={state} onChange={e=>{filter(e.target.value);more(40)}}><option value="">全部状态</option>{Object.entries(states).map(([k,v])=><option key={k} value={k}>{v} ({data?.items?.filter(x=>x.state===k&&(!type||x.kind===type)).length||0})</option>)}</select>
  <select aria-label="任务排序" value={order} onChange={e=>{
   setOrder(e.target.value);more(40);localStorage.setItem('workQueueOrder',e.target.value)
  }}>
   <option value="default">默认 · 状态优先</option><option value="old">时间 · 最早优先</option><option value="new">时间 · 最新优先</option>
   <option value="tries">请求次数 · 从多到少</option><option value="kind">按任务类型</option><option value="name">按批次名 / Alpha ID</option>
  </select>
  <input type="search" aria-label="搜索任务" placeholder="搜索批次、Alpha ID、区域" value={term} onChange={e=>{search(e.target.value);more(40)}}/><span className="muted">{rows.length} 项</span></div>
  {type==='submit'?<p className="muted">近 7 天回执及跨天待确认记录 · 平台已接收 {data?.counts.accepted||0} · 平台拒绝 {data?.counts.rejected||0} · 未发送 {data?.counts.unsent||0}。已发出的 Alpha 自动移出候选池和提交篮子。</p>:<p className="muted">显示北京时间近 7 天（含今天）更新的记录和跨天仍在执行的任务。类型旁为运行数，挖掘按批次计，超过 15 分钟未更新列入待确认。</p>}
  <div className="wq-entry wq-head"><span>类型 / 状态</span><span>批次或 Alpha</span><span>当前步骤</span><span>时间</span></div>
  {rows.slice(0,limit).map(x=>{const Icon=icons[x.state];return <div className="wq-entry" key={x.key} data-state={x.state}>
   <div><strong>{kinds[x.kind]}</strong><small><Icon size={13}/>{states[x.state]}</small></div>
   <div>{x.alpha?<button className="text" onClick={()=>detail(x.alpha)}>{x.alpha}</button>:<strong>{x.name}</strong>}<small>{[x.route,x.region,x.batch,x.size!=null?`${x.size} 条`:null].filter(Boolean).join(' · ')}</small></div>
   <div>{x.note}{x.preferred!=null&&<small>{x.manual?'手动优先':x.preferred?'门槛优先':'普通'} · S {x.sh??'—'} / F {x.fit??'—'}</small>}{x.round&&<small>第 {x.round} 轮 · 已用 {Math.floor(x.elapsed/60)} 分 {x.elapsed%60} 秒 / {x.window/60} 分钟</small>}
    {x.kind==='submit'&&x.window&&<small>已等待 {Math.floor(x.elapsed/60)} 分 {x.elapsed%60} 秒 / {x.window/60} 分钟</small>}
    {x.tries>0&&<small>{x.kind==='submit'?'回执查询':'累计请求'} {x.tries} 次</small>}</div>
   <div>{stamp(x.nextPoll||x.at)}{(x.nextPoll||x.at)&&<small>{x.nextPoll?'下次查询（北京时间）':x.started?'启动':'更新'}</small>}</div>
  </div>})}
  {!rows.length&&<p role="status">{!data?'正在读取本地队列…':'当前条件下没有任务'}</p>}
  {rows.length>limit&&<button onClick={()=>more(limit+40)}>显示更多 · 还剩 {rows.length-limit} 项</button>}
 </section>
}
