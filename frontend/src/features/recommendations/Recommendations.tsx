import {raLabel,raSummary} from '../../raScore'
import React, {useEffect, useState} from 'react'
import {ArrowRight, RefreshCw} from 'lucide-react'
import './recommendations.css'

const groups = {main:'主推荐', alternatives:'备选', review:'待复查', materials:'待补资料', blocked:'已阻断', skipped:'今日跳过'}
const fmt = (n:any)=>n==null?'—':Number(n).toFixed(2)
const time = (s:string)=>s?new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'尚未刷新'

export function Recommendations({compact,api,home,manage,detail,add,check,go}:any){
 const [plan,setPlan]=useState<any>(), [tab,select]=useState('main'), [error,fail]=useState(false)
 const [reload,retry]=useState(0), [pending,setPending]=useState(false)
 const inputs=JSON.stringify([home?.poolAt,home?.geniusAt,home?.basket?.map(x=>x.id??x),
   home?.stats?.candidates,home?.stats?.ready,home?.syncError,home?.resources?.daily?.regular,home?.resources?.daily?.super])
 useEffect(()=>{
  const poll=setInterval(()=>{if(!document.hidden)retry(n=>n+1)},60000)
  return ()=>clearInterval(poll)
 },[])
 useEffect(()=>{
  let active=true
  api('recommendations').then(data=>{if(active){setPlan(data);fail(false)}}).catch(()=>{if(active)fail(true)})
  return ()=>{active=false}
 },[inputs,reload])
 useEffect(()=>{
  if(!plan?.running)return
  const timer=setTimeout(()=>retry(n=>n+1),4000)
  return ()=>clearTimeout(timer)
 },[plan])
 async function act(fn:()=>Promise<any>){
  setPending(true)
  try{await fn();retry(n=>n+1)}catch{/* shared API reports errors */}finally{setPending(false)}
 }
 if(error)return <section>暂时无法读取推荐。 <button onClick={()=>retry(n=>n+1)}>重试</button></section>
 if(!plan)return <section className="muted">正在核对账户、额度与候选…</section>
 const {main,quotas:q,counts,sync,running,pause}=plan
 const regular=main.filter(x=>!x.sa).length
 const summary=pause||`建议再选 ${regular} 条常规、${main.length-regular} 条 SA，${counts.review} 条待复查`
 if(compact)return <button className="rec-link" onClick={()=>go(6)}><strong>今日推荐</strong><span>{running?'正在同步账户…':summary}</span><ArrowRight/></button>
 const rows=plan[tab]
 return <section className="rec-sheet">
  <div className="rec-heading">
   <div><h2>{plan.strategy}</h2><div className="muted">平台日 {plan.day}　{sync.at?`北京时间 ${time(sync.at)} ${sync.error?'刷新失败':'刷新'}`:'尚未执行账户刷新'}</div></div>
   <button disabled={pending||running} onClick={()=>act(()=>manage('recommendRefresh'))}><RefreshCw/>{running?'正在同步':'刷新账户并重排'}</button>
  </div>
  {sync.audit&&!sync.error&&<p className="muted">上次核对 {sync.audit.checked} 条 · 已提交 {sync.audit.submitted.length} 条 · 状态待核 {sync.audit.pending.length} 条</p>}
  <p>{plan.current?`${plan.level}，本季剩 ${plan.days} 天。季度 Alpha ${plan.count??'待核'} / 120（参考），日均还需 ${plan.pace??'—'} 条。组合绩效 ${fmt(plan.performance)}。`:'当前平台日的 Genius 数据待核，暂按通用权重筛选。'}{plan.gaps.length>0&&` 未达上季 MASTER 均值：${plan.gaps.join('、')}。`}</p>
  <div className="rec-balance">{plan.estimates?.length?'规划剩余（≈ 为估算，提交前另核）':'平台剩余'}：常规 <b>{plan.estimates?.includes('REGULAR_SUBMISSION')&&'≈'}{q.REGULAR_SUBMISSION??'待核'}</b>　SA <b>{plan.estimates?.includes('SUPER_SUBMISSION')&&'≈'}{q.SUPER_SUBMISSION??'待核'}</b>　非自有季度 <b>{q.NON_SELF_SUPER_ALPHA??'待核'}</b>　已为篮内 {plan.basket} 条预留位置</div>
  <details><summary>评分与选单规则</summary>
   <p>RA 按任务总分排序，低分列入备选，证据待补时列入复核。PPA 按质量、独立性、新覆盖、总倍率计分，今日权重为 {plan.weights.join(' / ')}。{!plan.coverage&&'季度库存不完整或已过期，暂不计覆盖。'}总倍率包含金字塔和主题加成，不考虑金字塔点亮进度。1× 或待核不加分，2× 得一半，3× 及以上得满分。SA 只按质量 60、独立性 40 计分。</p>
   <p>平台、项目、稳健性全过优先。常规和 SA 各取前 50 条做组合比较，RA 使用任务验收线，PPA 与 SA 主推荐参考线为 40 分。与篮内或同组候选缺少可比 PnL、最大绝对互相关达到 0.70 或重复表达式及设置时，不同时推荐。纯 PPA 最多一条，排在最后。</p>
  </details>
  <p className={pause?'rec-risk':'rec-result'}>{running?'正在核对账户，刷新结束后才能入篮。':summary}</p>
  <div className="rec-tabs">{Object.entries(groups).map(([key,label])=><button data-variant={label} key={key} aria-pressed={key===tab} onClick={()=>select(key)}>{label} {counts[key]}</button>)}</div>
  {!rows.length&&<p className="rec-empty">{tab==='main'?'暂无可追加的推荐。可查看备选、待复查和阻断原因，或刷新账户核对额度。':'本组暂无记录。'}</p>}
  {rows.map((x,i)=><div className="rec-line" key={x.id}>
   <div>
    <div className="rec-id">{tab==='main'&&<b>{i+1}.</b>}<button className="text" onClick={()=>detail(x.id)}>{x.id}</button> {x.route}　{x.region||'—'}　评级 {x.grade||'—'} {x.parts&&<strong>{x.priority&&x.raScorePass!==false?'优先推荐':'人工复核'} · {x.route==='RA'?raLabel(x):x.score} 分</strong>}</div>
    <div>Sharpe {fmt(x.sh)}　Fitness {fmt(x.fit)} {x.parts&&<>　{x.route==='PPA'?'PPC':'ProdCorr'} {fmt(x.corr)} {!x.sa&&`　总倍率 ${x.mult==null?'待核':`${x.mult}×${x.multSource==='calc'?'（估算）':x.multSource==='check'?'（官方）':''}`}`} {!x.sa&&plan.coverage&&`　预计新增 ${x.newFields} 字段、${x.newOps} 算子`}</>}</div>
    {x.route==='RA'?<div className="muted">{raSummary(x)}</div>:x.parts&&<div className="muted">质量 {x.parts[0]}　独立性 {x.parts[1]} {!x.sa&&`　覆盖 ${x.parts[2]}　倍率 ${x.parts[3]}`}</div>}
    {x.reason&&<div className="rec-risk">{x.reason}</div>}
    {x.warnings?.map((w,j)=><div className="rec-risk" key={j}>{w}</div>)}
    <div className="muted">平台 {x.verdicts.platform||'UNKNOWN'}　项目 {x.verdicts.project||'UNKNOWN'}　稳健性 {x.verdicts.robustness||'UNKNOWN'}</div>
   </div>
   <div className="rec-actions">
    {tab==='main'&&<button className="blue" disabled={pending||running||home.basket.some(b=>b.id===x.id)} onClick={()=>act(()=>add(x.id))}>加入篮子</button>}
    {['review','materials','blocked','alternatives'].includes(tab)&&<button disabled={pending} onClick={()=>act(()=>check([x.id],x.reason?.includes('PnL')?'pnl':'check'))}>{x.reason?.includes('PnL')?'补取 PnL':'重新终验'}</button>}
    {tab==='alternatives'&&<button className="text" onClick={()=>detail(x.id)}>查看详情</button>}
    <button className="text" disabled={pending} onClick={()=>act(()=>manage(tab==='skipped'?'recommendRestore':'recommendSkip',{id:x.id}))}>{tab==='skipped'?'恢复推荐':'今日跳过'}</button>
   </div>
  </div>)}
  {counts[tab]>rows.length&&<p className="muted">仅展示前 {rows.length} 条，全部候选可在 Alpha 中心查看。</p>}
 </section>
}
