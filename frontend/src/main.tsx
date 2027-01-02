import {raLabel,raSummary} from './raScore'
import {UsagePanel,trackView,requestOutcome} from './usage'
import {RaPool} from './features/tasks/RaPool'
import {TaskRules,TaskScore} from './features/tasks/TaskAcceptance'
import React,{useState as S,useEffect as E} from 'react'
import {createRoot} from 'react-dom/client'
import {LayoutDashboard,Layers3,Library,Workflow,Settings2,Sun,Moon,Search,RefreshCw,ArrowUpRight,ArrowRight,ArrowUp,ArrowDown,ArrowUpDown,Plus,X,Star,PanelRight,Inbox,CheckCheck,ChevronRight,ChevronLeft,Database,Radio,ChartNoAxesCombined,Target,Activity,Bell,CalendarDays,Copy,ExternalLink,FlaskConical,ListFilter,GripVertical,Trash2} from 'lucide-react'
import './styles/base.css'
import {WorkQueue,PcThresholds} from './features/queue/WorkQueue'
import {Capacity,ProgressPanel,Contributions,Journal,Annual,PyramidMatrix,GeniusPanel,MisPanel,DualClock,PnlHealthBadge,DescriptionDrafter,CatalogBrowser,SaSelectionTool,StoragePanel} from './components/panels'

let token='',msg:any=()=>{}
async function api(path:string,body?:any){
 const response=fetch('/api/'+path,{headers:{'X-Hub':token,'Content-Type':'application/json'},method:body?'POST':'GET',body:body?JSON.stringify(body):undefined})
 requestOutcome(response)
 const r=await response
 if(!r.ok){let e=await r.json().catch(()=>({}));let s=typeof e.detail==='string'?e.detail:'请求失败 '+r.status;msg(s);throw Error(s)}
 return path==='export'?r.blob():r.json()
}
function BasketSubmit({data,close,update}){
 const [busy,setBusy]=S(false),[error,setError]=S(''),[batch,setBatch]=S(''),[rows,setRows]=S<any[]>([])
 const states={PREVIEW:'等待发送',DISPATCHING:'提交中',VERIFIED:'已提交',REJECTED:'平台拒绝',UNCERTAIN:'待核实',NOT_SENT:'未发送',EXPIRED:'已过期'}
 E(()=>{
  if(!batch)return
  let active=true,timer
  const poll=async()=>{
   try{
    const result=await api('operator/batch/'+batch)
    if(!active)return
    setRows(result.items)
    if(result.items.some(r=>['PREVIEW','DISPATCHING'].includes(r.state)))timer=setTimeout(poll,1500)
    else update()
   }catch{if(active)setError('进度读取失败，请查看人工操作记录。')}
  }
  void poll()
  return ()=>{active=false;clearTimeout(timer)}
 },[batch])
 const submit=async()=>{
  if(busy)return
  setBusy(true)
  try{
   const result=await api('operator/batch',{ids:data.ids,confirmation:data.confirmation})
   setBatch(result.batch)
   update()
  }catch(e){setError(e instanceof TypeError?'连接中断，请先核实人工操作记录。':e.message)}
 }
 return <>
  <h4>{data.account} · {busy?'已核实 '+rows.filter(r=>r.state==='VERIFIED').length+'/'+data.ids.length:'可提交 '+data.ids.length+' 条'} · 跳过 {data.items.length-data.ids.length} 条</h4>
  <p className="muted">{busy?'关闭面板后可在人工操作记录查看结果。':'按清单顺序提交。PPA / SA 缺少的资料会自动生成并写入 BRAIN，回读成功后提交。遇到拒绝、回执待核实或资格失效时停止。'}</p>
  {data.items.map((r,i)=>{
   const receipt=rows.find(row=>row.id===r.id)
   return <section style={{padding:"12px 0",borderBottom:"1px solid var(--line)"}} key={r.id}>
    <div className="between"><b>{i+1}. {r.id} · {r.route} · {r.region}</b><strong>{receipt?states[receipt.state]:r.can_proceed?(busy?'待核对':'将提交'):'跳过'}</strong></div>
    {receipt&&<p>{receipt.reason}</p>}
    {r.blockers.map(b=><p key={b.code}>{b.message}</p>)}
    {r.can_proceed&&r.materials.length>0&&<p>提交前自动补齐资料</p>}
    {!busy&&<><p className="muted">评级 {r.grade||'待核'} · {r.route==='PPA'?'PPC':'PC'} {r.localSignal?.ppc??r.localSignal?.pc??'—'}</p>
    {[...r.alerts,...r.warnings].map(w=><p key={w.name}>{w.name}：{w.message}</p>)}
    <details><summary>表达式与设置</summary><pre>{r.code}</pre><pre>{JSON.stringify(r.settings,null,2)}</pre></details></>}
   </section>
  })}
  <p role="alert">{error||data.cooling}</p>
  <div className="row"><button onClick={close}>{busy?'关闭':'取消'}</button>
  {!busy&&data.confirmation&&<button className="blue" onClick={submit}>确认提交 {data.ids.length} 条</button>}</div>
 </>
}

