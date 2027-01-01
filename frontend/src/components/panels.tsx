import React,{useState,useEffect} from 'react'
import {ArrowRight,History,RefreshCw,Database,AlertCircle,ExternalLink,Check,Sparkles,Layers,Clock,Copy,Trash2,HardDrive,Search,SlidersHorizontal} from 'lucide-react'

const time=v=>v?new Date(v).toLocaleString('zh-CN',{hour12:false}):'待核'
const fmtNum=(n:any,k=2)=>typeof n==='number'&&Number.isFinite(n)?n.toFixed(k):'—'
const fmtPct=(n:any)=>typeof n==='number'&&Number.isFinite(n)?(n*100).toFixed(1)+'%':'—'
const fmtBp=(n:any)=>typeof n==='number'&&Number.isFinite(n)?(n*10000).toFixed(1):'—'
const quotaNames={REGULAR_SUBMISSION:'常规提交',SUPER_SUBMISSION:'SUPER 提交',NON_SELF_SUPER_ALPHA:'Not Own SA'}
export function Capacity({home,modal,manage,details=false}:any){
 const r=home.resources,l=r.limits,c=r.concurrent,d=r.daily,h=r.history,cap=r.capacity,limit=Object.keys(quotaNames)
 const syncingRes=r.syncing?.state==='RUNNING'&&r.syncing?.op==='resource'
 const simUsed=d.simulations??(cap.quota_limit!=null&&cap.quota_remaining_lower_estimate!=null?Math.max(0,cap.quota_limit-cap.quota_remaining_lower_estimate):null)
 const simLim=r.sim_limit||cap.quota_limit||5000
 const errors=r.poll?.errors||{},cold=r.cooldown*1000>Date.now()
 const stale=(at)=>!at||Date.now()-Date.parse(at)>45000
 const status=r.disconnected?'本地服务断开，显示缓存':r.offline?'离线模式':cold?'平台限流，暂停刷新':Object.keys(errors).length?'部分查询失败，保留上次读数':''
 const simAt=d.simAt??(d.simulations!=null?d.at:cap.observed_at)
 const simLabel=d.simulations==null?(simUsed==null?'未同步':'容量估算'):errors.simulations||stale(simAt)?'缓存':'平台'
 const simValue=simUsed!=null?`${simUsed.toLocaleString()} / ${simLim.toLocaleString()}`:'—'
 const stats=limit.map(k=>{
  const q=l[k]||{},nonSelf=k==='NON_SELF_SUPER_ALPHA'
  if(nonSelf){
   const quota=r.not_own_quota
   return {k,q,used:null,source:'今日可提交',value:quota==null?'待核':quota.remaining+' 条',
    note:quota?'官方额度 · '+time(quota.at)+' · 取共享 SA 与非自有额度剩余的较小值':'等待纽约当日官方额度',nonSelf}
  }
  const used=q.live_used
  const source=q.live_source==='live'?(errors.submitted||stale(q.live_at)?'缓存':'今日'):q.live_source==='check'?'官方':q.live_source==='cached'?'历史':'未同步'
  const value=used==null?'—':q.limit==null?`${used} 条`:`${used} / ${q.limit}`
  const note=source+' · '+(q.live_at?time(q.live_at):'尚无记录')
  return {k,q,used,source,value,note,nonSelf}
 })
 const notice=status||(!d.at&&!d.simAt?'正在读取平台用量':!d.at||!simAt||stale(d.at)||stale(simAt)?'等待平台更新':'')
 if(!details)return <div className="resources" onClick={()=>modal('账户与额度')}>
 {stats.map(({k,q,source,value,note,nonSelf})=><div key={k} title={nonSelf?note:`${note} · 上限来自上次官方终验 ${time(q.at)}`}><span>{quotaNames[k]} · {source}</span><b>{value}</b></div>)}
 <div title={`模拟用量 · ${time(simAt)}`}><span>模拟已用 · {simLabel}</span><b>{simValue}</b></div>
 <div><span>并发 · 本地 R / S</span><b>{c.REGULAR??'—'} / {c.SUPER??'—'}</b></div>
 <div className="row" style={{gap:4}} onClick={e=>e.stopPropagation()}>
  <button type="button" className="icon" title="刷新用量，不发起终验" disabled={syncingRes||r.offline||cold} onClick={()=>manage('resource')}><RefreshCw size={15} className={syncingRes?'spin':''}/></button>
  <button type="button" className="text" onClick={()=>modal('账户与额度')}>额度详情 <ArrowRight/></button>
 </div>{notice&&<span role="status">{notice}</span>}</div>
 return <><div className="between"><h4>平台日 · {home.quota.day}</h4><button disabled={syncingRes||r.offline||cold} onClick={()=>manage('resource')}><RefreshCw/>{syncingRes?'刷新中':'刷新用量'}</button></div>
 {notice&&<p role="status">{notice} {errors.submitted&&` · 提交 ${errors.submitted}`} {errors.simulations&&` · 模拟 ${errors.simulations}`}</p>}
 <small>页面可见时约每 10 秒查询用量。Not Own SA 按纽约日期每日读取官方额度，提交前再次核对。</small>
 {stats.map(({k,q,used,source,value,note,nonSelf})=><div className="meter" key={k}><div className="between"><strong>{quotaNames[k]}</strong><span>{source} · {value}</span></div>
 {!nonSelf&&q.limit!=null&&used!=null&&<progress max={q.limit||1} value={used}/>}
 <small>{note}{!nonSelf&&q.at&&` · 上次 /check ${q.used??'—'} / ${q.limit??'—'}（${time(q.at)}）`}</small></div>)}
 <p>当日提交 {d.submitted??'—'}（常规 {d.regular??'—'} / SA {d.super??'—'}） · {time(d.at)}<br/>模拟 · {simLabel} {simValue} · {time(simAt)}<br/>本地记账 {home.quota.sim??'—'}</p>
 <p>运行中：REGULAR {c.REGULAR} 批，SUPER {c.SUPER} 条。另有 {c.old} 条运行记录超 15 分钟未更新。</p>
 <p>模拟额度快照 · 上限 {cap.quota_limit??'待核'} · 当时剩余估计 {cap.quota_remaining_lower_estimate??'待核'}<br/>{time(cap.observed_at)} · 以最新平台回执为准</p>
 {r.syncing.error&&<p>最近核对异常 · {r.syncing.error}</p>}</>
}

