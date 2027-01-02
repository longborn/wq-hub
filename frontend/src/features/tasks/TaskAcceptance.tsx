import {raLabel} from '../../raScore'
import React,{useState} from 'react'

export function TaskRules({matrix}){
 const [goal,setGoal]=useState(''),[route,setRoute]=useState('RA')
 const tower=goal==='pyramid',sa=route.startsWith('SA')
 const cats=(matrix?.rows||[]).filter(x=>!x.pinned)
 return <section className="task-rules">
  <label>验收方式<select name="ac_goal" value={goal} onChange={e=>{setGoal(e.target.value);setRoute('RA')}}>
   <option value="">普通任务 · 手动完成</option>
   <option value="candidates">自动验收 · 达标候选</option>
   <option value="pyramid">自动验收 · 点亮金字塔</option>
   <option value="coverage">自动验收 · Genius 新增覆盖</option>
  </select></label>
  {goal&&<>
   <div className="rule-grid">
    <label>路线<select name="ac_route" value={route} onChange={e=>setRoute(e.target.value)}>
     <option>RA</option><option>PPA</option>
     {goal==='candidates'&&<><option value="SA_OWN">Own SA</option><option value="SA_NOT_OWN">Not Own SA</option></>}
    </select></label>
    <label>达标候选数<input name="ac_target" type="number" min="1" required defaultValue="1"/></label>
    <label>回测预算（可选）<input name="ac_budget" type="number" min="1" placeholder="留空不限"/></label>
    <label>地区<input name="ac_region" placeholder={tower?'例如 EUR':'不限'} required={tower}/></label>
    <label>Delay<select name="ac_delay" required={tower}><option value="">不限</option><option>0</option><option>1</option></select></label>
    <label>Universe<input name="ac_universe" placeholder="不限"/></label>
    <label>{route==='PPA'?'PPC':'PC'} 小于<input name="ac_corr" type="number" min="0.0001" max="1" step="any" placeholder="按官方终验"/></label>
    {!sa&&<>
     <label>最低评级<select name="ac_grade"><option value="">不限</option><option>S</option><option>A</option><option>B</option></select></label>
     <label>最低倍率<input name="ac_mult" type="number" min="0" step="any" placeholder="不限"/></label>
     <label>数据类别<input name="ac_category" list="task-cats" required={tower} placeholder={tower?'例如 ANALYST':'不限'}/></label>
     <datalist id="task-cats">{cats.map(x=><option key={x.category} value={x.category}/>)}</datalist>
     <label>主题<input name="ac_theme" placeholder="主题 ID 或全名"/></label>
     <label><input type="checkbox" name="ac_atom"/> 只计 ATOM</label>
    </>}
    {goal==='coverage'&&<><label>新增字段<input name="ac_fields" type="number" min="0"/></label><label>新增算子<input name="ac_operators" type="number" min="0"/></label></>}
   </div>
   <small>未提交候选通过本地筛查且{route==='PPA'?' PPC 达标':' PC < 0.7'}后参与验收。{route==='RA'?'RA 还需达到总分验收线（默认 65 分），低分保留在候选池。':''}达标后停挖，由你逐条审核提交。{tower?'点亮按当季有效提交数核实。':''}创建后锁定条件。</small>
  </>}
 </section>
}

