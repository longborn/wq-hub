import React,{useEffect,useState} from 'react'
import './usage.css'

let token='',page='',tab='',dialog='',installed=false
let pending=new Map<string,number>(),seen=new Set<string>()
let current:string[]|null=null
const context=()=>dialog||tab||page
function add(key:string,metric:string,where=context()){
 if(!token||!key||!where)return
 const id=JSON.stringify([key,where,metric])
 pending.set(id,(pending.get(id)||0)+1)
}
async function flush(){
 if(!pending.size)return
 const batch=Array.from(pending).slice(0,400)
 for(const [id] of batch)pending.delete(id)
 try{
  const r=await fetch('/api/usage',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json','X-Hub':token},
   body:JSON.stringify({rows:batch.map(([id,n])=>[...JSON.parse(id),n])})})
  if(!r.ok)throw Error()
 }catch{
  for(const [id,n] of batch)pending.set(id,n+(pending.get(id)||0))
 }
}
export function requestOutcome(response:Promise<Response>){
 if(!current)return
 const [key,where]=current
 response.then(r=>add(key,r.ok?'ok':'fail',where),()=>add(key,'fail',where))
}
function interact(e:Event){
 const el=(e.target as Element)?.closest<HTMLElement>('[data-usage]')
 if(!el||el.matches(':disabled'))return
 if((e.type==='change')!==el.matches('select,input[type=checkbox],input[type=radio]'))return
 const key=el.dataset.usage!
 mark(key)
 add(key,'click')
 const here=current=[key,context()]
 setTimeout(()=>{if(current===here)current=null},0)
}
function mark(key:string){
 if(!seen.has(key)){seen.add(key);add(key,'seen')}
}
let frame=0
function scan(){
 if(frame||document.hidden)return
 frame=requestAnimationFrame(()=>{
  frame=0
  const root=dialog?document.querySelector('.drawer'):document
  root?.querySelectorAll<HTMLElement>('[data-usage]').forEach(el=>{
   const key=el.dataset.usage!
   if(seen.has(key)||el.matches(':disabled')||el.closest('[inert]'))return
   const r=el.getBoundingClientRect()
   if(r.width&&r.height&&r.bottom>0&&r.top<innerHeight&&r.left<innerWidth&&r.right>0&&getComputedStyle(el).visibility==='visible')mark(key)
  })
 })
}
export function trackView(auth:string,name:string,section:string,modal?:string){
 token=auth
 const p='page:'+name,t=section?'tab:'+section:'',d=modal?'dialog:'+modal:''
 if(p!==page)add(p,'visit',p)
 if(t&&(t!==tab||p!==page))add(t,'visit',t)
 if(d&&d!==dialog)add(d,'visit',d)
 page=p;tab=t;dialog=d;seen.clear()
 if(!installed){
  installed=true
  for(const event of ['click','change'])document.addEventListener(event,interact,true)
  document.addEventListener('scroll',scan,true)
  window.addEventListener('resize',scan)
  window.addEventListener('pagehide',flush)
  document.addEventListener('visibilitychange',()=>document.hidden?flush():scan())
  new MutationObserver(scan).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['open','disabled','data-usage']})
  setInterval(flush,2000)
 }
 scan()
}
const time=(s:string)=>s?new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'—'
export function UsagePanel({api}){
 const [days,period]=useState(7),[data,set]=useState<any>(),[filter,show]=useState('全部'),[search,find]=useState(''),[rev,reload]=useState(0)
 useEffect(()=>{
  let active=true
  flush().then(()=>api('usage?days='+days)).then(r=>{if(active)set(r)}).catch(()=>{if(active)set(null)})
  return ()=>{active=false}
 },[days,rev])
 const items=data?.items||[]
 const views=items.filter(x=>['页面','分栏','弹窗'].includes(x.kind))
 const buttons=items.filter(x=>x.kind==='按钮')
 const rows=items.filter(x=>{
  const match=filter==='全部'||filter===x.kind||(filter==='出现未点'&&x.seen&&!x.click)||(filter==='未出现'&&!x.seen&&!x.click&&!views.includes(x))
  return match&&[x.label,x.source,...Object.keys(x.contexts)].join(' ').toLowerCase().includes(search.toLowerCase())
 }).sort((a,b)=>b.click+b.visit-a.click-a.visit)
 return <div className="usage">
  <div className="tools"><select aria-label="统计周期" value={days} onChange={e=>period(+e.target.value)}>{[1,7,30].map(n=><option key={n} value={n}>近 {n} 天</option>)}</select>
   <button onClick={()=>reload(rev+1)}>刷新统计</button></div>
  {data===null?<p>统计读取失败，请刷新。</p>:!data?<p>正在汇总…</p>:<>
   <div className="values"><div>主页面访问<strong>{views.filter(x=>x.kind==='页面').reduce((n,x)=>n+x.visit,0)}</strong></div><div>按钮点击<strong>{buttons.reduce((n,x)=>n+x.click,0)}</strong></div><div>用过的按钮<strong>{buttons.filter(x=>x.click).length} / {buttons.length}</strong></div></div>
   <p>首次记录 {time(data.first)}（北京） · 当前版本清单</p>
   <p className="muted">出现指可用控件进入视口。同一列表的行操作按功能合并。请求成功 / 失败仅统计操作直接触发的 HTTP 请求。</p>
   <div className="tools"><select aria-label="使用情况" value={filter} onChange={e=>show(e.target.value)}>{['全部','页面','分栏','弹窗','按钮','控件','出现未点','未出现'].map(k=><option key={k}>{k}</option>)}</select>
   <input placeholder="搜索名称或所在页面" value={search} onChange={e=>find(e.target.value)}/><span>{rows.length} 项</span></div>
   {rows.map(x=><div className="usage-row" key={x.id}>
    <div><strong>{x.label}</strong> · {x.kind}<small>{Object.keys(x.contexts).join(' · ')||x.source} {x.source&&' · '+x.id.slice(-6)}</small></div>
    <div>{views.includes(x)?x.visit+' 次访问':x.click?x.click+' 次操作':x.seen?'出现未点':'未出现'}
     <small>{x.ok+x.fail>0?'请求 '+x.ok+' / '+x.fail+' · ':''}{time(x.last)}</small></div>
   </div>)}
  </>}
 </div>
}