export function ProgressPanel({home,manage}:any){
 const r=home.resources,h=r.history
 return <><h4>平台历史补全</h4><p>累计读取 {h.read??0} 条 · {h.pages??0} 页 · {h.done?'已到历史末尾':r.running?'正在向前补全':'已暂停'}</p>
 <small>{time(h.earliest)} — {time(h.latest)}</small>
 {h.error&&<p>最近异常 {h.error}，保留上一页位置</p>}
 <div className="tools"><details className="fold"><summary>更多操作</summary><button disabled={h.done} onClick={()=>manage('history',{enabled:!r.running})}><History/>{r.running?'本页后暂停':'从断点继续'}</button></details></div>
 <small>按创建时间倒序，每次读取 100 条，终验优先。原始历史文件会占用本机磁盘空间。</small>
 <h4>最近备份</h4><p>{r.lastBackup||'待生成'} · 本机 SQLite 与归档清单</p><p>{home.savedBackup?.count??'—'} 条记录 · {home.savedBackup?.files??'—'} 份原始文件</p></>
}

export function Contributions({data,ids,manage}:any){
 if(!data)return null
 return <><h4>季度覆盖差集</h4><small>{time(data.at)} · 金字塔完成门槛 {data.threshold} 条</small>
 {(!data.fresh||data.missing.length>0)&&<p>{!data.fresh?'库存过期或不全，仅供参考。 ':''}{data.missing.length>0?'有 '+data.missing.length+' 个字段映射待补，数据集和金字塔为暂估。':''}</p>}
 {['pyramids','datasets','fields','operators'].map((k,n)=><div key={k} className="contribution"><strong>{['金字塔','数据集','字段','算子'][n]} · {data[k].length}</strong><div>{data[k].join('、')||'—'}</div></div>)}
 {Object.values(data.per).some((v:any)=>v.inferred)&&<small>部分金字塔按字段分类推断，实际归属以平台为准。</small>}
 {!!data.missing.length&&<div className="tools"><button onClick={()=>manage('catalog',{ids})}>补全字段映射</button></div>}</>
}

export function Journal({api,post}:any){
 const [rows,set]=useState<any[]>([])
 useEffect(()=>{let live=true;const read=()=>api('operator').then(r=>live&&set(r));read();let id=setInterval(read,4000);return()=>{live=false;clearInterval(id)}},[])
 return <><h4>人工操作记录</h4>{!rows.length&&<p>暂无操作</p>}{rows.map(r=><div className="meter" key={r.ref}><strong>{r.id} · {({submit:'提交',add:'加入 PPA',remove:'移出 PPA'})[r.action]} · {r.state}</strong><p>{time(r.at)} · {r.reason}</p>{r.state==='UNCERTAIN'&&<button onClick={()=>post('operator',{action:'verify',ref:r.ref})}>只读核对</button>}</div>)}</>
}