const fmt=(n:any,k=2)=>typeof n==='number'?n.toFixed(k):n||'—',pct=(n:any)=>n!=null?fmt(n*100,1)+'%':'—',num=(v:any)=>v==null?'—':v.toLocaleString('en-US'),date=(v:any)=>v&&v!=='UNKNOWN'?new Date(v).toLocaleString('zh-CN',{hour12:false}).slice(0,-3):'待核',shortDate=(v:any)=>{if(!v||v==='UNKNOWN')return '待核';const d=new Date(v);if(isNaN(d.getTime()))return '待核';const p=(n:number)=>String(n).padStart(2,'0');return `${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`}
import {Recommendations} from './features/recommendations/Recommendations'
const nav=['今日工作台','金字塔与运营','Alpha 中心','已提交','研究任务','提交篮子','今日推荐','任务队列'],icons=[LayoutDashboard,ChartNoAxesCombined,Layers3,Library,Workflow,Inbox,CalendarDays,ListFilter]
const states:any={EXPIRED:'到期未达标',AWAIT_SUBMIT:'待人工提交',BUDGET:'预算用完',SC_DISCARDED:'SC 废弃',PC_DISCARDED:'PC 废弃',LOCAL_READY:'可提交',CHECK_PASSED:'可提交',ACTIVE:'进行中',READY:'待认领',DONE:'已完成',COMPLETE:'已完成',HANDOFF:'待接手',BLOCKED:'已阻塞',STALE_POOL:'待复查',READY_REVIEW:'待复查',SHORTLIST:'研究线索',WAIT_CHECK:'待终验',COARSE_SCREEN:'粗筛',RETIRED:'淘汰',PARKED:'已停放',SUBMITTED:'已提交',ALTERNATIVE:'备选',QUEUED:'排队中',UNKNOWN:'待核'}
const taskStateGroups:[string,string][]=[['','全部'],['ACTIVE','进行中'],['READY','待认领'],['HANDOFF','待接手'],['BLOCKED','已阻塞'],['DONE','已完成']]
const normTaskState=(s:string)=>s==='COMPLETE'?'DONE':s
const genius:any={operatorAvg:'平均算子数',fieldAvg:'平均字段数',operatorCount:'算子覆盖',fieldCount:'字段覆盖',communityActivity:'社区活跃',maxSimulationStreak:'连续模拟'}
const hand:any={request:'原始需求',progress:'进度',attempts:'尝试方向',findings:'有效结果',failures:'失败教训',next_steps:'下一步',artifacts:'产物路径',budget:'预算与已用量',unresolved:'待核请求与位置',user_amendments:'追加要求'}
const link=(i:string)=>'https://platform.worldquantbrain.com/alpha/'+i
const fields:any={id:'Alpha ID',grade:'评级',route:'类型',region:'区域',raScore:'RA 总分',ops:'Genius 算子',sh:'Sharpe',fit:'Fitness',turn:'换手率',dd:'回撤',pc:'PC',ppc:'PPC',sc:'SC',ret:'收益率',mult:'平台倍率',stage:'状态',assetStatus:'平台状态',created:'创建时间',submitted:'提交时间',selected:'PP 标签',observed:'检查时间',pyramid:'金字塔'}
const defaultCols=['id','grade','route','region','ops','raScore','sh','fit','turn','dd','pc','ppc','sc','mult','stage','created']
const sortDefaults:any={id:'asc',grade:'desc',route:'asc',region:'asc',ops:'asc',raScore:'desc',sh:'desc',fit:'desc',turn:'asc',dd:'asc',ret:'desc',pc:'asc',ppc:'asc',sc:'asc',mult:'desc',created:'desc',observed:'desc',submitted:'desc',stage:'asc',selected:'desc',pyramid:'asc'}
const sortOptions:[string,string][]=[['','推荐排序'],['mult','平台倍率'],['created','创建时间'],['sh','Sharpe'],['fit','Fitness'],['ops','Genius 算子数'],['raScore','RA 总分'],['dd','回撤'],['turn','换手率'],['ret','收益率'],['pc','PC'],['ppc','PPC'],['sc','SC'],['grade','评级'],['observed','检查时间'],['submitted','提交时间'],['region','区域'],['route','类型'],['stage','状态'],['pyramid','金字塔'],['id','Alpha ID']]
const createdOptions:[string,string][]=[['','创建时间'],['24h','近 24 小时'],['3d','近 3 天'],['7d','近 7 天'],['30d','近 30 天'],['90d','近 90 天']]
const subDaysOptions:[string,string][]=[['','提交时间'],['24h','近 24 小时'],['3d','近 3 天'],['7d','近 7 天'],['30d','近 30 天'],['90d','近 90 天']]
const statusOptions:[string,string][]=[['','平台状态'],['ACTIVE','活跃 ACTIVE'],['RECHECK','待核 RECHECK'],['INACTIVE','非活跃 / 退役']]
const gateOptions:[string,string][]=[['','全部倍率'],['mult','有倍率加成 (>1×)']]
const saHidden=new Set(['grade','ppc','mult','selected','pyramid','ops','raScore'])
const isSA=(r:any)=>String(r?.route||'').startsWith('SA')
const opNames:any={submit:'正式提交 Alpha',add:'添加 PowerPoolSelected 标签',remove:'移除 PowerPoolSelected 标签'}
const multSrc:any={check:'官方 /check',asset:'平台快照',calc:'本地计算'}
const multTip=(info:any)=>{if(!info)return '';const parts=[multSrc[info.source]||info.source];if(info.themes?.length)parts.push('主题 '+info.themes.map((t:any)=>t.name+(t.multiplier!=null?' '+t.multiplier+'×':'')).join(' + '));if(info.pyramids?.length)parts.push('金字塔 '+info.pyramids.map((p:any)=>p.name+(p.multiplier!=null?' '+p.multiplier+'×':'')).join(' / '));if(info.sim_mult&&info.source==='calc'&&info.sim_mult!==info.value)parts.push('回测快照 '+info.sim_mult+'×');return parts.join(' · ')}
const initCols=()=>{let c:string[]=JSON.parse(localStorage.cols||JSON.stringify(defaultCols));if(localStorage.colsVer!=='6'){if(!c.includes('created'))c=[...c,'created'];if(!c.includes('mult')){let idx=c.indexOf('stage');c=idx>=0?[...c.slice(0,idx),'mult',...c.slice(idx)]:[...c,'mult']}if(!c.includes('sc')){let idx=c.indexOf('ppc');if(idx<0)idx=c.indexOf('pc');c=idx>=0?[...c.slice(0,idx+1),'sc',...c.slice(idx+1)]:[...c,'sc']}if(!c.includes('ops')){let idx=c.indexOf('region');c=idx>=0?[...c.slice(0,idx+1),'ops',...c.slice(idx+1)]:[...c,'ops']}if(!c.includes('raScore'))c.splice(c.indexOf('ops')+1,0,'raScore');localStorage.cols=JSON.stringify(c);localStorage.colsVer='6'}return c.filter(k=>k in fields)}
function Chart({values,labels=[]}:any){
 const [hover,h]=S(-1)
 if(!values.length)return <p>暂无可用序列</p>
 let min=Math.min(0,...values),max=Math.max(...values),w=640,step=w/Math.max(values.length-1,1)
 let pts=values.map((v,i)=>[i*step,104-94*(v-min)/(max-min||1)])
 let d='M'+pts.join(' L')
 return <div className="chart" onMouseLeave={()=>h(-1)} onMouseMove={e=>h(Math.min(values.length-1,Math.max(0,Math.round((e.clientX-e.currentTarget.getBoundingClientRect().left)/e.currentTarget.clientWidth*(values.length-1)))))}>
 <svg viewBox="0 0 640 110" preserveAspectRatio="none"><defs><linearGradient id="fill" x1="0" x2="0" y1="0" y2="1"><stop stopColor="#4f74ff" stopOpacity=".28"/><stop offset="100%" stopColor="#4f74ff" stopOpacity=".01"/></linearGradient></defs>
 {[10,42,74,105].map(y=><path key={y} d={'M0 '+y+'H640'} stroke="var(--line)" strokeDasharray="4 4"/>)}
 <path d={d+' L640 110 L0 110Z'} fill="url(#fill)"/><path d={d} fill="none" stroke="#466cff" strokeWidth="2.6" vectorEffect="non-scaling-stroke"/>
 {pts[hover]&&<path d={'M'+pts[hover][0]+' 0V110'} stroke="#466cff"/>}</svg>
 {pts[hover]&&<b style={{position:'absolute',top:0,left:Math.min(73,hover*100/values.length)+'%'}}>{labels[hover]} · {num(values[hover])}</b>}
 <div className="between muted">{labels.filter((_,i)=>i%Math.ceil(labels.length/7)===0).map(d=><span key={d}>{d.slice(5)}</span>)}</div></div>
}
const screenReasons:Record<string,string>={passed:'粗筛通过',same_group:'同组已有代表',retired_group:'整组淘汰',correlated:'互相关淘汰',inactive_years:'活跃年份不足',missing_records:'待补历史',history_unknown:'历史待核',overlap_unknown:'重叠样本待核',ppa_review:'PPA 待核',ppa_profile:'PPA 历史指标',RETIRED:'人工淘汰',PARKED:'已停放',CORRELATED:'相关性通过',PLATFORM:'平台通过',SUBMITTED:'已提交',below_floor:'低于初筛门槛',failed_or_incomplete:'终验失败或缺少快照',correlation:'相关性超限',queried_unresolved:'查询待核',deferred:'暂缓'}
function App(){
 const [home,H]=S<any>(),[page,P]=S(0),[tab,T]=S('候选池'),[group,SG]=S<'RA'|'SA'>('RA'),[list,L]=S<any>({items:[],total:0,counts:{RA:0,SA:0}}),[filter,F]=S<any>({}),[pg,G]=S(0),[drawer,D]=S<any>(null),[sel,B]=S<string[]>([]),[selTasks,BT]=S<string[]>([]),[selBasket,BB]=S<string[]>([]),[lastSel,LS]=S<any>({alpha:'',task:'',basket:''}),[tick,R]=S(0),[notice,N]=S(''),[dark,M]=S(localStorage.dark==='1'),[cols,C]=S<string[]>(initCols),[search,Q]=S(''),[basketCmp,BC]=S<any>(null),[basketCmpBusy,BCB]=S(false),[dragIdx,DI]=S(-1),[cmpOpts,CO]=S({threshold:0.7,same_region:true,window_years:4})
 const [aiOn,setAiOn]=S(false)
 const [aiStatus,setAiStatus]=S<Record<string,string>>({})
 const aiSeen=React.useRef(new Set<string>())
 const aiIds=page===5&&aiOn?(home?.basket||[]).filter(r=>['PPA','SA_OWN','SA_NOT_OWN'].includes(r.route)).map(r=>r.id).join(','):''
 E(()=>{
  if(!aiIds)return
  let active=true
  const run=async()=>{
   for(const id of aiIds.split(',')){
    if(!active)return
    if(aiSeen.current.has(id))continue
    aiSeen.current.add(id)
    const status=(v:string)=>setAiStatus(old=>({...old,[id]:v}))
    status('生成中…')
    try{
     const d=await api('draft-description/'+id)
     if(d.savedAt){status('已有草稿');continue}
     const path='personal/description/'+id
     const generated=await api(path,{action:'generate',version:d.version})
     await api(path,{...generated,action:'save',version:d.version,onlyNew:true})
     status('草稿已生成')
    }catch{status('请打开草稿重试')}
   }
  }
  void run()
  return()=>{active=false}
 },[aiIds])
 const [screenBusy,setScreenBusy]=S(false)
 const [retiring,setRetiring]=S(false)
 msg=N
 const refresh=async()=>H(await api('home'))
 E(()=>{
  let active=true,reading=false
  const read=async()=>{
   if(!token||document.hidden||reading)return
   reading=true
   try{const resources=await api('resources');if(active)H(h=>h?{...h,resources}:h)}
   catch{if(active)H(h=>h?{...h,resources:{...h.resources,disconnected:true}}:h)}
   finally{reading=false}
  }
  api('session').then(async x=>{token=x.token;await refresh();if(active)void read()})
  const t=setInterval(()=>token&&!document.hidden&&refresh().catch(()=>{}),20000)
  const live=setInterval(read,10000)
  document.addEventListener('visibilitychange',read)
  return()=>{active=false;clearInterval(t);clearInterval(live);document.removeEventListener('visibilitychange',read)}
 },[])
 E(()=>{if(notice){let t=setTimeout(()=>N(''),3600);return()=>clearTimeout(t)}},[notice])
 E(()=>{document.documentElement.className=dark?'dark':'';localStorage.dark=dark?'1':'0'},[dark])
 E(()=>{let active=true,t=setTimeout(async()=>{if(token&&(page===0||page===2||page===3)){let params:any={tab,page:pg,...filter};if(page===2)params.group=group;let x=await api('alphas?'+new URLSearchParams(params));if(active)L(x)}},180);return()=>{active=false;clearTimeout(t)}},[tab,page,group,filter,pg,tick,!!home,home?.stats?.shortlist,home?.stats?.autoPC?.done,home?.stats?.candidates,home?.stats?.ready])
 const [rechecking,setRechecking]=S(false)
 const [poolReport,setPoolReport]=S('')
 const basketKey=(home?.basket||[]).map((a:any)=>a.id).join(',')
 E(()=>{let active=true;if(token&&page===5&&basketKey){BCB(true);api('compare',{ids:basketKey.split(','),pool:true,...cmpOpts}).then(r=>{if(active){BC(r);BCB(false)}}).catch(()=>{if(active)BCB(false)})}else if(!basketKey){BC(null)}return()=>{active=false}},[page,basketKey,tick,cmpOpts])
 E(()=>{const fn=e=>{if(e.key==='Escape')D(null)};window.addEventListener('keydown',fn);return()=>window.removeEventListener('keydown',fn)},[])
 React.useLayoutEffect(()=>{if(home)trackView(token,nav[page],page===2||page===3?tab:'',drawer?.kind)},[!!home,page,tab,drawer?.kind])
 if(!home)return <main style={{padding:80}}>WQ Hub · 正在读取本机索引… {notice}</main>
 const {stats,trend,tasks,inventory:inv}=home,basket=home.basket.map(a=>a.id),kind=drawer?.kind,x=drawer?.data
 const operate=async({id,action,confirmation})=>{
  if(action!=='submit'){D({kind:'人工操作'});await post('operator',{id,action});return}
  const pending={kind:'正在核对提交信息'}
  D(pending)
  try{
   const result=await api('operator',{id,action,confirmation})
   D(d=>d===pending?{kind:'提交记录',message:result.message}:d)
   N(result.message);R(v=>v+1);void refresh()
  }catch(e){
   D(d=>d===pending?{kind:'提交记录',message:e instanceof TypeError?'连接中断，请先核对操作记录，避免重复提交。':String(e.message)}:d)
  }
 }
 const previewOperate=async(id,action)=>{await open('操作预览','operator/preview',{id,action})}
 const go=(p,t=p===3?'已提交':p===2?'全库筛选':'候选池',f:any=p===3?{sort:'submitted',order:'desc'}:{},gr?:'RA'|'SA')=>{P(p);T(t);if(t==='候选池'){SG(gr||group);L({items:[],total:0,counts:{RA:0,SA:0}})}else if(gr)SG(gr);F(f);G(0);B([]);BT([]);BB([]);D(null);window.scrollTo(0,0)}
 const switchGroup=(gr:'RA'|'SA')=>{if(gr===group)return;SG(gr);L({...list,items:[],total:0});const {route:_,...rest}=filter;if(gr==='SA'){delete rest.grade;delete rest.unlit;delete rest.max_ops;delete rest.ra_band;if(rest.gate==='mult')delete rest.gate;if(saHidden.has(rest.sort)){delete rest.sort;delete rest.order}}F(rest);G(0);B([])}
 const edit=(k,v)=>{F({...filter,[k]:v});G(0)}
 const setSort=(k:string,dir?:string)=>{if(!k){const {sort:_,order:__,...rest}=filter;F(rest)}else{F({...filter,sort:k,order:dir||sortDefaults[k]||'desc'})}G(0)}
 const toggleSort=(k:string)=>{if(!sortDefaults[k])return;const cur=filter.sort===k?(filter.order||sortDefaults[k]):null;setSort(k,cur?(cur==='desc'?'asc':'desc'):sortDefaults[k])}
 const post=async(path,b)=>{let z=await api(path,b);N(z.message||'已更新');R(v=>v+1);await refresh();return z}
 const manage=(op,b={})=>post('manage',{op,...b})
 const setBasket=(ids)=>manage('basket',{ids,prev:basket})
 const add=i=>setBasket(basket.includes(i)?basket.filter(j=>j!==i):[...basket,i])
 const open=async(kind,path,body?:any)=>{D({kind:'读取中'});try{D({kind,data:await api(path,body)})}catch{D(null)}}
 const detail=i=>open('Alpha 详情','detail/'+i)
 const compare=(ids,pool=false,opts?:any)=>open('组合比较','compare',{ids,pool,...cmpOpts,...(opts||{})})
 const recheckPool=async()=>{
  if(rechecking)return
  setRechecking(true)
  setPoolReport('')
  try{const result=await post('checks',{mode:'pool'});setPoolReport(result.message)}
  catch(e:any){N(e.message)}finally{setRechecking(false)}
 }
 const recheckBasket=async(ids)=>{
  if(rechecking)return
  setRechecking(true)
  try{await post('checks',{ids,mode:'basket'})}catch(e:any){N(e.message)}finally{setRechecking(false)}
 }
 const check=(ids,mode='check',force=false)=>post('checks',{ids,mode,force})
 const updateCmpOpts=(patch:any)=>CO((prev:any)=>({...prev,...patch}))
 const applyMisOrder=(selectedIds:string[])=>{
  const picked=new Set(selectedIds)
  const byId:any=Object.fromEntries((home?.basket||[]).map((r:any)=>[r.id,r]))
  const chosenRegular=selectedIds.filter(id=>!byId[id]?.readiness?.pure_ppa)
  const chosenPurePpa=selectedIds.filter(id=>byId[id]?.readiness?.pure_ppa)
  const rest=basket.filter((id:string)=>!picked.has(id))
  setBasket([...chosenRegular,...chosenPurePpa,...rest])
 }
 const togglePick=(setter:any,key:'alpha'|'task'|'basket',id:string,ordered:string[],shift:boolean)=>{
  const anchor=lastSel[key]
  setter((cur:string[])=>{
   if(shift&&anchor&&ordered.includes(anchor)&&ordered.includes(id)){
    const a=ordered.indexOf(anchor),b=ordered.indexOf(id)
    const slice=ordered.slice(Math.min(a,b),Math.max(a,b)+1)
    const adding=!cur.includes(id)
    return adding?Array.from(new Set([...cur,...slice])):cur.filter(x=>!slice.includes(x))
   }
   return cur.includes(id)?cur.filter(x=>x!==id):[...cur,id]
  })
  LS((prev:any)=>({...prev,[key]:id}))
 }
 const retireGroups=async()=>{
  const ids=[...sel]
  if(!ids.length||retiring)return
  setRetiring(true)
  try{
   const path='personal/retire-groups'
   N('正在核对同组变体和提交篮子…')
   const plan=await api(path,{ids})
   if(!window.confirm(`整组删除 · 选中 ${ids.length} 条，合并为 ${plan.groups} 组\n${ids.slice(0,8).join('、')}${ids.length>8?'…':''}\n\n按路线、地区、Delay、中性化和研究机制匹配，含筛选范围外的同组变体。\n共 ${plan.count} 条未提交 Alpha 将移至「已淘汰」，其中 ${plan.basket} 条移出提交篮子。\n后续粗筛将持续跳过这些组。确认整组删除？`))return
   await post(path,{ids,version:plan.version})
   B(current=>current.filter(id=>!ids.includes(id)))
   G(0)
  }finally{setRetiring(false)}
 }
 const retireSelected=async()=>{
  const ids=[...sel]
  const inBasket=home.basket.filter(r=>ids.includes(r.id)).length
  if(!ids.length||retiring||!window.confirm(`确认批量删除所选的 ${ids.length} 条 Alpha？\n${ids.slice(0,10).join('、')}${ids.length>10?'…':''}\n记录将移至「已淘汰」，同时移出提交篮子（选中 ${inBasket} 条）。已提交记录自动跳过。`))return
  setRetiring(true)
  try{
   await post('personal/retire',{ids})
   B(current=>current.filter(id=>!ids.includes(id)))
   G(0)
  }finally{setRetiring(false)}
 }
 const batchPersonal=async(patch:any)=>{
  if(!sel.length)return
  await post('personal/batch',{ids:sel,...patch})
 }
 const batchTasks=async(action:'claim'|'finish'|'delete')=>{
  if(!selTasks.length)return
  if(action==='delete'){
   const picked=tasks.filter((t:any)=>selTasks.includes(t.id))
   const mirrors=picked.filter((t:any)=>t.mirror).length
   const hubCount=picked.length-mirrors
   modal('确认删除任务',{ids:selTasks.slice(),count:picked.length,mirrors,hubCount,titles:picked.slice(0,8).map((t:any)=>t.title)})
   return
  }
  await post('task/batch',{action,ids:selTasks,actor:'本人'})
  BT([])
 }
 const confirmDeleteTasks=async(data:any)=>{
  const ids:string[]=data?.ids||[]
  if(!ids.length){D(null);return}
  if(data.single){
   await post('task',{action:'delete',id:ids[0],rev:data.rev,actor:'本人'})
  }else{
   await post('task/batch',{action:'delete',ids,actor:'本人'})
   BT(prev=>prev.filter(id=>!ids.includes(id)))
  }
  D(null)
 }
 const moveBasketSelected=(toTop:boolean)=>{
  if(!selBasket.length)return
  const picked=new Set(selBasket)
  const chosen=basket.filter((id:string)=>picked.has(id))
  const rest=basket.filter((id:string)=>!picked.has(id))
  setBasket(toTop?[...chosen,...rest]:[...rest,...chosen])
 }
 const modal=(kind,data?:any)=>D({kind,data})
 const historyPage=async(q='',before=0)=>{
  const rows=await api('screen-history?q='+encodeURIComponent(q)+'&before='+before)
  modal('粗筛记录',{q,rows})
 }
 const rescreen=async()=>{
  if(screenBusy||!window.confirm('按当前规则重新粗筛全部符合条件的历史 Alpha？将重新选择机制代表并计算互相关，保留历次记录和人工淘汰设置。'))return
  setScreenBusy(true)
  try{await manage('rescreen');G(0);B([])}finally{setScreenBusy(false)}
 }
 const primary=(p)=>page===p?'active':''
 const badge=(v,cl='')=><span className={'badge '+cl}>{v||'待核'}</span>
 const a=x?.item
 const newest=trend.slice().reverse()
 const show=(v,k,compactDate=false)=>k==='pc'?fmt(v,4):k==='grade'?badge(v,'grade '+v):k==='ops'?(typeof v==='number'?String(v):'—'):k==='mult'?(v!=null?badge(fmt(v)+'×','mult'+(v>=2?' high':v>1?' mid':'')):'—'):k==='sc'?(typeof v==='number'?badge(fmt(v),v>=0.7?'danger-badge':v>=0.55?'warn-badge':'A'):'—'):k==='assetStatus'?badge(v||'待核',v==='ACTIVE'?'A':'warn-badge'):k==='stage'?states[v]||v||'回测':k==='selected'?v?'已选':'—':['dd','turn','ret'].includes(k)?pct(v):['created','observed','submitted'].includes(k)?(compactDate?shortDate(v):date(v)):fmt(v)
 const renderRegion=(a:any)=>{
  const pyrs=!isSA(a)?(a.pyramids||[]):[]
  return <span className="reg-cell"><span>{a.region||'—'}</span>{pyrs.map((p:any)=><span key={p.name} className={'pyr-tag '+(p.lit?'lit':'unlit')} title={`${p.name} · 本季${p.lit?'已点亮':'未点亮'} (${p.count}/${p.threshold})`}>{p.abbr}</span>)}</span>
 }
 const table=(items,compact=false,selectable=!compact)=>{
 const saView=!compact&&page===2&&group==='SA'
 const baseKeys=compact?['id','grade','stage','region','sh','fit','pc','mult']:page===3?Array.from(new Set([...cols.filter(k=>k!=='stage'),'assetStatus','selected','submitted'])):['候选池','废弃区'].includes(tab)?Array.from(new Set(['id',...(saView?[]:['grade']),'stage','pc','observed',...cols.filter(k=>!saView||!saHidden.has(k))])):saView?cols.filter(k=>!saHidden.has(k)):cols
 const onlyPpa=!compact&&(filter.route==='PPA'||(page===3&&['PPA','已选','未选 PPA','退役带标签'].includes(tab))||(items.length>0&&items.every((x:any)=>x.route==='PPA')&&filter.route!=='RA'&&filter.route!=='ATOM'))
 const onlyRa=!compact&&(saView||filter.route==='RA'||filter.route==='ATOM'||(filter.route!=='PPA'&&!onlyPpa&&items.length>0&&items.every((x:any)=>x.route!=='PPA')))
 const keys=baseKeys.filter(k=>(!(k==='ppc'&&onlyRa))&&(!(k==='pc'&&onlyPpa)))
 const other:'RA'|'SA'=group==='RA'?'SA':'RA',otherCount=list.counts?.[other]||0
 const orderedIds=items.map((a:any)=>a.id)
 return <div className="scroll"><table className="alpha-tbl"><thead><tr>{selectable&&<th className="col-cb"><input type="checkbox" title="全选 / 取消全选当前列表（支持 Shift 区间连选）" checked={!!items.length&&items.every(a=>sel.includes(a.id))} onChange={e=>B(e.target.checked?Array.from(new Set([...sel,...orderedIds])):sel.filter(id=>!orderedIds.includes(id)))}/></th>}{keys.map(k=>{const sortable=!compact&&!!sortDefaults[k],active=sortable&&filter.sort===k,dir=active?(filter.order||sortDefaults[k]):null;return <th key={k} className={(sortable?(active?'sortable sorted':'sortable'):'')+(k==='grade'?' col-grade':k==='ops'?' col-ops':k==='region'?' col-reg':k==='stage'?' col-stage':'')} title={k==='ops'?'Genius 算子种类：单条去重，排除 ts_backfill、group_backfill。点击排序':sortable?'点击按「'+fields[k]+'」排序，拖动可调列序':undefined} onClick={sortable?()=>toggleSort(k):undefined} draggable={!compact} onDragStart={e=>e.dataTransfer.setData('text',k)} onDragOver={e=>e.preventDefault()} onDrop={e=>{let f=e.dataTransfer.getData('text');if(cols.includes(f)&&cols.includes(k)){let c=cols.filter(x=>x!==f);c.splice(cols.indexOf(k),0,f);C(c);localStorage.cols=JSON.stringify(c)}}}>{sortable?<span className="th-sort">{fields[k]}{dir==='asc'?<ArrowUp size={12}/>:dir==='desc'?<ArrowDown size={12}/>:<ArrowUpDown size={11} className="sort-idle"/>}</span>:fields[k]}</th>})}<th className="col-act">操作</th></tr></thead>
 <tbody>{items.map(a=><tr key={a.id} className={sel.includes(a.id)?'row-selected':''} onClick={()=>detail(a.id)}>{selectable&&<td className="col-cb" onClick={e=>{e.stopPropagation();togglePick(B,'alpha',a.id,orderedIds,e.shiftKey)}}><input type="checkbox" checked={sel.includes(a.id)} onChange={()=>{}}/></td>}
 {keys.map(k=>{const isDate=['created','observed','submitted'].includes(k);const tip=k==='raScore'?raSummary(a):k==='mult'?multTip(a.mult_info):k==='ops'?(a.operatorBlocked?'Genius 算子超限或待核':'Genius 去重计数 · 复杂度扣 '+a.operatorPenalty+' 分'):isDate?date(a[k]):k==='stage'&&tab==='候选池'?(a.localReady?'本地筛查和相关性达标':a.ready?'官方通过时间：'+date(a.passedAt):'PC 达标，等待官方终验'):undefined;return <td key={k} title={tip} className={(k==='id'?'mono':k==='sh'&&a.sh>=2?'good':'')+(k==='grade'?' col-grade':k==='ops'?' col-ops':k==='region'?' col-reg':k==='stage'?' col-stage':'')}>{k==='raScore'?(a.raScore==null?(a.route==='RA'?'待核':'—'):badge(raLabel(a),a.raScorePass?'A':'warn-badge')):k==='region'?renderRegion(a):k==='ppc'&&a.route==='RA'?'—':k==='pc'&&a.route==='PPA'?'—':k==='route'&&a.route==='UNCLASSIFIED'?(a.atom?'ATOM·待核':'待核'):k==='route'&&a.atom&&!isSA(a)?'ATOM·'+a.route:k==='grade'&&isSA(a)?'—':k==='stage'?(a.stage==='RETIRED'?'已淘汰':a.stage==='SC_DISCARDED'?badge('SC 废弃','FAIL'):a.stage==='PC_DISCARDED'?badge('PC 废弃','FAIL'):tab==='候选池'?(a.ready?badge('可提交','A'):badge('待终验')):a.recommended?'优先推荐':a.ready?'可提交':(a.stage==='READY_REVIEW'||a.stage==='STALE_POOL'||a.verdicts?.platform==='PASS'?'待复查':a.stage==='WAIT_CHECK'?'待终验':a.role==='ALTERNATIVE'?'备选':a.stage==='ACTIVE'?'在队':show(a.stage,k))):show(a[k],k,true)}</td>})}
 <td className="col-act" onClick={e=>e.stopPropagation()}><div className="row" style={{gap:4}}>{!compact&&page===2&&['候选池','全库筛选'].includes(tab)&&a.stage!=='RETIRED'&&<button title="标记为淘汰（保留记录）" className="icon danger" onClick={()=>{if(window.confirm('将 '+a.id+' 标记为淘汰？记录会保留在“已淘汰”视图。'))post('personal',{id:a.id,retire:true})}}><Trash2 size={14}/></button>}{!compact&&<button title="收藏" className="icon" onClick={()=>post('personal',{id:a.id,star:a.star?0:1})}><Star size={14} fill={a.star?'#ffba35':'none'}/></button>}{a.ready&&!a.submitted&&<button className="text" onClick={()=>previewOperate(a.id,'submit')}>提交</button>}{a.submitted||a.stage==='RETIRED'?<a href={link(a.id)} target="_blank" title="在 BRAIN 打开"><ExternalLink size={14}/></a>:<button className="text" style={{padding:'3px 4px'}} onClick={()=>add(a.id)}>{basket.includes(a.id)?'移出':'入篮'}<Plus size={12}/></button>}</div></td></tr>)}</tbody></table>{!items.length&&<div className="empty">当前视图暂无记录{!compact&&page===2&&otherCount>0&&<div style={{marginTop:10}}><button onClick={()=>switchGroup(other)}>查看 {other} 大类（{num(otherCount)} 条）</button></div>}</div>}</div>}
 const taskForm=(title='')=>modal('新建任务',{title})
 const delTask=(t:any)=>{modal('确认删除任务',{single:true,ids:[t.id],rev:t.rev,count:1,mirrors:t.mirror?1:0,hubCount:t.mirror?0:1,titles:[t.title]})}
 const header=(title,action?:any)=><div className="between"><h3>{title}</h3>{action}</div>
 const openTodo=(k:string)=>{if(k==='uncertain'||k==='basketBlocked')go(5);else if(k==='syncError')modal('设置');else if(k==='retiredSelected')go(3,'退役带标签',{sort:'submitted',order:'desc'});else if(k==='jobs')modal('查询队列');else if(k==='staleReview')go(2,'待复查');else if(k==='handoff')go(4,'候选池',{state:'HANDOFF'});else if(k==='blocked')go(4,'候选池',{state:'BLOCKED'})}
 const topCorrFor=(id:string,rows:any[])=>{let best:any=null;for(const p of rows||[]){if(p[0]===id||p[1]===id){const other=p[0]===id?p[1]:p[0];if(!best||Math.abs(p[2])>Math.abs(best.val))best={other,val:p[2],days:p[3]}}}return best}
 const exportFile=async format=>{let blob=await api('export',{ids:sel.length?sel:list.items.map(a=>a.id),format});let a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='WQ-'+(page===2?group+'-':'')+tab+'.'+format;a.click();URL.revokeObjectURL(a.href)}
 const syncingGenius=home.resources?.syncing?.state==='RUNNING'&&home.resources?.syncing?.op==='genius'
 const syncingCatalog=home.resources?.syncing?.state==='RUNNING'&&home.resources?.syncing?.op==='sync_catalog'
 return <><aside><div className="brand"><div className="logo"><Activity size={25}/></div>WQ Hub</div><small>工作空间</small>{nav.map((n,i)=>{let Icon=icons[i];return <button data-variant={n} key={n} className={primary(i)} onClick={()=>go(i)}><Icon/>{n}{i===5&&<b>{basket.length}</b>}</button>})}
 <small>快速访问</small><button onClick={()=>go(2,'收藏')}><Star/>我的收藏</button><button onClick={()=>go(3,'PPA')}><Target/>Power Pool</button><button onClick={()=>modal('数据集与字段目录')}><Database/>字段目录</button><button onClick={()=>modal('SA Selection 预检')}><FlaskConical/>SA 预检</button>
 <div className="bottom"><button onClick={()=>modal('设置')}><Settings2/>系统设置</button><div className="user"><strong>{home.account.slice(0,2)}</strong><div>{home.account}<div className="muted">本机工作区</div></div></div></div></aside>
 <main><header><form className="search" onSubmit={e=>{e.preventDefault();go(2,'全库筛选',{q:search})}}><Search/><input placeholder="搜索筛选结果中的 ID、字段或表达式" value={search} onChange={e=>Q(e.target.value)}/></form><DualClock daily={home.resources?.daily}/><div className="row"><span className="muted"><i className="dot"/>{home.busy?'同步中':'本地'}</span><button className="icon" title="同步本地数据" onClick={()=>manage('sync')}><RefreshCw/></button><button className="icon" title="显示模式" onClick={()=>M(!dark)}>{dark?<Sun/>:<Moon/>}</button><button className="icon" title="查询队列" onClick={()=>modal('查询队列')}><Bell/>{home.pending||''}</button></div></header>
 <article><div className="between title"><div><h1>{nav[page]}</h1><span className="muted">{page===0?new Date().toLocaleDateString('zh-CN',{weekday:'long',month:'long',day:'numeric',year:'numeric'})+'   /   本地同步 '+(home.localAt?date(home.localAt):'尚未同步'):['','Genius 等级、季度金字塔矩阵与覆盖运营','汇总研究成果与终验证据','平台资产快照 · '+date(home.poolAt),'跨会话研究与进度交接','单条或整篮预览，确认后提交','每天北京时间 22:00 核对候选池提交状态并刷新推荐','本机执行状态 · 运行中的任务优先显示'][page]}</span></div><div className="row">{page===0&&<button onClick={()=>go(1)}><ChartNoAxesCombined size={15}/>金字塔与运营</button>}{page===1&&<><button onClick={()=>modal('数据集与字段目录')}><Database size={15}/>字段目录</button><button onClick={()=>modal('SA Selection 预检')}><FlaskConical size={15}/>SA 预检</button></>}<button className={primary(5)} onClick={()=>go(5)}><Inbox/>提交篮子 · {basket.length}</button><button className="blue" onClick={()=>taskForm()}><Plus/>新建任务</button></div></div>
 {(page===0||page===7)&&<WorkQueue key={page} compact={page===0} limits={stats.autoPC?.thresholds} {...{api,go,detail,manage}}/>}
 {(page===0||page===6)&&<Recommendations compact={page===0} {...{api,home,manage,detail,add,check,go}}/>}
 {page===0&&<>
 <Capacity home={home} modal={modal} manage={manage}/><div className="between quota" onClick={()=>modal('账户与额度')}><span>平台日 {home.quota.day}　·　本地记账模拟 <b>{num(home.quota.sim)}</b>　·　资产快照当日提交 <b>{home.quota.submitted}</b>　·　Genius <b>{home.genius?.level||'待核'}</b>{home.genius?.rank?' #'+home.genius.rank:''} · 已点亮 <b>{home.pyramidMatrix?.lit_towers??'—'}</b>/{home.pyramidMatrix?.total_towers??'—'} 塔</span><button className="text">公告与赛事 <ChevronRight/></button></div><div className="metrics">{[['全库筛选',stats.total,'RA '+stats.ra+' · PPA '+stats.ppa+' · SA '+stats.sa,ListFilter,()=>go(2,'全库筛选',{},'RA')],['提交候选',stats.candidates,'可提交 '+stats.ready+' · 待终验 '+(stats.candidates-stats.ready),Layers3,()=>go(2,'候选池',{},'RA')],['已提交资产',stats.submitted,'已选 PPA · '+stats.selected+(stats.retiredSelected?' · 异常 '+stats.retiredSelected:''),Library,()=>go(3)],['复核队列',home.pending,'快通道 '+(home.queueSummary?.fast??0)+' · 慢通道 '+(home.queueSummary?.slow??0),CheckCheck,()=>modal('查询队列')]].map(([t,v,sub,Icon,fn]:any,i)=><section key={t} className={'metric m'+i} onClick={fn}><div className="between"><span>{t}</span><Icon/></div><h2>{num(v)}</h2><div className="between muted">{sub}<ArrowUpRight/></div></section>)}</div>
 <div className="grid"><section className="todo-card">{header('待处理事项',badge((home.todos?.length||0)+' 类'))}{!home.todos?.length?<p className="good" style={{margin:'14px 0 4px'}}>当前无阻断或待处理事项</p>:<div className="todo-list todo-scroll">{home.todos.map((td:any)=><button data-variant={td.kind} key={td.kind} className={'todo-item '+td.level} onClick={()=>openTodo(td.kind)}><div><strong>{td.title}</strong><div className="muted">{td.detail}</div></div><span className="row"><b className="pill">{td.count}</b><ChevronRight size={15}/></span></button>)}</div>}</section>
 <section>{header('今日提交篮子 · '+home.basket.length,<button className="text" onClick={()=>go(5)}>进入提交页 <ArrowRight/></button>)}{!home.basket.length?<div className="muted" style={{marginTop:12}}>篮子为空 · <button className="text" onClick={()=>go(2,'候选池')}>去候选池挑选</button></div>:<div className="basket-mini">{home.basket.slice(0,4).map((r:any,i:number)=><div key={r.id} className="task" onClick={()=>detail(r.id)}><div className="row"><span className="pill">#{i+1}</span><strong className="mono-inline">{r.id}</strong>{r.mult!=null&&show(r.mult,'mult')}{r.readiness?.pure_ppa&&<span className="badge danger-badge">纯 PPA</span>}{badge(r.readiness?.ok?'可提交':'阻断 '+(r.readiness?.blockers?.length||0),r.readiness?.ok?'A':'warn-badge')}</div><span className="muted">{r.region} · {r.route}</span></div>)}{home.basket.length>4&&<button className="text" onClick={()=>go(5)}>还有 {home.basket.length-4} 条 →</button>}</div>}</section></div>
 <div className="grid"><section className="tablecard">{header('提交候选',<div className="row">{sel.length>0&&<><span className="pill">已选 {sel.length}</span><button className="text" onClick={()=>setBasket([...basket,...sel])}>入篮</button><button className="text" onClick={()=>compare(sel,true)}>比较</button><button className="text" onClick={()=>check(sel)}>终验</button><button className="text" onClick={()=>B([])}>清空</button></>}<button className="text" onClick={()=>go(2,'候选池')}>查看全部 <ArrowRight/></button></div>)}{table(list.items.slice(0,5),true,true)}</section>
 <div className="stack"><section>{header('当前主题',<Target/>)}{home.themes.slice(0,2).map((t:any)=><div className="theme" key={t.name}><div className="between"><strong>{t.name}</strong>{t.days_left!=null&&badge(t.days_left>=0?'剩 '+t.days_left+' 天':'已截止')}</div><div className="muted">{t.matched!=null?<><button className="text" style={{padding:0}} onClick={()=>go(2,t.announcement_id==='AdLZwbA'?'粗筛':'全库筛选',t.announcement_id==='A6bGlLA'?{region:'USA',gate:'mult'}:{route:'PPA'},'RA')}>基础匹配 {t.matched} 条候选</button> · {t.submitted} 条已交{t.regular_multiplier?' · '+t.regular_multiplier+'X 起':''}</>:t.underutilized_fields_required?'低使用率字段要求 · 待官方核实':t.requirement}</div><div className="between muted">截至 {t.end_date_as_announced}<button className="text" onClick={()=>taskForm(t.name)}>创建任务</button></div></div>)}<div className="between"><button className="text" style={{padding:0}} onClick={()=>modal('账户与额度')}>公告、赛事与额度 <ChevronRight size={14}/></button><button className="text" style={{padding:0}} onClick={()=>go(4)}>研究任务 ({tasks.length}) <ChevronRight size={14}/></button></div></section></div></div></>}
 {page===1&&<>
 <div className="grid" style={{marginTop:0}}><section><GeniusPanel genius={home.genius} compact syncing={syncingGenius} onRefresh={()=>manage('genius')}/><div style={{marginTop:6}}><button className="text" style={{padding:0}} onClick={()=>modal('Genius 与覆盖')}>完整 8 维指标与覆盖详情 <ChevronRight size={14}/></button></div></section>
 <section>{header('入选回测创建日期与资产覆盖',badge('最近 '+trend.length+' 天'))}<div className="big" style={{margin:'4px 0 8px'}}>{num(stats.total)} <span className="muted">条筛选结果 · 已覆盖 {home.cover?.used?.length??0} 数据集 / {inv.used_fields?.length??0} 字段 / {inv.used_operators?.length??0} 算子</span></div><Chart values={newest.map(d=>d.n)} labels={newest.map(d=>d.day)}/><div className="tools" style={{padding:'8px 0 0'}}><button onClick={()=>modal('数据集与字段目录')}><Database size={14}/>浏览 / 批量同步字段目录</button><button onClick={()=>modal('SA Selection 预检')}><FlaskConical size={14}/>SA Selection 预检</button></div></section></div>
 <section style={{marginTop:16}}><PyramidMatrix initial={home.pyramidMatrix} api={api} syncing={syncingGenius} onRefreshGenius={()=>manage('genius')}/></section></>}
 {(page===2||page===3)&&<section className="tablecard">{page===2&&<div className="groups">{([['RA','RA · Regular Alpha','RA / ATOM / PPA'],['SA','SA · Super Alpha','Own / Not Own · 人工提交']] as const).map(([key,title,desc])=><button data-variant={key} key={key} className={group===key?'active':''} onClick={()=>switchGroup(key)}><span><strong>{title}</strong><small>{desc}</small></span><b>{num(list.counts?.[key]??0)}</b></button>)}</div>}<div className="tabs">{(page===2?['全库筛选','候选池','粗筛','待终验','收藏','待复查','已停放','废弃区','已淘汰']:['已提交','PPA','已选','未选 PPA','退役带标签']).map(t=><button data-variant={t} key={t} className={t===tab?'active':''} onClick={()=>go(page,t,page===3?{sort:'submitted',order:'desc'}:{})}>{t}{t==='退役带标签'&&stats.retiredSelected>0&&<span className="pill danger-pill">{stats.retiredSelected}</span>}</button>)}</div>
  {page===2&&['全库筛选','粗筛'].includes(tab)&&<div className="row muted" style={{padding:'10px 18px',flexWrap:'wrap',gap:12}}>
    <span>全库 {num(stats.screen?.total??0)} 条 · {tab==='粗筛'?'历史和互相关通过，待首次查 PC（PPA 查 PPC）':'粗筛、待终验和历史终验记录 · 当前可审核的见候选池'}</span>
    <span title={stats.screen?.cursor}>增量按挖掘时间 · 已处理至 {date(stats.screen?.cursor)}</span>
    {stats.screen?.lastAt&&<span>上次{stats.screen.mode==='manual'?'手动':'增量'}粗筛 {date(stats.screen.lastAt)} · {num(stats.screen.processed)} 条</span>}
    <button onClick={()=>historyPage()}>粗筛记录</button>
    <button disabled={screenBusy} onClick={rescreen}>{screenBusy?'正在重新粗筛…':'手动重新粗筛'}</button>
    {tab==='粗筛'&&stats.screen?.reasons&&<span title="按路线、地区、Delay、中性化和研究机制分组，优先 Sharpe，再看 Fitness。互相关按同地区对齐日收益计算。">全部路线：机制代表 {num(stats.screen.families)} · 历史淘汰 {num(stats.screen.families-stats.screen.screened-stats.screen.pending-(stats.screen.reasons.correlated||0))} · 高相关 {num(stats.screen.reasons.correlated||0)} · 待核 {num(stats.screen.pending)} · 待首次查询 {num(stats.shortlist)}</span>}
    {tab==='粗筛'&&stats.autoPC&&<button className="text" onClick={()=>modal('设置')}>自动查 PC · {stats.autoPC.offline?'离线':!stats.autoPC.enabled?'已暂停':home.cooldown>Date.now()/1000?'冷却中':'已开启'} · 等待 {stats.autoPC.waiting} · 查询中 {stats.autoPC.running} · 今日完成 {stats.autoPC.done} · 今日待核 {stats.autoPC.unknown}</button>}
  </div>}
  {page===2&&tab==='废弃区'&&<p className="muted" style={{padding:'0 18px'}}>PC ≥ 0.7 或提交回执中 SC 失败且 ≥ 0.7 时自动移入废弃区，保留历史回执。人工淘汰的记录见「已淘汰」。</p>}
  {page===2&&tab==='待终验'&&<p className="muted" style={{padding:'0 18px'}}>待补本地筛查或相关性证据的候选。</p>}
  {page===2&&tab==='候选池'&&<div className="tools">
    <button className="blue" disabled={rechecking||stats.candidates===0} onClick={recheckPool}><RefreshCw size={15}/>{rechecking?'正在计算本地 SC…':'一键重验全部候选'} · {num(stats.candidates)}</button>
    <span className="muted">全池所有分页 · 含 RA、PPA 和两类 SA · 忽略当前筛选 · 自动补 PnL → 本地 SC 达标后查 PC，SC ≥ 0.7 废弃</span>
    {poolReport&&<span role="status">{poolReport}</span>}
  </div>}
 <div className="tools"><input placeholder="ID、表达式、备注"  value={filter.q||''} onChange={e=>edit('q',e.target.value)}/>{Object.entries(page===2&&group==='SA'?{route:['SA 子类型','SA','SA_OWN','SA_NOT_OWN'],region:['区域','USA','EUR','ASI','GLB','CHN','HKG','KOR','IND','AMR','TWN','JPN']}:{route:page===2?['RA 子类型','RA','ATOM','PPA','UNCLASSIFIED']:['类型','RA','ATOM','PPA','SA','UNCLASSIFIED'],grade:['评级','S','A','B','C'],region:['区域','USA','EUR','ASI','GLB','CHN','HKG','KOR','IND','AMR','TWN','JPN']}).map(([k,vs])=><select key={k} value={filter[k]||''} onChange={e=>edit(k,e.target.value)}>{vs.map((v,i)=><option key={v} value={i?v:''}>{v}</option>)}</select>)}{page===2?<>{group==='RA'&&<select value={filter.gate||''} onChange={e=>edit('gate',e.target.value)}>{gateOptions.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select>}<select value={filter.created||''} onChange={e=>edit('created',e.target.value)}>{createdOptions.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select>{group==='RA'&&<><button type="button" className={filter.unlit==='1'?'active':''} onClick={()=>edit('unlit',filter.unlit==='1'?'':'1')}>仅未点亮塔</button><select aria-label="RA 总分" value={filter.ra_band||''} onChange={e=>edit('ra_band',e.target.value)}><option value="">RA 总分 · 全部</option><option value="pass">达到验收线</option><option value="below">低分保留</option><option value="pending">评分待核</option></select><select value={filter.max_ops||''} onChange={e=>edit('max_ops',e.target.value)}><option value="">Genius 算子上限</option>{['4','5','6','7','8','10','12','16'].map(n=><option key={n} value={n}>≤ {n} 算子</option>)}</select></>}<select value={filter.max_pc||''} onChange={e=>edit('max_pc',e.target.value)}><option value="">PC 上限</option>{['0.5','0.55','0.65','0.7'].map(v=><option key={v} value={v}>PC ≤ {v}</option>)}</select><select value={filter.max_sc||''} onChange={e=>edit('max_sc',e.target.value)}><option value="">SC 上限</option>{['0.5','0.55','0.65','0.7'].map(v=><option key={v} value={v}>SC ≤ {v}</option>)}</select><select value={filter.min_sh||''} onChange={e=>edit('min_sh',e.target.value)}><option value="">Sharpe 下限</option>{['1.25','1.58','2.0','2.5'].map(v=><option key={v} value={v}>SH ≥ {v}</option>)}</select>{group==='SA'&&<button type="button" onClick={()=>modal('SA Selection 预检')}><FlaskConical size={14}/>Selection 预检</button>}</>:<><select value={filter.status||''} onChange={e=>edit('status',e.target.value)}>{statusOptions.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select><select value={filter.sub_days||''} onChange={e=>edit('sub_days',e.target.value)}>{subDaysOptions.map(([v,l])=><option key={v} value={v}>{l}</option>)}</select><input style={{width:130}} placeholder="按标签过滤" value={filter.tag||''} onChange={e=>edit('tag',e.target.value)}/></>}<select value={filter.sort||''} onChange={e=>setSort(e.target.value)}>{(page===2&&group==='SA'?sortOptions.filter(([v])=>!saHidden.has(v)):sortOptions).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select>{filter.sort&&<button title="切换升序 / 降序" onClick={()=>toggleSort(filter.sort)}>{(filter.order||sortDefaults[filter.sort])==='asc'?<><ArrowUp size={14}/>升序</>:<><ArrowDown size={14}/>降序</>}</button>}<button onClick={()=>modal('表格设置')}><PanelRight/>视图</button><select value="" onChange={e=>exportFile(e.target.value)}><option value="">导出</option>{['csv','xlsx','md'].map(z=><option key={z}>{z}</option>)}</select></div>
 <div className="tools"><span className="muted">{page===2?group+' · ':''}{num(list.total)} 条 · 已选 <b>{sel.length}</b>（支持 Shift 连选）</span>{!(page===2&&group==='SA')&&<span className="pyr-legend"><span className="pyr-tag lit">塔</span>已点亮 <span className="pyr-tag unlit">塔</span>未点亮</span>}{list.items.length>0&&<><button type="button" onClick={()=>B(Array.from(new Set([...sel,...list.items.slice(0,3).map((x:any)=>x.id)])))}>选前 3</button><button type="button" onClick={()=>B(Array.from(new Set([...sel,...list.items.slice(0,10).map((x:any)=>x.id)])))}>选前 10</button><button type="button" onClick={()=>{const curIds=list.items.map((x:any)=>x.id);const set=new Set(sel);B([...sel.filter(id=>!curIds.includes(id)),...curIds.filter((id:string)=>!set.has(id))])}}>反选本页</button></>}{sel.length>0&&<><button onClick={()=>compare(sel,true)}>横向比较</button><button onClick={()=>check(sel,'pnl')}>取 PnL</button><button onClick={()=>check(sel,'yearly')}>取年度统计</button>{page===2&&<><button title="按路线查询 RA 的 PC、PPA 的 PPC 或 SA 的 PC 和 SC" onClick={()=>check(sel,'pc')}>{group==='SA'?'查 PC / SC':'查 PC / PPC'}</button><button onClick={()=>check(sel)}>批量终验</button><button className="blue" onClick={()=>setBasket([...basket,...sel])}>加入篮子</button>{sel.some(id=>basket.includes(id))&&<button onClick={()=>setBasket(basket.filter((id:string)=>!sel.includes(id)))}>移出篮子</button>}</>}{page===2&&group==='RA'&&<details className="fold"><summary>更多操作</summary><select value="" onChange={e=>{if(e.target.value)batchPersonal({nominate:e.target.value})}}><option value="">批量归类路线</option><option value="RA">归类为 RA</option><option value="PPA">归类为 PPA</option></select></details>}{page===2&&tab!=='已淘汰'&&<><button className="danger" disabled={retiring} onClick={retireSelected}><Trash2 size={14}/>批量删除 ({sel.length})</button><button className="danger" disabled={retiring} onClick={retireGroups}><Trash2 size={14}/>整组删除</button></>}<button onClick={()=>B([])}>清空选择</button></>}</div>
 {table(list.items)}<div className="tools"><button aria-label="上一页" disabled={!pg} onClick={()=>G(pg-1)}><ChevronLeft/></button>{pg+1} / {Math.max(1,Math.ceil(list.total/40))}<button aria-label="下一页" disabled={(pg+1)*40>=list.total} onClick={()=>G(pg+1)}><ChevronRight/></button></div></section>}
 {page===3&&<section className="ppa-summary"><div className="between"><h3>Power Pool 专区概览</h3><a href="https://platform.worldquantbrain.com/competition/power-pool" target="_blank">官方 Power Pool 排行榜 <ExternalLink size={13}/></a></div><div className="values" style={{marginBottom:0}}><div>已选 PowerPoolSelected<strong>{num(stats.selected)} 条</strong></div><div>退役/非活跃仍带标签<strong className={stats.retiredSelected?'danger-text':''}>{num(stats.retiredSelected||0)} 条</strong></div><div>官方竞赛组合表现<strong>{fmt(home.board?.combinedPowerPoolAlphaPerformance)}</strong></div><div>口径与快照<strong>Genius 官方快照</strong><small>{date(home.geniusAt)}</small></div></div></section>}{page===4&&<RaPool api={api}/>}{page===4&&(()=>{const kw=(filter.q||'').toLowerCase(),matched=tasks.filter((t:any)=>JSON.stringify(t).toLowerCase().includes(kw)),extra=Array.from(new Set<string>(matched.map((t:any)=>normTaskState(t.state)).filter((s:string)=>Boolean(s)&&!taskStateGroups.some(([k])=>k===s)))).map((s:string)=>[s,states[s]||s] as [string,string]),opts=[...taskStateGroups,...extra],cur=filter.state||'',shown=cur?matched.filter((t:any)=>normTaskState(t.state)===cur):matched,shownIds=shown.map((t:any)=>t.id),allChecked=shownIds.length>0&&shownIds.every((id:string)=>selTasks.includes(id));return <section><div className="between"><h3>Hub 任务及项目镜像 · {shown.length===tasks.length?tasks.length:shown.length+' / '+tasks.length}</h3><div className="row">{home.hiddenMirrors>0&&<details className="fold"><summary>更多操作</summary><button className="text" onClick={()=>post('task',{action:'restore_mirrors',actor:'本人'})}>恢复已隐藏镜像 ({home.hiddenMirrors})</button></details>}<input placeholder="查找任务或负责人" value={filter.q||''} onChange={e=>edit('q',e.target.value)}/></div></div>
 <div className="tabs task-tabs">{opts.map(([k,label])=>{const cnt=k?matched.filter((t:any)=>normTaskState(t.state)===k).length:matched.length;return <button data-variant={k} key={k||'ALL'} className={cur===k?'active':''} onClick={()=>edit('state',k)}>{label} <span className="pill">{cnt}</span></button>})}</div>
 <div className="tools" style={{padding:'8px 0 10px',borderBottom:'1px solid var(--line)'}}><label style={{padding:0,display:'inline-flex',alignItems:'center',gap:6,cursor:'pointer'}}><input type="checkbox" checked={allChecked} onChange={e=>BT(e.target.checked?Array.from(new Set([...selTasks,...shownIds])):selTasks.filter(id=>!shownIds.includes(id)))}/>全选当前 ({shown.length})</label><button type="button" onClick={()=>{const set=new Set(selTasks);BT([...selTasks.filter(id=>!shownIds.includes(id)),...shownIds.filter((id:string)=>!set.has(id))])}}>反选</button><span className="muted">已选 <b>{selTasks.length}</b> 条（支持 Shift 连选）</span>{selTasks.length>0&&<><details className="fold"><summary>更多操作</summary><button type="button" onClick={()=>batchTasks('claim')}>批量认领</button><button type="button" onClick={()=>batchTasks('finish')}>批量标记完成</button></details><button type="button" className="danger" onClick={()=>batchTasks('delete')}><Trash2 size={14}/>批量删除 / 隐藏镜像</button><button type="button" onClick={()=>BT([])}>清空选择</button></>}</div>
 <div className="task-scroll">{shown.map((t:any)=><div className={'task'+(selTasks.includes(t.id)?' row-selected':'')} key={t.id} onClick={()=>open('任务详情','task/'+encodeURIComponent(t.id))}><div className="row"><span onClick={e=>{e.stopPropagation();togglePick(BT,'task',t.id,shownIds,e.shiftKey)}}><input type="checkbox" checked={selTasks.includes(t.id)} onChange={()=>{}}/></span><div>{badge(states[t.state]||t.state)} <strong>{t.title}</strong><p>{t.qualified!=null&&<b>{t.state==='DONE'&&t.historical!=null?'历史验收 '+t.historical+' · 当前达标':'达标'} {t.qualified}/{t.target} · </b>}{t.owner||'未认领'} · {t.mirror?'项目镜像':'Hub'} · {date(t.updated)}</p></div></div><div className="row" onClick={e=>e.stopPropagation()}><button className="icon danger" title={t.mirror?'从列表移除镜像':'删除任务'} onClick={()=>delTask(t)}><Trash2 size={15}/></button><ChevronRight onClick={()=>open('任务详情','task/'+encodeURIComponent(t.id))}/></div></div>)}{!shown.length&&<div className="empty">{tasks.length?'当前筛选条件下暂无研究任务':'暂无研究任务'}{cur&&<div style={{marginTop:10}}><button onClick={()=>edit('state','')}>查看全部状态</button></div>}</div>}</div></section>})()}
 {page===5&&<>
 <section className="between basket-bar"><div><h3>待提交队列 · {home.basket.length} 条</h3>
 <label><input type="checkbox" checked={aiOn} onChange={e=>setAiOn(e.target.checked)}/> 提前生成本地草稿 · Kimi K3.2 Flash</label>
 <p className="muted">确认提交后，Hub 会自动补齐 PPA / SA 资料并写入 BRAIN，回读成功后提交。可选提前生成草稿。</p><span className="muted">支持勾选多选、Shift 连选、拖动排序；点击“提交”预览并确认单条提交。</span></div><div className="row">{basket.length>0&&<><button className="blue" onClick={()=>open('一键提交','operator/batch/preview',{basket,ids:selBasket.length?basket.filter(id=>selBasket.includes(id)):basket})}>一键提交{selBasket.length?'所选 ('+selBasket.length+')':'整篮'}</button><button onClick={()=>compare(basket,true)}>比较全部</button><button disabled={rechecking} title="自动补 PnL，本地 SC ≥ 0.7 废弃，达标后按需补查 PC" onClick={()=>recheckBasket(basket)}>{rechecking?'正在计算 SC…':'一键全部重验'}</button></>}<button onClick={()=>manage('live')}>同步 BRAIN 已提交池</button><button className="blue" onClick={()=>go(2,'候选池')}><Plus size={15}/>从候选池添加</button></div></section>
 {home.basket.length>0&&<section className="tools" style={{marginTop:12,padding:'10px 16px'}}><label style={{padding:0,display:'inline-flex',alignItems:'center',gap:6,cursor:'pointer'}}><input type="checkbox" checked={basket.length>0&&basket.every((id:string)=>selBasket.includes(id))} onChange={e=>BB(e.target.checked?basket.slice():[])}/>全选 ({basket.length})</label><button type="button" onClick={()=>BB(home.basket.filter((r:any)=>r.readiness?.ok).map((r:any)=>r.id))}>选可提交</button><button type="button" onClick={()=>BB(home.basket.filter((r:any)=>r.readiness?.blockers?.length).map((r:any)=>r.id))}>选阻断</button>{basketCmp?.mis&&<button type="button" onClick={()=>BB(basket.filter((id:string)=>!basketCmp.mis.selected.includes(id)))}>选非 MIS 冲突项</button>}<span className="muted">已选 <b>{selBasket.length}</b></span>{selBasket.length>0&&<><button onClick={()=>compare(selBasket,true)}>比较所选</button><button disabled={rechecking} onClick={()=>recheckBasket(selBasket)}>重验所选</button><button onClick={()=>check(selBasket,'pnl')}>取 PnL</button><button onClick={()=>check(selBasket,'yearly')}>取年度统计</button><button onClick={()=>moveBasketSelected(true)}>移至顶部</button><button onClick={()=>moveBasketSelected(false)}>移至底部</button><button className="danger" onClick={()=>{setBasket(basket.filter((id:string)=>!selBasket.includes(id)));BB([])}}>批量移出</button><button onClick={()=>BB([])}>清空</button></>}</section>}
 <div className="grid"><div className="stack">{!home.basket.length?<section className="empty"><p>提交篮子为空</p><button className="blue" onClick={()=>go(2,'候选池',{},'RA')}>从候选池添加</button></section>:home.basket.map((r:any,i:number)=>{const rd=r.readiness,inPair=topCorrFor(r.id,basketCmp?.pairs),extPair=topCorrFor(r.id,basketCmp?.external),misPicked=basketCmp?.mis?.selected?.includes(r.id);return <section key={r.id} className={'basket-item'+(dragIdx===i?' dragging':'')+(selBasket.includes(r.id)?' card-selected':'')} draggable onDragStart={()=>DI(i)} onDragEnd={()=>DI(-1)} onDragOver={e=>e.preventDefault()} onDrop={()=>{if(dragIdx>=0&&dragIdx!==i){let v=basket.slice();let [mv]=v.splice(dragIdx,1);v.splice(i,0,mv);setBasket(v)}DI(-1)}}><div className="between basket-head"><div className="row"><span onClick={e=>{e.stopPropagation();togglePick(BB,'basket',r.id,basket,e.shiftKey)}}><input type="checkbox" checked={selBasket.includes(r.id)} onChange={()=>{}}/></span><span className="drag-handle" title="拖动调整提交顺序"><GripVertical size={15}/></span><span className="pill">#{i+1}</span><button className="text mono-btn" onClick={()=>detail(r.id)}>{r.id}</button>{!isSA(r)&&badge(r.grade,'grade '+r.grade)}{r.mult!=null&&show(r.mult,'mult')}{rd?.pure_ppa&&<span className="badge danger-badge">纯 PPA</span>}{rd?.alerts?.some((al:any)=>al.code==='ZERO_PYRAMID')&&<span className="badge warn-badge">0 塔</span>}{misPicked&&<span className="badge A">MIS 推荐</span>}{badge(rd?.ok?(rd?.materials?.length?'待补资料':'可提交'):'阻断 '+(rd?.blockers?.length||0),rd?.ok?'A':'warn-badge')}<span className="muted">{r.region} · {r.route}{r.settings?.universe?' · '+r.settings.universe:''}</span></div><div className="row"><button disabled={!i} title="上移" onClick={()=>{let v=basket.slice();v.splice(i,1);v.splice(i-1,0,r.id);setBasket(v)}}>↑</button><button disabled={i===home.basket.length-1} title="下移" onClick={()=>{let v=basket.slice();v.splice(i,1);v.splice(i+1,0,r.id);setBasket(v)}}>↓</button><button className="danger" onClick={()=>add(r.id)}>移出</button>{['RA','PPA','SA_OWN','SA_NOT_OWN'].includes(r.route)&&<button className="blue" onClick={()=>previewOperate(r.id,'submit')}>提交</button>}</div></div>
 {rd?.cachedPC&&<div className="muted">SA PC 缓存 · {fmt(rd.cachedPC.value,4)} · {date(rd.cachedPC.at)} · 有效期 30 天</div>}
 <div className="values basket-values">{(isSA(r)?['sh','fit','turn','dd','sc','pc']:['sh','fit','turn','dd','sc','pc','ppc','vf']).map(k=><div key={k}>{fields[k]||'VF'}<strong>{show(r[k],k)}</strong></div>)}</div>
 <div className="between muted"><span>创建时间 {date(r.created)} · {rd?.evidence?.sc?'指标、SC、PC 已达标':('历史检查 '+(r.verdicts?.platform||'待核'))}</span><a href={link(r.id)} target="_blank">在 BRAIN 打开 <ExternalLink size={13}/></a></div>
 {r.basketSC&&<div className="muted">本地 SC 估算 · {r.basketSC.matched?<strong className={r.basketSC.value>=0.7?'badge danger-badge':''}>{fmt(r.basketSC.value,4)} · {r.basketSC.other} · {r.basketSC.days} 天</strong>:r.basketSC.missingCount?'自动补取 PnL':'缺少可比 PnL'}　同地区覆盖 {r.basketSC.matched}/{r.basketSC.total} · {date(r.basketSC.at)}</div>}
 {(inPair||extPair)&&<div className="row corr-bar">{inPair&&<span className={'badge'+(Math.abs(inPair.val)>=cmpOpts.threshold?' danger-badge':Math.abs(inPair.val)>=0.5?' warn-badge':'')}>篮内最相关 {inPair.other} · {inPair.val} ({inPair.days}d)</span>}{extPair&&<span className={'badge'+(Math.abs(extPair.val)>=cmpOpts.threshold?' danger-badge':Math.abs(extPair.val)>=0.5?' warn-badge':'')}>已提交池最相关 {extPair.other} · {extPair.val} ({extPair.days}d)</span>}</div>}
 {rd?.alerts?.length>0&&<div className={'alert-box '+(rd.alerts.some((al:any)=>al.level==='danger')?'danger-box':'warn-box')}><strong>提交防坑提醒（{rd.alerts.length}）</strong>{rd.alerts.map((al:any,idx:number)=><div key={al.code||idx}>• <b>{al.name}</b>：{al.message}</div>)}</div>}
 {['PPA','SA_OWN','SA_NOT_OWN'].includes(r.route)&&<div className="tools"><button disabled={aiStatus[r.id]==='生成中…'} onClick={()=>modal('描述草稿',{id:r.id})}>手动编辑描述</button><span>{aiStatus[r.id]}</span></div>}
 {rd?.materials?.length>0&&<div className="alert-box warn-box"><strong>待补资料</strong>{rd.materials.map((m:string)=><div key={m}>• {m}</div>)}</div>}
 {rd?.blockers?.length>0&&<div className="alert-box danger-box"><strong>提交阻断（{rd.blockers.length}）</strong>{rd.blockers.map((b:any)=><div key={b.ref||b.message}>• {b.message} {b.ref&&<button onClick={()=>post('operator',{action:'verify',ref:b.ref})}>只读核对</button>}</div>)}</div>}
 {rd?.warnings?.length>0&&<div className="alert-box warn-box"><strong>质量提醒（{rd.warnings.length}）</strong>{rd.warnings.slice(0,3).map((w:any,idx:number)=><div key={idx}>• {w.name}：{w.message}</div>)}</div>}
 {r.mult_info&&<div className="theme" style={{marginBottom:0}}>平台倍率 {fmt(r.mult)}× · {multTip(r.mult_info)}</div>}</section>})}</div>
 <div className="stack basket-side">{basket.length>0&&<section><div className="between"><h4>篮子互相关、MIS 与新增覆盖</h4><button className="text" onClick={()=>R(v=>v+1)}><RefreshCw size={13}/>刷新</button></div>{basketCmpBusy&&!basketCmp?<p>正在计算互相关、MIS 组合与覆盖差集…</p>:basketCmp?<><MisPanel mis={basketCmp.mis} threshold={cmpOpts.threshold} sameRegion={cmpOpts.same_region} windowYears={cmpOpts.window_years} onOptionsChange={updateCmpOpts} onApplyOrder={applyMisOrder}/><h4>篮内互相关（{cmpOpts.window_years===4?'近 4 年':'全历史'}）</h4>{basketCmp.pairs?.length?basketCmp.pairs.slice(0,8).map((p:any)=><p key={p[0]+p[1]} className={Math.abs(p[2])>=cmpOpts.threshold?'danger-text':''}>{p[0]} × {p[1]}　<b>{p[2]}</b> · {p[3]} 天</p>):<p>可比序列不足或无冲突</p>}{!!basketCmp.missing?.length&&<button onClick={()=>check(basketCmp.missing,'pnl')}>获取缺失 PnL · {basketCmp.missing.length}</button>}{!!basketCmp.external?.length&&<><h4>与已提交池最相关（{cmpOpts.same_region?'同区域 SC 口径':'跨区域'}）</h4>{basketCmp.external.slice(0,6).map((p:any)=><p key={p[0]+p[1]} className={Math.abs(p[2])>=cmpOpts.threshold?'danger-text':''}>{p[0]} × {p[1]}　<b>{p[2]}</b> · {p[3]} 天</p>)}</>}{basketCmp.gaps>0&&<p>已提交池缺 PnL {basketCmp.gaps} 条 <button className="text" onClick={()=>check(basketCmp.missing_pool.slice(0,50),'pnl')}>补取 {Math.min(50,basketCmp.gaps)} 条</button></p>}<Contributions data={basketCmp.contribution} ids={basket} manage={manage}/></>:<p>暂无比较结果</p>}</section>}<section><Journal api={api} post={post}/></section></div></div></>}
 </article></main>
 {drawer&&<div className="mask" onClick={()=>D(null)}><div className="drawer" onClick={e=>e.stopPropagation()}>{header(kind,<button aria-label="关闭弹窗" className="icon" onClick={()=>D(null)}><X/></button>)}
 {kind==='读取中'&&<p>正在读取数据。首次计算与已提交池的互相关需要加载本地 PnL，后续只更新变动项。</p>}
 {kind==='Alpha 详情'&&a&&(()=>{const sa=isSA(a);return <>
 <div className="between"><h2>{a.id} {!sa&&badge(a.grade,'grade '+a.grade)}</h2><a href={link(a.id)} target="_blank">在 BRAIN 打开 ↗</a></div><p>{a.route} · {a.region}{a.settings.universe?' · '+a.settings.universe:''}{a.settings.neutralization?' · '+a.settings.neutralization:''}</p>
 {a.role&&<p>台账角色 · {a.role==='ALTERNATIVE'?'同族备选':'主选'}</p>}
 {a.peers>1&&<p>同族共 {num(a.peers)} 条 · 代表 {a.representative}</p>}
 {a.stage==='WAIT_CHECK'&&<p>相关性达标，待官方终验</p>}
 {a.stage==='COARSE_SCREEN'&&a.screenAudit&&<p>活跃年份 {a.screenAudit.activeYears}/{a.screenAudit.years} · 有效交易日 {num(a.screenAudit.days)} · {a.screenAudit.compared?'已比较 '+a.screenAudit.compared+' 条，最大绝对相关 '+Number(a.screenAudit.maxAbs).toFixed(3):'本组首选'}</p>}
 {a.stage==='COARSE_SCREEN'&&<p>粗筛 · {a.route} 指标及历史核验通过，待查 {a.route==='PPA'?'PPC':'PC'}</p>}
 {a.basketSC&&<p>本地 SC 估算 · {a.basketSC.matched?<strong>{fmt(a.basketSC.value,4)} · {a.basketSC.other} · {a.basketSC.days} 天</strong>:'缺少可比 PnL'}　同地区覆盖 {a.basketSC.matched}/{a.basketSC.total} · {date(a.basketSC.at)}</p>}
 {a.rejection&&<p><strong>提交被拒 · {date(a.rejection.at)}</strong>　{a.rejection.reason}，已移入废弃区</p>}
 {a.pc!=null&&a.route!=='PPA'&&<p>PC · {fmt(a.pc,4)} {a.pcAt&&date(a.pcAt)}　{a.stage==='PC_DISCARDED'?'PC ≥ 0.7，已移入废弃区':a.pcGrade?'更新评级 '+a.pcGrade+(a.vf?' · '+a.vf:''):''}{a.originalGrade&&a.originalGrade!==a.pcGrade?'　原评级 '+a.originalGrade:''}</p>}<pre>{a.code||a.summary||'暂无表达式'}</pre><div className="tools"><button onClick={()=>navigator.clipboard.writeText(a.code||a.id).then(()=>N('已复制'))}><Copy/>复制</button><button onClick={()=>check([a.id],'pnl')}>获取 PnL</button><button onClick={()=>check([a.id],'yearly')}>获取年度统计</button>{!a.submitted&&<><button onClick={()=>modal('描述草稿',{id:a.id})}>草拟描述</button>{a.route==='RA'&&<button onClick={()=>check([a.id],'pc')}>只查 PC</button>}<button onClick={()=>check([a.id])}>终验</button>{(sa||a.route==='PPA')&&<button onClick={()=>check([a.id],'check',true)}>补资料后重验</button>}{a.stage!=='PC_DISCARDED'&&a.stage!=='SC_DISCARDED'&&<button className="blue" onClick={()=>add(a.id)}>{basket.includes(a.id)?'移出篮子':'加入篮子'}</button>}</>}</div>
 {a.route==='RA'&&<p>{raSummary(a)}</p>}<div className="values">{(sa?['sh','fit','dd','turn','ret','pc','sc']:['sh','fit','dd','turn','ret','pc','ppc','sc','ops']).map(k=><div key={k}>{fields[k]}<strong>{show(a[k],k)}</strong></div>)}</div>
 {!sa&&(a.gate_pass===1&&a.mult!=null?<div className="theme"><strong>平台倍率 {fmt(a.mult)}×</strong> <span className="muted">（{multSrc[a.mult_info?.source]||'本地计算'} · 最终以最新官方 /check 为准）</span><div className="muted" style={{marginTop:4}}>{multTip(a.mult_info)}</div></div>:<p className="muted">{a.gate_pass===0?'未通过平台指标门槛，暂不计算平台倍率':'平台指标门槛待核'}</p>)}
 <p>创建时间 · {date(a.created)}　最近检查 · {date(a.observed)}{a.passedAt&&<>　官方通过 · {date(a.passedAt)}　可提交</>}{a.ready&&a.verdicts?.platform==='FAIL'&&<strong>　最近终验失败，提交前请核对失败项</strong>}</p>
 <div className="row">{Object.entries(a.verdicts).map(([k,v])=><span key={k}>{badge(k+' · '+v)}</span>)}{!sa&&badge('VF · '+(a.vf||'待核'))}</div>
 <PnlHealthBadge health={x.pnlHealth}/>
 {x.pnl.length>0&&<><h4>累计 PnL</h4><Chart values={x.pnl.map(r=>r[1])} labels={x.pnl.map(r=>r[0])}/></>}
 <Annual pnl={x.pnl} yearly={x.yearly} onFetchYearly={()=>check([a.id],'yearly')}/>{!sa&&<Contributions data={x.contribution} ids={[a.id]} manage={manage}/>}
 {!sa&&a.submitted&&a.eligible===1&&a.assetStatus==='ACTIVE'&&<button className="blue" onClick={()=>previewOperate(a.id,a.selected?'remove':'add')}>{a.selected?'移除':'添加'} PowerPoolSelected · 预览并确认</button>}
 {a.submitted&&<p>{a.assetStatus}{!sa&&(' · '+(a.selected?'已选 PowerPoolSelected':'未选 PowerPoolSelected'))} · <a target="_blank" href={link(a.id)}>前往平台查看 ↗</a></p>}
 <div className="tools"><button onClick={()=>compare([a.id],true)}>与已提交池比较</button><button onClick={()=>taskForm('优化 '+a.id+' · '+(a.region||'待核'))}>创建优化任务</button></div>{!a.submitted&&a.stage==null&&a.route==='UNCLASSIFIED'&&<details className="fold"><summary>更多操作</summary><form onSubmit={e=>{e.preventDefault();post('personal',{id:a.id,nominate:new FormData(e.currentTarget).get('route')}).then(()=>D(null))}}><h4>手动加入研究池</h4><select name="route" required><option value="">核实后选择路线</option><option>RA</option><option>PPA</option></select><button>加入研究池</button></form></details>}
 {Object.entries({'模拟设置':a.settings,'研究来源':x.sources,'判断与争议':x.opinions,'最新终验':x.decision,'查询记录':x.checks,'平台资产':x.asset}).map(([k,v])=><details key={k}><summary>{k}</summary><pre>{JSON.stringify(v,null,2)}</pre></details>)}</>})()}
 {kind==='粗筛记录'&&x&&<>
 <form className="tools" onSubmit={e=>{e.preventDefault();historyPage(String(new FormData(e.currentTarget).get('q')||'').trim())}}>
 <input name="q" placeholder="完整 Alpha ID" defaultValue={x.q}/><button>查询记录</button><button type="button" onClick={()=>historyPage()}>最近记录</button></form>
 <p className="muted">历史基线显示迁移时间。首次与最近粗筛时间从启用增量记录起统计。</p>
 {!x.rows.length&&<p>暂无匹配记录</p>}
 {x.rows.slice(0,100).map(r=><div key={r.seq} className="task"><div><strong>{r.id}</strong> · {screenReasons[r.reason]||r.reason} {r.against&&' · 对照 '+r.against}
 <div className="muted">挖掘 {date(r.created)} · {r.mode==='baseline'?'历史基线':r.mode==='retire'?'人工操作':r.mode==='manual'?'手动':'增量'} {date(r.at)}</div>
 {r.first_at&&<div className="muted">首次 {date(r.first_at)} · 最近 {date(r.last_at)}</div>}</div></div>)}
 {x.rows.length>100&&<button onClick={()=>historyPage(x.q,x.rows[99].seq)}>更早记录</button>}
 </>}
 {kind==='组合比较'&&<>{table(x.items,true)}{x.items.map(a=><p key={a.id}>{a.id}{isSA(a)?' · SC '+fmt(a.sc)+' · PC '+fmt(a.pc,4):' · VF '+(a.vf||'待核')+' · SC '+fmt(a.sc)+' · PPC '+fmt(a.ppc)} · {date(a.observed)}</p>)}<MisPanel mis={x.mis} threshold={x.threshold??cmpOpts.threshold} sameRegion={x.same_region??cmpOpts.same_region} windowYears={x.window_years??cmpOpts.window_years} onOptionsChange={(patch:any)=>{const next={...cmpOpts,...patch};CO(next);compare(x.items.map((it:any)=>it.id),x.gaps!=null,next)}}/><h4>本地日收益相关 · {x.window_years===4?'近 4 年窗口':'全历史'}（绝对值排序）</h4>{x.pairs.map(p=><p key={p[0]+p[1]} className={Math.abs(p[2])>=(x.threshold??0.7)?'danger-text':''}>{p[0]} × {p[1]}　{p[2]} · {p[3]} 天</p>)}{!x.pairs.length&&<p>可比序列不足</p>}{!!x.missing.length&&<button onClick={()=>check(x.missing,'pnl')}>获取缺失 PnL · {x.missing.length}</button>}{!!x.external?.length&&<><h4>与已提交资产最相关的项目（{x.same_region?'同区域 SC 口径':'跨区域'}）</h4>{x.external.map(p=><p key={p[0]+p[1]} className={Math.abs(p[2])>=(x.threshold??0.7)?'danger-text':''}>{p[0]} × {p[1]}　{p[2]} · {p[3]} 天</p>)}</>}{x.gaps!=null&&<p>已提交池缺失 PnL：{x.gaps} · {date(x.poolAt)} {x.gaps>0&&<button onClick={()=>check(x.missing_pool.slice(0,50),'pnl')}>补取 {Math.min(50,x.gaps)} 条</button>}</p>}{x.items.some((a:any)=>!isSA(a))&&<Contributions data={x.contribution} ids={x.items.filter((a:any)=>!isSA(a)).map((a:any)=>a.id)} manage={manage}/>}</>}
 {kind==='Genius 与覆盖'&&<><GeniusPanel genius={home.genius} syncing={syncingGenius} onRefresh={()=>manage('genius')}/><details><summary>已识别数据集 · {home.cover.used.length}</summary><pre>{home.cover.used.join(' · ')}</pre></details><h4>{inv.quarter} · {date(inv.observed_at)}</h4>{['used_fields','used_operators'].map(k=><details key={k}><summary>{k} · {inv[k]?.length}</summary><pre>{inv[k]?.join(' · ')}</pre></details>)}</>}
 {kind==='表格设置'&&<><p>拖动表头改变列顺序。设置保存在当前浏览器。{page===2&&group==='SA'&&'（当前 SA 视图已自动隐藏不适用的 RA/PPA 列）'}</p>{Object.entries(fields).filter(([k])=>!(page===2&&group==='SA'&&saHidden.has(k))).map(([k,v]:any)=><label key={k}><input type="checkbox" disabled={k==='id'} checked={cols.includes(k)} onChange={()=>{let c=cols.includes(k)?cols.filter(t=>t!==k):[...cols,k];C(c);localStorage.cols=JSON.stringify(c)}}/>{v}</label>)}<div className="tools"><button onClick={()=>{localStorage.saved=JSON.stringify({tab,page,group,filter,cols});N('视图已保存')}}>保存当前视图</button><button onClick={()=>{if(localStorage.saved){let z=JSON.parse(localStorage.saved);C(z.cols);go(z.page,z.tab,z.filter,z.group||'RA')}}}>恢复视图</button></div></>}
 {kind==='描述草稿'&&x&&<><div className="between"><h3>{x.id}</h3><a href={link(x.id)} target="_blank">在 BRAIN 打开并粘贴 ↗</a></div><DescriptionDrafter alphaId={x.id} api={api} notify={N} done={()=>{void refresh();void previewOperate(x.id,'submit')}}/><div className="tools" style={{padding:'12px 0 0'}}><button onClick={()=>previewOperate(x.id,'submit')}>已补齐，继续提交预览</button></div></>}
 {kind==='数据集与字段目录'&&<CatalogBrowser api={api} manage={manage} syncing={syncingCatalog}/>}
 {kind==='SA Selection 预检'&&<SaSelectionTool api={api}/>}
 {kind==='查询队列'&&<><details className="fold"><summary>高级设置 · 查询门槛</summary><PcThresholds limits={stats.autoPC?.thresholds} manage={manage}/></details><p>今日查询队列 · 等待 {home.pending} 项（快通道 {home.queueSummary?.fast??0} · 慢通道 {home.queueSummary?.slow??0}）· 快慢通道隔离并发，完成后重开详情查看</p>{home.jobs.map(j=>{const isFast=['details','pnl','yearly'].includes(j.kind);return <div className="between" key={j.id+j.kind}><p><span className={'badge '+(isFast?'A':'B')}>{isFast?'快通道':'慢通道'}</span> {j.id} · {j.kind} · {states[j.state]||j.state} · {j.tries} 次 {j.reason}</p>{j.state==='UNKNOWN'&&<button onClick={()=>check([j.id],['pc','pnl','yearly'].includes(j.kind)?j.kind:'check')}>补查缺项</button>}</div>})}</>}
 {kind==='账户与额度'&&<><Capacity home={home} manage={manage} details/><p>PC 查询冷却：{home.cooldown*1000>Date.now()?date(home.cooldown*1000):'未观测到限流'}</p><p><a href="https://platform.worldquantbrain.com/competition/power-pool" target="_blank">Power Pool 排行榜 ↗</a></p><p><a href="https://platform.worldquantbrain.com/" target="_blank">BRAIN 公告与账户 ↗</a></p><h4>平台日 {home.quota.day} · 本地批次状态</h4><pre>{JSON.stringify(home.quota.states,null,2)}</pre><h4>个人赛事排名 · {date(home.info.at)}</h4>{home.info.competitions?.map(c=><p key={c.name}>{c.name}　{c.rank?'#'+c.rank:'待核'}</p>)}<h4>主题条件与推荐数据集</h4>{home.themes.map(t=><details key={t.name}><summary>{t.name}</summary><pre>{JSON.stringify(t,null,2)}</pre></details>)}<h4>官方公告</h4>{home.info.news?.map(n=><details key={n.id}><summary>{n.title}</summary><p>{date(n.date)} · {n.text}</p></details>)}</>}
 {kind==='一键提交'&&x&&<BasketSubmit key={x.confirmation} data={x} close={()=>D(null)} update={()=>{BB([]);R(v=>v+1);void refresh()}}/>}
 {kind==='操作预览'&&x&&<>
 <div className="between"><h2>{x.id}</h2>{badge(opNames[x.action]||x.action,x.can_proceed?'A':'danger-badge')}</div>
 <p>账户：{x.account} · 路线：{x.route} · 区域：{x.region}{x.settings?.universe?' · '+x.settings.universe:''}</p>
 {x.mult!=null&&<div className="theme"><strong>平台倍率 {fmt(x.mult)}×</strong><div className="muted">{multTip(x.mult_info)}</div></div>}
 {x.action==='submit'?<p>{x.localSignal?(x.localSignal.pc!=null?'PC '+x.localSignal.pc:'PPC '+x.localSignal.ppc):'历史筛查记录'} · {x.can_proceed?'可提交':'待处理'}</p>:<p>标签：{x.old_tags.join('、')} → {x.new_tags.join('、')}</p>}
 {x.action==='submit'&&x.can_proceed&&['PPA','SA_OWN','SA_NOT_OWN'].includes(x.route)&&<p className="muted">确认后保留已有合格资料，缺少的内容使用匹配的草稿或由 AI 生成，写入 BRAIN 并回读后自动提交。</p>}
 {x.blockers?.length>0&&<div className="alert-box danger-box"><strong>需要处理</strong>{x.blockers.map((b:any)=><div key={b.ref||b.message} className="between" style={{marginTop:6}}><span>• {b.message}</span>{b.ref&&<button onClick={()=>post('operator',{action:'verify',ref:b.ref}).then(()=>D(null))}>只读核对</button>}{b.fix==='details'&&<button onClick={()=>previewOperate(x.id,'submit')}>刷新资料</button>}{b.fix==='check'&&<button onClick={()=>check([x.id]).then(()=>previewOperate(x.id,x.action))}>立即复核</button>}{b.fix==='sync'&&<button onClick={()=>manage('live')}>同步资产</button>}{b.fix==='queue'&&<button onClick={()=>modal('查询队列')}>看队列</button>}</div>)}</div>}
 {x.alerts?.length>0&&<div className={'alert-box '+(x.alerts.some((al:any)=>al.level==='danger')?'danger-box':'warn-box')}><strong>提交防坑提醒（请确认）</strong>{x.alerts.map((al:any,idx:number)=><div key={al.code||idx} style={{marginTop:4}}>• <b>{al.name}</b>：{al.message}</div>)}</div>}
 {x.action==='submit'&&<details><summary>额度与研究评级（参考）</summary><p>额度 {x.remaining??'待核'} · 项目 {x.verdicts?.project||'待核'} · 稳健性 {x.verdicts?.robustness||'待核'}</p>
 {x.warnings?.length>0&&<div className="alert-box warn-box"><strong>研究提醒（供参考）</strong>{x.warnings.map((w:any,idx:number)=><div key={idx}>• {w.name}：{w.message}</div>)}</div>}
 </details>}
 {x.code&&<details><summary>表达式与设置摘要</summary><pre>{x.code}</pre></details>}
 {x.cooling&&<div className="alert-box warn-box">{x.cooling}</div>}
 {x.action==='submit'&&x.can_proceed&&!x.cooling&&<p>确认后将向 BRAIN 正式提交 <strong>{x.id}</strong>，仅提交该 ID 在平台上的当前版本。</p>}
 <div className="tools">{x.action==='submit'?<><button onClick={()=>D(null)}>取消</button>{x.cooling?<button onClick={()=>previewOperate(x.id,x.action)}>重新准备提交</button>:<button className="blue" disabled={!x.can_proceed||!x.confirmation} onClick={()=>operate(x)}>确认提交</button>}</>:<button className="blue" disabled={!x.can_proceed} onClick={()=>operate(x)}>发起 Windows 本机确认</button>}<a href={link(x.id)} target="_blank"><button type="button">在 BRAIN 手工操作 <ExternalLink size={13}/></button></a><button onClick={()=>manage('live')}>手工后只读对账</button></div></>}
 {kind==='正在核对提交信息'&&<p>正在核对账户与 Alpha 状态，请勿重复提交。</p>}
 {kind==='提交记录'&&<><p>{drawer.message}</p><Journal api={api} post={post}/></>}
 {kind==='人工操作'&&<><p>请在本机 Windows 确认框核对账户、目标及变更。取消或超时后可重新准备。</p><Journal api={api} post={post}/></>}
 {kind==='本地使用统计'&&<UsagePanel api={api}/>}
 {kind==='设置'&&<><button onClick={()=>modal('本地使用统计')}>本地使用统计</button><h4>平台同步频率</h4><select value={home.refreshInterval||0} onChange={e=>manage('interval',{minutes:+e.target.value})}>{[0,15,30,60,120].map(m=><option key={m} value={m}>{m?m+' 分钟':'手动同步'}</option>)}</select>
 <ProgressPanel home={home} manage={manage}/><h4>已接入目录</h4>{home.sources.map(z=><pre key={z.path}>{z.path}</pre>)}<p>本轮文件：{home.scan?.join(' / ')}（已处理 / 总数 / 错误）</p>
 <details className="fold"><summary>更多操作</summary><form onSubmit={e=>{e.preventDefault();manage('source',{path:new FormData(e.currentTarget).get('path')})}}><input name="path" required placeholder="项目绝对路径"/><button>添加来源</button></form></details>
 <details className="fold"><summary>高级设置 · 自动查询与复核</summary><h4>自动查询</h4>
 <div className="between"><strong>粗筛通过后自动查 PC</strong><button onClick={()=>manage('autoPC',{enabled:!stats.autoPC?.enabled})}>{stats.autoPC?.enabled?'暂停自动查询':'开启自动查询'}</button></div>
 <PcThresholds limits={stats.autoPC?.thresholds} manage={manage}/>
 <p className="muted">RA 查 ProdCorr，SA 分别查询 PC 和 SC，描述在提交前补齐，PPA 独立查询 PPC，描述仅在提交前核对。手动任务优先，接口冷却结束后自动继续。暂停后完成已排队任务。</p><form onSubmit={e=>{e.preventDefault();manage('budget',{value:new FormData(e.currentTarget).get('n')})}}>每日 S / A 级自动复核上限（0 关闭）<div className="row"><input name="n" type="number" min="0" max="200" defaultValue={home.autoBudget||0}/><button>保存</button></div></form></details>
 <div className="tools"><button onClick={()=>manage('sync')}>刷新本地</button><button onClick={()=>manage('live')}>同步平台资产</button><button onClick={()=>manage('backup')}>备份数据库</button><button onClick={()=>modal('数据集与字段目录')}>字段目录管理</button></div>
 <details className="fold"><summary>高级设置 · 存储维护</summary><StoragePanel api={api} manage={manage}/></details>
 <p>{home.syncError}</p><Journal api={api} post={post}/><h4>近期记录</h4>{home.events.map(e=><p key={e.seq}>{date(e.at)} · {e.kind} · {e.target}</p>)}</>}
 {kind==='确认删除任务'&&x&&<>
  <p>即将处理 <strong>{x.count}</strong> 条任务：</p>
  {x.hubCount>0&&<div className="alert-box danger-box">• <b>{x.hubCount} 条 Hub 自建任务</b>将被永久删除，删除后不可恢复。</div>}
  {x.mirrors>0&&<div className="alert-box warn-box">• <b>{x.mirrors} 条项目镜像</b>将从 Hub 列表隐藏（不修改源项目文件，可随时点击“恢复已隐藏镜像”还原）。</div>}
  {x.titles?.length>0&&<details open><summary>目标清单（展示前 {x.titles.length} 条）</summary><pre>{x.titles.join('\n')}{x.count>x.titles.length?`\n... 另有 ${x.count-x.titles.length} 条`:''}</pre></details>}
  <div className="tools" style={{padding:'14px 0 0'}}><button type="button" onClick={()=>D(null)}>取消</button><button type="button" className="danger" onClick={()=>confirmDeleteTasks(x)}><Trash2 size={14}/>确认{x.hubCount&&x.mirrors?'删除 / 隐藏':x.mirrors?'隐藏镜像':'永久删除'}</button></div>
 </>}
 {(kind==='新建任务'||kind==='任务详情')&&<><h4>{x.title}</h4>{x.id&&<><p>{x.id} · {x.owner} · {states[x.state]||x.state} · v{x.rev}</p>
 <TaskScore task={x} refresh={()=>open('任务详情','task/'+encodeURIComponent(x.id))} detail={detail} check={check}/><pre>{JSON.stringify(x.body,null,2)}</pre></>}
 {x.mirror?<div className="tools"><button onClick={()=>taskForm('续接 '+x.title)}>创建关联研究</button><button type="button" className="danger" onClick={()=>delTask(x)}><Trash2 size={14}/>从列表移除</button></div>:<form onSubmit={async e=>{e.preventDefault();let f:any=Object.fromEntries(new FormData(e.currentTarget)),action=(e.nativeEvent as SubmitEvent).submitter.getAttribute('value');let {title,actor,released,...body}=f
 const acceptance:any={}
 for(const key of Object.keys(body))if(key.startsWith('ac_')){acceptance[key.slice(3)]=body[key];delete body[key]}
 if(acceptance.goal)body.acceptance=acceptance
 let r=await post('task',{action,id:x.id,rev:x.rev,actor,title,body,released:!!released});modal('任务详情',r)}}>
 {!x.id&&<input name="title" required defaultValue={x.title} placeholder="研究标题"/>}
 {x.state!=='DONE'&&<input name="actor" defaultValue="本人" required placeholder="负责人 / 会话"/>}
 {!x.id&&<><textarea name="request" placeholder="研究方向、范围、预算与补充约束"/><TaskRules matrix={home.pyramidMatrix}/><details><summary>结构化研究条件</summary>{Object.entries({route:'路线',scope:'地区 / Universe / Delay',datasets:'数据集、字段和类别',templates:'模板、算子与研究假说',budget:'预算上限',threshold:'目标门槛',theme:'主题或赛事',coverage:'覆盖目标',parent:'父级 Alpha',exclusions:'排除项'}).map(([k,v])=><input key={k} name={k} placeholder={v}/>)}</details></>}
 {x.state==='ACTIVE'&&<>{Object.keys(hand).map(k=><div key={k}><small>{hand[k]}</small><input name={k} defaultValue={x.body?.[k]||''}/></div>)}<label><input type="checkbox" name="released"/> 执行器已退出且锁已释放</label></>}
 <div className="tools">{!x.id?<button className="blue" value="create">创建</button>:<>{x.state==='ACTIVE'?<><button value="progress">更新进度</button><button value="handoff">交接</button>{!x.progress&&<details className="fold"><summary>更多操作</summary><button value="finish">完成</button></details>}</>:['READY','HANDOFF'].includes(x.state)&&<button value="claim">认领</button>}<button type="button" className="danger" onClick={()=>delTask(x)}><Trash2 size={14}/>删除任务</button></>}</div></form>}</>}
 </div></div>}{notice&&<div className="toast" onClick={()=>N('')}>{notice}</div>}</>
}
createRoot(document.getElementById('root')!).render(<App/>)