export function TaskScore({task,refresh,detail,check}){
 const p=task.progress
 if(!p)return null
 const r=task.body.acceptance
 return <section className="task-rules">
  <div className="between"><strong>{task.state==='EXPIRED'?'到期未达标':task.state==='DONE'?'已完成':task.state==='READY'?'等待认领':task.state==='AWAIT_SUBMIT'?'已停挖 · 等待人工提交':task.state==='BUDGET'?'预算已用完 · 停止新批次':p.stop?'已暂停':p.runner?.label||'允许派单'}</strong><button onClick={refresh}>刷新验收</button></div>
  {p.runner&&!p.stop&&<p>{p.runner.auto?'自动续接 · ':''}在途 {p.runner.running} 批 · 排队 {p.runner.queued} 批 · 待取回 {p.runner.fetch} 批 · 心跳检查 {new Date(p.runner.at).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})}</p>}
  {task.state==='DONE'&&p.historicalAccepted&&<p>历史验收 {p.historicalAccepted.length} 条 · 按现行总分过线 {p.historicalOverLine} 条 · 当前计数另核候选状态和独立性</p>}
  <p>{r.route} · {r.region||'全部地区'} {r.delay!=null?'D'+r.delay:''} {r.category||''} · {p.pyramid?'独立候选':'达标'} {p.qualified} / {p.target}</p>
  {p.dispatch_until && <p>官方终验通过 {p.verified} · 同族择优及互相关在提交推荐时检查 · 还差 {p.shortfall} 条<br/>达标即停派，最晚 {new Date(p.dispatch_until).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})}（北京时间）停派，继续接收在途结果。</p>}
  {p.operatorPolicy?.minScore!=null&&<p>RA 总分 ≥ {p.operatorPolicy.minScore} 分才计入任务 · 低分 {p.operatorPolicy.below} 条 · 待核 {p.operatorPolicy.pending} 条 · 低分保留在候选池</p>}
  {p.operatorPolicy&&<p>{p.operatorPolicy.method} · 上限 {p.operatorPolicy.limit} 种 · {Object.entries(p.operatorPolicy.penalties).map(([n,v])=>n+' 种扣 '+v+' 分').join('，')} · 达标中扣分 {p.operatorPolicy.penalized} 条 · 超限或待核 {p.operatorPolicy.blocked} 条</p>}
  {p.feedback&&<section>
    <strong>{p.feedback.blocked?'等待 Agent 复盘':p.feedback.due?'请边跑边复盘':'本轮反馈'} · 新增 {p.feedback.new} 条</strong>
    <p>每 {p.feedback.interval} 条复盘 · 距复盘停派余 {p.feedback.remaining} 条回执 · 近期样本 {p.feedback.sample}</p>
    {p.feedback.last&&<p>上轮调整：{p.feedback.last.change} · 下一步：{p.feedback.last.next}</p>}
    <details><summary>家族反馈 · 按总分过线数、粗筛折算排序，最多展示 30 组</summary>
    {p.feedback.groups.map(g=><p key={g.family}>{g.family} · {g.n} 条 · 最高 Sharpe {g.peak} · 双达标 {g.hits} · 过线 {g.scorePass} · 低分 {g.below} · 粗筛折算 {g.adjustedHits??g.hits} · PC 超限 {g.pcFail} · {g.action}</p>)}</details>
  </section>}
  {p.pyramid?.pairLimit && <p>近四年 PnL 日差分 · 至少 30 个共同交易日 · 两两 |相关系数| &lt; {p.pyramid.pairLimit}</p>}
  <progress max={p.target} value={p.qualified} style={{width:'100%'}}/>
  <p>已预留 {p.used}{p.budget!=null && ' / '+p.budget} · 已上报 {p.reported} · {r.route==='PPA'?'筛查及 PPC 通过':'筛查及 PC 通过'} {p.checked} · 已提交 {p.submitted.length}</p>
  {p.pyramid&&<p>当季金字塔 {p.pyramid.effective} / {p.pyramid.threshold} · {p.pyramid.lit?'已点亮':'还差 '+p.pyramid.gap+' 条有效提交'}</p>}
  {r.goal==='coverage'&&<p>{p.inventory_ok?'新增字段 '+p.fields+' / '+(r.fields||0)+' · 新增算子 '+p.operators+' / '+(r.operators||0):'等待同步当季覆盖数据'}</p>}
  <div className="muted">{Object.entries(p.reasons).map(([k,n])=>k+' '+n).join(' · ')}</div>
  {p.ids.map(i=><button key={i} className="text" onClick={()=>detail(i)}>{i} ↗</button>)}
  <details><summary>候选与未达标原因（{p.reported}）</summary>
   {p.candidates.map(a=><div key={a.id} className="between"><span>{a.id} · {a.grade||'待评级'} · {a.corr??'—'}{a.raScore!=null&&' · RA '+raLabel(a)+' 分'} · {a.reason}
   {a.conflicts?.map(x=><span key={x.id}> · 与 {x.id}：{x.corr?.toFixed(4)??'样本不足'}</span>)}</span>
   {['待补官方证据','证据过期或提交池变化','待官方终验'].includes(a.reason)&&<button onClick={()=>check([a.id])}>复核</button>}</div>)}
  </details>
  <details><summary>Agent 批次绑定</summary><pre>{JSON.stringify({hub_task_id:task.id,hub_actor:task.owner||'填写认领人'},null,2)}</pre></details>
 </section>
}