export function Annual({pnl,yearly,onFetchYearly}:any){
 const rows=yearly?.rows||[]
 const diffRows=React.useMemo(()=>{
  if(!pnl?.length)return []
  let data:any={}
  for(let i=1;i<pnl.length;i++){
   const [day,val]=pnl[i],y=day.slice(0,4)
   let r=data[y]??={pnl:0,n:0,pos:0}
   r.pnl+=val-pnl[i-1][1];r.n++;r.pos+=Number(val>pnl[i-1][1])
  }
  return Object.entries(data).reverse()
 },[pnl])
 return <div className="yearly-block">
  <div className="between" style={{marginTop:14}}>
   <h4 style={{margin:0}}>官方年度统计{yearly?.at?<small style={{marginLeft:8}}>{time(yearly.at)}</small>:null}</h4>
   {onFetchYearly&&<button type="button" className="text" onClick={onFetchYearly}><RefreshCw size={13}/>{rows.length?'刷新年度统计':'获取官方年度统计'}</button>}
  </div>
  {rows.length>0?<div className="scroll" style={{maxHeight:280,marginTop:8}}><table className="yearly-table"><thead><tr><th>年份</th><th>阶段</th><th>Sharpe</th><th>Fitness</th><th>收益率</th><th>回撤</th><th>换手</th><th>Margin(‱)</th><th>PnL</th><th>多 / 空</th></tr></thead><tbody>{rows.map((r:any,idx:number)=><tr key={String(r.year)+idx}><td><strong>{r.year}</strong></td><td><span className="badge">{r.stage||'IS'}</span></td><td className={typeof r.sharpe==='number'&&r.sharpe>=1.58?'good':''}>{fmtNum(r.sharpe)}</td><td className={typeof r.fitness==='number'&&r.fitness>=1?'good':''}>{fmtNum(r.fitness)}</td><td>{fmtPct(r.returns)}</td><td>{fmtPct(r.drawdown)}</td><td>{fmtPct(r.turnover)}</td><td>{fmtBp(r.margin)}</td><td>{typeof r.pnl==='number'?Math.round(r.pnl).toLocaleString():'—'}</td><td>{r.longCount??'—'} / {r.shortCount??'—'}</td></tr>)}</tbody></table></div>
  :<p className="muted" style={{margin:'6px 0'}}>尚未缓存官方 /recordsets/yearly-stats，点击右侧按钮通过快通道拉取。</p>}
  {diffRows.length>0&&<details><summary>本地日 PnL 差分参考（{diffRows.length} 年）</summary><table><thead><tr><th>年份</th><th>净损益</th><th>交易日</th><th>盈利日占比</th></tr></thead><tbody>{diffRows.map(([k,r]:any)=><tr key={k}><td>{k}</td><td>{Math.round(r.pnl).toLocaleString()}</td><td>{r.n}</td><td>{(r.pos/r.n*100).toFixed(1)}%</td></tr>)}</tbody></table></details>}
 </div>
}

const PYR_PRESETS:[string,string][]=[['quarter','本季度'],['past1','上季度'],['past2','前 2 季'],['past3','前 3 季'],['past4','去年同期'],['month','本月'],['vf0','VF M-2~M'],['vf1','VF M-3~M-1'],['vf2','VF M-4~M-2'],['vf3','VF M-5~M-3']]
export function PyramidMatrix({initial,api,onRefreshGenius,syncing}:any){
 const [data,setData]=useState<any>(initial)
 const [preset,setPreset]=useState('quarter')
 const [start,setStart]=useState(initial?.start||'')
 const [end,setEnd]=useState(initial?.end||'')
 const [onlyUnlit,setOnlyUnlit]=useState(false)
 const [busy,setBusy]=useState(false)
 useEffect(()=>{if(initial&&preset==='quarter'){setData(initial);setStart(initial.start||'');setEnd(initial.end||'')}},[initial])
 const load=async(nextPreset:string,s='',e='')=>{
  setBusy(true)
  try{
   const q=new URLSearchParams(s&&e?{start:s,end:e}:{preset:nextPreset})
   const res=await api('pyramids?'+q)
   setData(res);setPreset(res.preset);setStart(res.start||'');setEnd(res.end||'')
  }finally{setBusy(false)}
 }
 const rows=(data?.rows||[]).filter((r:any)=>!onlyUnlit||r.pinned||r.cells.some((c:any)=>c.exists&&!c.lit))
 return <div className="pyr-wrap">
  <div className="between" style={{flexWrap:'wrap',gap:8}}>
   <div><h3 style={{display:'inline-flex',alignItems:'center',gap:7}}><Layers size={16}/>金字塔分布矩阵</h3>{data&&<span className="muted" style={{marginLeft:10}}>{data.label} · 已点亮 <b>{data.lit_towers}</b> / {data.total_towers} 塔（门槛 ≥{data.threshold}）· 匹配 {data.matched_alphas} 条{data.fallback?' · 平台快照':''}</span>}</div>
   <div className="row" style={{gap:6}}>
    <button type="button" className={onlyUnlit?'active':''} onClick={()=>setOnlyUnlit(!onlyUnlit)}>{onlyUnlit?'显示全部':'仅看未点亮'}</button>
    {onRefreshGenius&&<button type="button" disabled={syncing} onClick={onRefreshGenius}><RefreshCw size={13}/>{syncing?'同步中':'刷新金字塔和覆盖库存'}</button>}
   </div>
  </div>
  <div className="tools" style={{padding:'10px 0 8px'}}>
   {PYR_PRESETS.map(([k,lbl])=><button data-variant={lbl} type="button" key={k} className={preset===k?'active':''} disabled={busy} onClick={()=>load(k)}>{lbl}</button>)}
   <input type="date" value={start} onChange={e=>setStart(e.target.value)} style={{width:142}}/>
   <span className="muted">至</span>
   <input type="date" value={end} onChange={e=>setEnd(e.target.value)} style={{width:142}}/>
   <button type="button" disabled={busy||!start||!end} onClick={()=>load('custom',start,end)}>查询美东区间</button>
   {data?.at&&<small style={{marginLeft:'auto'}}>快照 {time(data.at)}</small>}
  </div>
  {!data?.columns?.length?<div className="empty" style={{padding:22}}>暂无金字塔数据，请先同步平台资产或点击“刷新金字塔”。</div>
  :<div className="scroll" style={{maxHeight:350}}><table className="pyr-table"><thead>
   <tr><th rowSpan={2} className="pyr-sticky">类别 / 分类</th><th rowSpan={2}>合计</th>{data.region_groups.map((g:any)=><th key={g.region} colSpan={g.delays.length} className="pyr-reg">{g.region}</th>)}</tr>
   <tr>{data.columns.map((c:any)=><th key={c.region+c.delay} className="pyr-dly">D{c.delay}</th>)}</tr>
  </thead><tbody>{rows.map((r:any)=><tr key={r.category} className={r.pinned?'pyr-pinned':''}>
   <td className="pyr-sticky"><strong>{r.category}</strong></td>
   <td className="pyr-num">{r.total}</td>
   {r.cells.map((c:any)=>{
    const cls=r.pinned?(c.count>0?'pyr-pin-val':'pyr-empty'):!c.exists?'pyr-na':c.lit?'pyr-lit':c.count>0?'pyr-mid':'pyr-zero'
    const tip=`${c.region} D${c.delay} · ${r.category}: 共 ${c.count} 条${c.useless?'（无效 '+c.useless+'）':''}${c.multiplier?' · 倍率 '+c.multiplier+'×':''}`
    return <td key={c.region+c.delay} className={'pyr-cell '+cls} title={tip}>
     {!c.exists&&!c.count?'·':<><span>{c.count}</span>{c.useless>0&&<sup className="pyr-bad">-{c.useless}</sup>}</>}
    </td>
   })}
  </tr>)}</tbody></table></div>}
 </div>
}

export function GeniusPanel({genius,onRefresh,syncing,compact=false}:any){
 if(!genius)return null
 const cards=genius.cards||[]
 const ex=genius.extras||{}
 const shown=compact?cards.slice(0,6):cards
 return <div className="genius-wrap">
  <div className="between" style={{marginBottom:8}}>
   <div><h3 style={{display:'inline-flex',alignItems:'center',gap:7}}>Genius · {genius.level||'待核'}{genius.rank?' #'+genius.rank:''}</h3>{genius.quarter&&<span className="badge" style={{marginLeft:8}}>{genius.quarter}</span>}{genius.live&&<span className="badge A" style={{marginLeft:6}}>实时</span>}</div>
   {onRefresh&&<button type="button" className="text" disabled={syncing} onClick={onRefresh}><RefreshCw size={13}/>{syncing?'刷新中':'刷新'}</button>}
  </div>
  <div className="muted" style={{marginBottom:8}}>单项排名：本季 MASTER 参考组（含本人），名次 / 人数</div>
  <div className={compact?'genius-list':'genius-grid'}>
   {shown.map((c:any)=>{
    const ranked=genius.reference_ranks && c.rank && c.population
    const comparable=c.key!=='alphaCount'&&c.key!=='pyramidCount'
    return <div className="gcard" key={c.key} title={c.action||''}>
     <div className="between"><span>{c.label}{c.lower_better&&<small>（越低越好）</small>}</span><strong>{c.value!=null?(typeof c.value==='number'&&!Number.isInteger(c.value)?c.value.toFixed(2):c.value):'—'}</strong></div>
     {comparable&&<div className="between" style={{flexWrap:'wrap',gap:4}}>
      <small>{genius.reference_ranks&&c.master_ref!=null&&<>上季均值 {fmtNum(c.master_ref)} {c.met===true?'· 已达标':c.gap>0?`· ${c.lower_better?'高':'低'} ${c.gap}`:''}</>}</small>
      <strong>{ranked?`${c.rank} / ${c.population}`:'排名待核'}</strong>
     </div>}
    </div>
   })}
  </div>
  {(ex.weightFactor!=null||ex.valueFactor!=null||ex.dailyOsmosisRank!=null||ex.combinedPowerPoolAlphaPerformance!=null)&&<div className="chip-row" style={{marginTop:10}}>
   {ex.weightFactor!=null&&<span className="badge">WF {fmtNum(ex.weightFactor,3)}</span>}
   {ex.valueFactor!=null&&<span className="badge">VF {fmtNum(ex.valueFactor,3)}</span>}
   {ex.dailyOsmosisRank!=null&&<span className="badge">Osmosis #{fmtNum(ex.dailyOsmosisRank,1)}</span>}
   {ex.combinedPowerPoolAlphaPerformance!=null&&<span className="badge">PP 组合 {fmtNum(ex.combinedPowerPoolAlphaPerformance,2)}</span>}
   {!compact&&ex.meanProdCorrelation!=null&&<span className="badge">均 PC {fmtNum(ex.meanProdCorrelation,3)}</span>}
   {!compact&&ex.meanSelfCorrelation!=null&&<span className="badge">均 SC {fmtNum(ex.meanSelfCorrelation,3)}</span>}
  </div>}
  <small style={{display:'block',marginTop:6}}>账户快照 {time(genius.at)}　参考组快照 {time(genius.reference_at)}</small>
 </div>
}

export function MisPanel({mis,threshold,sameRegion,windowYears,onOptionsChange,onApplyOrder}:any){
 if(!mis)return null
 return <div className="mis-box">
  <div className="between" style={{flexWrap:'wrap',gap:6}}>
   <h4 style={{margin:0,display:'inline-flex',alignItems:'center',gap:6}}><Sparkles size={15}/>最大无冲突子集推荐（MIS）</h4>
   <span className="badge A">{mis.selected_count} / {mis.total_count} 条 · {mis.method==='exact'?'精确最优':'贪心近似'}</span>
  </div>
  {onOptionsChange&&<div className="tools" style={{padding:'8px 0 6px'}}>
   <select value={String(threshold)} onChange={e=>onOptionsChange({threshold:Number(e.target.value)})}>
    <option value="0.7">阈值 0.70 (RA/SA)</option>
    <option value="0.55">阈值 0.55 (严格)</option>
    <option value="0.5">阈值 0.50 (PPA)</option>
   </select>
   <button type="button" className={sameRegion?'active':''} onClick={()=>onOptionsChange({same_region:!sameRegion})}>{sameRegion?'同区域 SC 口径':'跨区域全池'}</button>
   <button type="button" className={windowYears===4?'active':''} onClick={()=>onOptionsChange({window_years:windowYears===4?0:4})}>{windowYears===4?'近 4 年窗口':'全历史窗口'}</button>
  </div>}
  <p className="muted" style={{margin:'4px 0 8px'}}>在 |r| &lt; {mis.threshold} 约束下，优先最大化可同时提交数量并兼顾倍率/评级/Sharpe（推荐组累计倍率约 {mis.total_mult}×）。</p>
  <div className="chip-row">{mis.selected.length?mis.selected.map((id:string)=><span key={id} className="badge A mono-inline">{id}</span>):<span className="muted">无可用推荐项</span>}</div>
  {mis.pool_conflicted?.length>0&&<div className="alert-box danger-box" style={{marginTop:8}}>
   <strong>已提交池冲突（{mis.pool_conflicted.length}）</strong>
   {mis.pool_conflicted.map((x:any)=><div key={x.id}>• <span className="mono-inline">{x.id}</span> 与已提交 <span className="mono-inline">{x.with}</span> 相关 <b>{x.corr}</b></div>)}
  </div>}
  {mis.dropped?.length>0&&<div className="alert-box warn-box" style={{marginTop:8}}>
   <strong>篮内高相关冲突建议暂缓（{mis.dropped.length}）</strong>
   {mis.dropped.map((d:any)=><div key={d.id}>• <span className="mono-inline">{d.id}</span> 冲突于 {d.conflicts.map((c:any)=>`${c.with} (${c.corr})`).join('、')}</div>)}
  </div>}
  {onApplyOrder&&mis.selected.length>0&&<div className="tools" style={{padding:'8px 0 0'}}>
   <button type="button" className="blue" onClick={()=>onApplyOrder(mis.selected)}>按推荐重排（无冲突置顶·纯PPA置底）</button>
  </div>}
 </div>
}

export function DualClock({daily}:any){
 const [nowMs,setNow]=useState(()=>Date.now())
 useEffect(()=>{const id=setInterval(()=>setNow(Date.now()),30000);return()=>clearInterval(id)},[])
 const d=new Date(nowMs)
 const bj=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false}).format(d)
 const nyParts=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',hour12:false}).formatToParts(d)
 const nyH=Number(nyParts.find(p=>p.type==='hour')?.value||0)%24
 const nyM=Number(nyParts.find(p=>p.type==='minute')?.value||0)
 const ny=`${String(nyH).padStart(2,'0')}:${String(nyM).padStart(2,'0')}`
 const remMin=Math.max(0,24*60-(nyH*60+nyM))
 const remH=Math.floor(remMin/60),remM=remMin%60
 return <div className="clock-pill" title="北京时间 / 美东平台时间（每日美东 00:00 刷新额度）">
  <Clock size={13}/><span>北京 <b>{bj}</b></span><span className="muted">·</span><span>美东 <b>{ny}</b></span><span className="muted">·</span><span>日切 <b>{remH}h{String(remM).padStart(2,'0')}m</b></span>
  {daily&&(daily.regular!=null||daily.super!=null)&&<><span className="muted">·</span><span>今日 R<b>{daily.regular??0}</b>/S<b>{daily.super??0}</b></span></>}
 </div>
}

export function PnlHealthBadge({health}:any){
 if(!health||health.status==='EMPTY')return null
 const cls=health.status==='PASS'?'A':health.status==='FAIL'?'danger-badge':'warn-badge'
 const label=health.status==='PASS'?'PnL 曲线正常':health.status==='FAIL'?'PnL 曲线异常':'PnL 曲线提醒'
 return <div style={{margin:'8px 0'}}>
  <div className="chip-row">
   <span className={'badge '+cls}>{label}</span>
   <span className="muted">跨度 {health.span_years} 年 · {health.days} 天 · 最大连续平盘 {health.max_zero_streak} 天 · 零变动 {(health.zero_ratio*100).toFixed(1)}%</span>
  </div>
  {health.issues?.length>0&&<div className={'alert-box '+(health.status==='FAIL'?'danger-box':'warn-box')} style={{marginTop:6}}>
   {health.issues.map((it:any,idx:number)=><div key={it.code||idx}>• {it.message}</div>)}
  </div>}
 </div>
}

export function DescriptionDrafter({alphaId,api,notify,done,existing}:any){
 const [preview,setPreview]=useState<any>(null)
 const [draft,setDraft]=useState<any>(null)
 const [busy,setBusy]=useState(false)
 const [notice,setNotice]=useState('')
 const [issues,setIssues]=useState<string[]>([])
 const load=async(reset=false)=>{
  setPreview(null)
  setBusy(true)
  try{
   const r=await api('draft-description/'+alphaId+(reset?'?reset=true':''))
   const preserved=reset?[]:Object.entries(existing||{}).filter(([k,v])=>typeof v==='string'&&v.trim().length>=(k==='name'?1:100))
   setDraft({...r,...Object.fromEntries(preserved)});setIssues([]);setNotice(preserved.length?'已保留 BRAIN 上的现有资料':r.savedAt?'已载入本地草稿':'本地模板')
  }finally{setBusy(false)}
 }
 useEffect(()=>{load()},[alphaId])
 if(!draft)return <p>{busy?'正在读取草稿…':'读取失败，请重新打开'}</p>
 const sa=draft.mode==='SA'
 const edit=(k,v)=>{setPreview(null);setDraft({...draft,[k]:v});setNotice('有更改待保存');setIssues([])}
 const action=async(kind)=>{
  if(kind==='generate'&&!window.confirm('将此 Alpha 的表达式、相关设置和字段说明发送给已配置的 '+draft.model+' 生成英文描述。生成成功后替换编辑框内容，继续？'))return
  setBusy(true)
  try{
   const {version,text,name,selection,combo}=draft
   const r=await api('personal/description/'+alphaId,{action:kind,version,text,name,selection,combo})
   if(kind==='preview'){setPreview(r);return}
   setPreview(null)
   if(kind==='save'){setIssues(r.issues);setNotice(r.issues.length?'草稿已保存，请补充以下内容':'已保存至 Hub · 格式校验通过')}
   else{setDraft({...draft,...r});setIssues([]);setNotice('AI 草稿已填入，请核对后保存')}
  }finally{setBusy(false)}
 }
 const fields=sa?[['name','SA 名称'],['selection','Selection 描述'],['combo','Combo 描述']]:[['text','PPA / 常规描述']]
 return <div className="draft-box">
  <div className="tools">
   <button type="button" className="blue" disabled={busy||!draft.model} onClick={()=>action('generate')}>{sa?'AI 生成两项描述':'AI 生成描述'}</button>
   <button type="button" disabled={busy} onClick={()=>window.confirm('用本地模板替换当前编辑内容？')&&load(true)}>使用本地模板</button>
  </div>
  {draft.model?<small>模型：{draft.model}</small>:<details><summary>配置 AI 生成</summary>
   <p>在 Hub 的 data/description-ai.json 保存兼容 Chat Completions 的配置，重新打开草稿即可使用。密钥可按服务要求填写。</p>
   <pre>{JSON.stringify({url:'http://127.0.0.1:11434/v1/chat/completions',model:'填写模型名称',key:''},null,2)}</pre></details>}
  <p className="muted">{sa?'Selection 解释组件筛选，Combo 解释组合权重。两段分别至少 100 字符。':'依次填写 Idea、Rationale for data used、Rationale for operators used，合计至少 100 字符。'}</p>
  {fields.map(([k,label])=>{
   const value=draft[k]||'',len=Array.from(value.trim()).length
   return <div key={k}>
    <div className="between"><strong>{label}</strong>{k!=='name'&&<span className={'badge '+(len>=100?'A':'danger-badge')}>{len} / 100 字符</span>}
    <button type="button" className="text" disabled={busy||!len} onClick={()=>navigator.clipboard.writeText(value.trim()).then(()=>notify('已复制'+label))}><Copy size={13}/>复制{label}</button></div>
    {k==='name'?<input disabled={busy} value={value} onChange={e=>edit(k,e.target.value)}/>:<textarea rows={sa?5:10} disabled={busy} value={value} onChange={e=>edit(k,e.target.value)}/>}
   </div>
  })}
  <div className="tools"><button type="button" disabled={busy} onClick={()=>action('save')}>保存到 Hub 并校验</button><small>{busy?'处理中…':notice}</small></div>
  {['PPA','SA_OWN','SA_NOT_OWN'].includes(draft.route)&&!preview&&<button className="blue" disabled={busy} onClick={()=>action('preview')}>预览写入 BRAIN</button>}
  {preview&&<section>
   <h4>核对写入 · {preview.account} / {preview.id}</h4>
   {Object.keys(preview.new).map(k=><div key={k}><strong>{k==='text'?'PPA 描述':k}</strong><p>原文：{preview.old[k]||'空'}</p><p style={{whiteSpace:'pre-wrap'}}>新内容：{preview.new[k]}</p></div>)}
   <p>写入并回读后返回提交预览，由你确认提交。</p>
   <button disabled={busy} onClick={()=>setPreview(null)}>返回编辑</button>
   <button className="blue" disabled={busy} onClick={async()=>{
    setBusy(true)
    try{const r=await api('personal/description/'+alphaId,{action:'confirm',ref:preview.ref});notify(r.message);if(r.ok)done()}
    finally{setBusy(false);setPreview(null)}
   }}>确认写入并继续</button>
  </section>}
  {issues.map(v=><p key={v} className="danger-text">{v}</p>)}
 </div>
}

export function CatalogBrowser({api,manage,syncing}:any){
 const [region,setRegion]=useState('USA')
 const [delay,setDelay]=useState('1')
 const [universe,setUniverse]=useState('TOP3000')
 const [q,setQ]=useState('')
 const [dataset,setDataset]=useState('')
 const [pg,setPg]=useState(0)
 const [data,setData]=useState<any>({datasets:[],fields:[],fields_total:0,operators_count:0})
 const load=async(p=pg)=>{
  const qs=new URLSearchParams({region,delay,universe,dataset,q,page:String(p)})
  setData(await api('catalog?'+qs))
 }
 useEffect(()=>{load(0);setPg(0)},[region,delay,universe,dataset,q])
 const universes:any={USA:['TOP3000','TOP1000','TOP500','TOP200'],EUR:['TOP2500','TOP1200','TOP800'],ASI:['MINVOL1M','ILLIQUID_MINVOL1M'],GLB:['TOP3000','MINVOL1M'],CHN:['TOP2000U'],IND:['TOP500'],KOR:['TOP600'],HKG:['TOP800'],TWN:['TOP500'],JPN:['TOP1600']}
 return <div className="catalog-box">
  <div className="tools" style={{padding:'0 0 10px'}}>
   <select value={region} onChange={e=>{const r=e.target.value;setRegion(r);setUniverse((universes[r]||['TOP3000'])[0]);setDataset('')}}>{Object.keys(universes).map(r=><option key={r}>{r}</option>)}</select>
   <select value={delay} onChange={e=>setDelay(e.target.value)}><option value="1">D1</option><option value="0">D0</option></select>
   <select value={universe} onChange={e=>setUniverse(e.target.value)}>{(universes[region]||['TOP3000']).map((u:string)=><option key={u}>{u}</option>)}</select>
   <button type="button" className="blue" disabled={syncing} onClick={()=>manage('sync_catalog',{region,delay:+delay,universe})}><RefreshCw size={13}/>{syncing?'同步中':'批量同步该目录'}</button>
  </div>
  <div className="tools" style={{padding:'0 0 8px'}}>
   <input placeholder="搜索数据集 / 字段 ID 或描述" value={q} onChange={e=>setQ(e.target.value)} style={{flex:1}}/>
   {dataset&&<button type="button" onClick={()=>setDataset('')}>清除数据集筛选: {dataset}</button>}
  </div>
  <p className="muted" style={{margin:'4px 0 8px'}}>已缓存数据集 {data.datasets.length} 个 · 字段 {data.fields_total} 个 · 算子库 {data.operators_count} 个</p>
  {data.datasets.length>0&&<div className="chip-row" style={{marginBottom:10,maxHeight:96,overflow:'auto'}}>{data.datasets.slice(0,24).map((d:any)=><button type="button" key={d.id} className={dataset===d.id?'active':''} style={{padding:'4px 8px',fontSize:12}} onClick={()=>setDataset(dataset===d.id?'':d.id)}>{d.id} <small>({d.field_count??'—'})</small></button>)}</div>}
  <div className="scroll" style={{maxHeight:340}}>
   <table><thead><tr><th>字段 ID</th><th>数据集</th><th>类型</th><th>使用人数</th><th>描述</th></tr></thead>
   <tbody>{data.fields.map((f:any)=><tr key={f.id+f.dataset_id}><td className="mono">{f.id}</td><td>{f.dataset_id}</td><td>{f.field_type||'—'}</td><td>{f.user_count??'—'}</td><td title={f.description}>{f.description||'—'}</td></tr>)}</tbody></table>
   {!data.fields.length&&<div className="empty" style={{padding:20}}>当前条件暂无缓存字段，可点击上方“批量同步该目录”拉取。</div>}
  </div>
  {data.fields_total>30&&<div className="tools" style={{padding:'8px 0 0'}}><button disabled={!pg} onClick={()=>{setPg(pg-1);load(pg-1)}}>上一页</button><span className="muted">{pg+1} / {Math.ceil(data.fields_total/30)}</span><button disabled={(pg+1)*30>=data.fields_total} onClick={()=>{setPg(pg+1);load(pg+1)}}>下一页</button></div>}
 </div>
}

export function SaSelectionTool({api}:any){
 const [selection,setSelection]=useState('own')
 const [region,setRegion]=useState('USA')
 const [delay,setDelay]=useState(1)
 const [selLimit,setSelLimit]=useState(1000)
 const [minCount,setMinCount]=useState(20)
 const [res,setRes]=useState<any>(null)
 const [busy,setBusy]=useState(false)
 const run=async(e:any)=>{
  e.preventDefault()
  setBusy(true)
  try{setRes(await api('sa-selection-check',{selection,region,delay,selection_limit:selLimit,min_count:minCount}))}
  finally{setBusy(false)}
 }
 return <form onSubmit={run}>
  <p className="muted" style={{margin:'0 0 8px'}}>通过只读 GET /simulations/super-selection 预检当前 Selection 命中的 Alpha 数量，避免盲目回测浪费额度。</p>
  <label style={{display:'block',padding:'4px 0'}}>Selection 表达式<textarea rows={3} value={selection} onChange={e=>setSelection(e.target.value)} placeholder="例如: own && in(region, 'USA') && sharpe > 1.5"/></label>
  <div className="tools" style={{padding:'6px 0'}}>
   <select value={region} onChange={e=>setRegion(e.target.value)}>{['USA','EUR','ASI','GLB','CHN','IND','KOR','HKG','TWN','JPN'].map(r=><option key={r}>{r}</option>)}</select>
   <select value={delay} onChange={e=>setDelay(+e.target.value)}><option value={1}>D1</option><option value={0}>D0</option></select>
   <input type="number" min={1} max={5000} value={selLimit} onChange={e=>setSelLimit(+e.target.value)} style={{width:110}} title="Selection Limit"/>
   <input type="number" min={1} max={1000} value={minCount} onChange={e=>setMinCount(+e.target.value)} style={{width:100}} title="最小选中门槛"/>
   <button type="submit" className="blue" disabled={busy}>{busy?'预检中…':'执行预检'}</button>
  </div>
  {res&&<div className={'alert-box '+(res.ok?'':'warn-box')} style={{marginTop:10}}>
   <div className="between"><strong>命中数量：{res.count} 条</strong><span className={'badge '+(res.ok?'A':'danger-badge')}>{res.ok?`✓ 达标 (≥${res.min_count})`:`✗ 不足 (需 ≥${res.min_count})`}</span></div>
   <small>{res.region} · D{res.delay} · {time(res.at)}</small>
   {res.sample?.length>0&&<div className="chip-row" style={{marginTop:6}}>{res.sample.map((x:any,idx:number)=><span key={idx} className="badge mono-inline">{typeof x==='string'?x:x.id||JSON.stringify(x).slice(0,24)}</span>)}</div>}
  </div>}
 </form>
}

export function StoragePanel({api,manage}:any){
 const [st,setSt]=useState<any>(null)
 const [busy,setBusy]=useState(false)
 const load=async()=>setSt(await api('storage'))
 useEffect(()=>{load()},[])
 const act=async(op:string,b:any={})=>{
  setBusy(true)
  try{const r=await manage(op,b);if(r?.storage)setSt(r.storage);else await load()}
  finally{setBusy(false)}
 }
 if(!st)return <p className="muted">正在读取磁盘占用…</p>
 return <div style={{marginTop:12}}>
  <div className="between"><h4 style={{margin:0,display:'inline-flex',alignItems:'center',gap:6}}><HardDrive size={15}/>数据库与缓存维护</h4><button type="button" className="text" onClick={load}><RefreshCw size={13}/>刷新</button></div>
  <p className="muted" style={{margin:'6px 0'}}>位置：<code>{st.db_path}</code> · SQLite {st.total_db_mb??st.db_mb} MB（含 WAL） · data 总计 {st.data_total_mb??'—'} MB · Alpha {st.alpha_count??'—'} 条</p>
  <div className="values" style={{margin:'8px 0'}}>
   <div>SQLite 体积<strong>{st.db_mb} MB</strong><small>WAL {((st.wal_bytes||0)/1048576).toFixed(2)} MB</small></div>
   <div>归档对象<strong>{st.objects_mb} MB</strong><small>{st.objects_files} 份 · 备份 {st.backups_mb??'—'} MB</small></div>
   <div>PnL 缓存<strong>{st.pnl_count}</strong><small>可清理 {st.stale_pnl_count}</small></div>
   <div>目录索引<strong>{st.fields_count}</strong><small>{st.datasets_count} 数据集</small></div>
  </div>
  <div className="tools" style={{padding:'4px 0'}}>
   <button type="button" disabled={busy||!st.stale_pnl_count} onClick={()=>act('cleanup_pnl',{days:90})}><Trash2 size={13}/>清理 &gt;90天未提交 PnL ({st.stale_pnl_count})</button>
   <button type="button" disabled={busy} onClick={()=>act('vacuum')}><Database size={13}/>VACUUM 压缩数据库</button>
  </div>
 </div>
}
