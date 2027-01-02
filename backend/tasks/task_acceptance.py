"""Hub owns acceptance. Executors only reserve work and supply result IDs."""
import json
import gzip
from datetime import datetime, timezone
from pathlib import Path
from backend.research import ra_score
from backend.storage import storehub as store
import logging
import math
import time
from collections import Counter
from itertools import combinations

from fastapi import HTTPException

from backend.api import hub as h
from backend.platform import verification as verify
from backend.tasks import mining_feedback as feedback
from backend.storage.storehub import connect, event, get, js, now, valid, ACCOUNT, ingest


def setup(c):
    feedback.setup(c)
    c.execute("""create table if not exists task_result(
        task_id text,id text,reported text,primary key(task_id,id))""")
    c.execute("""create table if not exists task_batch_slot(
        task_id text,batch text,n integer,received integer default 0,primary key(task_id,batch))""")
    c.execute("""create table if not exists task_score(
        task_id text primary key,summary text,accepted text)""")


def rules(raw):
    if not isinstance(raw,dict):raise HTTPException(422,'请填写验收条件')
    r={k:v for k,v in raw.items() if v not in ('',None)}
    if set(r)-set('goal route region category universe theme grade atom target budget delay fields operators mult corr dispatch_until'.split()):
        raise HTTPException(422,'含未支持的验收条件，请核对字段')
    if 'dispatch_until' in r:
        if r.get('goal','candidates')!='candidates' or 'budget' in r or r.get('route','RA')!='RA':
            raise HTTPException(422,'连续停派时间仅适用于无预算的 RA 候选任务')
        try:
            deadline=datetime.fromisoformat(r['dispatch_until'])
            if deadline.tzinfo is None:raise ValueError()
        except (ValueError,TypeError):
            raise HTTPException(422,'停派时间须含时区')
    r.setdefault('goal','candidates')
    r.setdefault('route','RA')
    if r['goal'] not in ('candidates','pyramid','coverage') or r['route'] not in ('RA','PPA','SA_OWN','SA_NOT_OWN'):
        raise HTTPException(422,'目标或路线无效')
    for k in ('region','category','theme','grade','universe'):
        if k in r:r[k]=str(r[k]).strip().upper()
    if r.get('grade') not in (None,'S','A','B'):raise HTTPException(422,'评级请选择 S、A 或 B')
    r['atom']=r.get('atom') in (True,'on')
    for k in ('target','budget','delay','fields','operators','mult','corr'):
        if k not in r:continue
        try:v=float(r[k])
        except (TypeError,ValueError):raise HTTPException(422,'请检查数值条件')
        if not math.isfinite(v) or v<0 or (k not in ('corr','mult') and not v.is_integer()):
            raise HTTPException(422,'请检查数量和阈值')
        r[k]=v if k in ('corr','mult') else int(v)
    if r.get('target',0)<1 or r.get('delay',0) not in (0,1):
        raise HTTPException(422,'请填写目标数量和有效 Delay')
    if 'budget' in r and r['budget']<r['target']:
        raise HTTPException(422,'预算应覆盖目标，留空则不限')
    if not 0<r.get('corr',1)<=1:raise HTTPException(422,'相关性上限须在 0 到 1 之间')
    if r['goal']=='pyramid' and not (r.get('region') and 'delay' in r and r.get('category')):
        raise HTTPException(422,'金字塔目标需指定地区、Delay 和数据类别')
    if r['goal']=='coverage' and not (r.get('fields') or r.get('operators')):
        raise HTTPException(422,'请指定新增字段或算子数量')
    if r['goal']!='coverage' and (r.get('fields') or r.get('operators')):
        raise HTTPException(422,'新增字段和算子条件适用于覆盖任务')
    if r['route'].startswith('SA') and (r['goal']!='candidates' or r['atom'] or any(r.get(k) for k in ('category','grade','theme','mult'))):
        raise HTTPException(422,'SA 支持候选数量、地区、Delay、Universe 和 PC 条件')
    return r


def pyramid(c,r):
    base,at=h._base_pyramids(c)
    threshold=h.cfg['pyramid_completion']['min_alpha_count']
    matrix=h.analytics.pyramid_matrix(c,base,threshold=threshold)
    cell=next((cell for row in matrix['rows'] if not row['pinned'] and row['category'].upper()==r['category']
               for cell in row['cells'] if cell['region']==r['region'] and cell['delay']==r['delay']),{})
    effective=cell.get('effective',0)
    return dict(effective=effective,threshold=threshold,gap=max(0,threshold-effective),
                lit=bool(cell.get('lit')),start=matrix['start'],end=matrix['end'],at=at)


def managed(c,i):
    row=c.execute('select * from task where id=? and mirror=0',(i,)).fetchone()
    if not row:raise HTTPException(404,'Hub 任务不存在')
    r=json.loads(row['body']).get('acceptance')
    if not r:raise HTTPException(409,'该任务按普通研究任务管理')
    return dict(row),r


def match(c,a,r,item):
    i=a['id']
    if a['route'] in ('RA','PPA'):
        item.update(store.complexity(a['code'], verify.cfg['execution']))
    if a['route']=='RA' and a['submitted']:
        item.update(ra_score.for_row(c,a,verify.cfg))
    if a['submitted']:return '已提交'
    if a['stage'] in ('RETIRED','PARKED','SUBMITTED') or a['flag'] in ('暂搁','待优化','待复查'):return '已淘汰、停放或待复查'
    if a['route']!=r['route']:return '路线不符'
    if item.get('operatorBlocked'):
        return 'Genius 算子待核' if item['ops'] is None else 'Genius 算子超限'
    if a['route']=='RA':
        failures=verify.research_status.metric_failures(a,verify.cfg)
        if failures:return 'RA 粗筛：'+'、'.join(failures)
    if not a['code'] or not a['fp']:return '待补表达式和设置'
    st=json.loads(a['settings'] or '{}')
    if any(k in r and st.get(k)!=r[k] for k in ('region','delay','universe')):return '地区、Delay 或 Universe 不符'
    decision=get(c,'decision:'+i,{})
    outcome=c.execute('select * from pc_outcome where id=? and route=?',(i,a['route'])).fetchone()
    if outcome and outcome['discarded']:
        return 'SC 超限' if get(c,'rejectedSC:'+i,{}).get('route')==a['route'] else 'PC 超限'
    item['grade']=(outcome and outcome['grade']) or decision.get('grade') or a['grade']
    item['corr']=outcome['pc'] if outcome else decision.get('ppc' if a['route']=='PPA' else 'pc')
    local=verify.local_signals(c,i).get(i) if outcome or a['route']=='PPA' else None
    if not local and (decision.get('verdicts') or {}).get('platform')=='FAIL':return '官方终验失败'
    if a['route']=='RA':
        # A rescreen promotes correlated rows directly, so retain the original audit as proof.
        screen=c.execute("""select s.phase,sc.reason,
                exists(select 1 from screen_audit u where u.id=s.id and u.reason='passed')
                  or (s.phase in ('CORRELATED','PLATFORM') and exists(
                      select 1 from screen_log l where l.id=s.id and l.reason='passed')) screened
                from screen_result s left join screen_current sc using(id)
                where s.id=? and s.representative=s.id""",(i,)).fetchone()
        if not screen:
            row=c.execute('select reason from screen_current where id=?',(i,)).fetchone()
            return {'period':'分期检查未通过或待核','inactive_years':'有效年份不足',
                    'missing_records':'待补年度或PnL','history_unknown':'历史待核',
                    'same_group':'同族待复筛','correlation':'相关性未通过'}.get(row[0] if row else None,'待粗筛通过')
        if not screen['screened']:
            # Earlier task reports queued checks before screening, leaving no pass audit.
            if screen['phase']!='PLATFORM' or screen['reason'] not in ('queried_unresolved','PLATFORM',None):
                return '待粗筛通过'
            if verify.signal_status(c,a,decision)[1]:return '待粗筛通过'
            item['basis']='platform'
        if not outcome or outcome['pc'] is None or outcome['pc']>=.7:return '待 PC 达标'
        snapshot=c.execute('select body from screen_snapshot where id=?',(i,)).fetchone()
        details=json.loads(snapshot[0]) if snapshot else {}
    elif local:
        snapshot=c.execute('select body from screen_snapshot where id=?',(i,)).fetchone()
        details=json.loads(snapshot[0]) if snapshot else {}
        item['corr']=local.get('pc',local.get('ppc'))
    else:
        if c.execute("select 1 from jobs where id=? and kind in ('details','check','pc') and state='QUEUED'",(i,)).fetchone():
            return '等待官方查询'
        ev={x['kind']:x for x in c.execute("select * from evidence where id=? and kind in ('details','check','pc')",(i,))}
        for k in ('details','check'):
            if k not in ev or ev[k]['state']!='COMPLETE':return '待补官方证据'
            if not verify.current_evidence(k,ev[k]['at'],get(c,'poolChange','')):return '证据过期或提交池变化'
            env=json.loads(ev[k]['body'])
            if env.get('http_status')!=200 or env.get('state')!='COMPLETE':return '官方回执待复查'
            if ev[k]['at']>(decision.get('at') or ''):return '待官方终验'
            if k=='check' and not verify.extract_checks(env.get('body')):return '官方回执待复查'
        details=json.loads(ev['details']['body']).get('body') or {}
        if not verify.target_matches(a,details):return '账户、表达式或状态不符'
        if a['route'].startswith('SA'):
            pair=json.loads(a['code'])
            code=lambda x:x.get('code') if isinstance(x,dict) else x
            if st!=details.get('settings') or [code(p) for p in pair]!=[code(details.get(k)) for k in ('selection','combo')]:return 'SA 目标不符'
        _,problem=verify.signal_status(c,a,decision)
        if problem:return problem.get('message') or '待官方终验'
        report=decision.get('report') or {}
        if (decision.get('verdicts') or {}).get('platform')!='PASS' or report.get('alpha_id',i)!=i or report.get('route')!=a['route'] or (report.get('platform') or {}).get('state')!='PASS':
            return '待官方终验'
    item['passed']=True
    if a['route']=='RA':
        item.update(ra_score.for_row(c,a,verify.cfg))
        if item['raScorePass'] is None:
            if 'PnL' in item['raScoreReason'] and not c.execute("select 1 from jobs where id=? and kind='pnl'",(i,)).fetchone():
                verify.enqueue(c,i,pnl=True)
            return 'RA 评分待核 · '+item['raScoreReason']
        if not item['raScorePass']:return 'RA 低于验收线 · 保留候选'
    if r.get('dispatch_until'):
        evidence=c.execute("select at,state,body from evidence where id=? and kind='check'",(i,)).fetchone()
        if not evidence or not verify.current_evidence('check',evidence['at'],get(c,'poolChange','')):
            if not c.execute("select 1 from jobs where id=? and kind='check' and state in ('QUEUED','UNKNOWN','MATERIALS','FAILED')",(i,)).fetchone():
                verify.enqueue(c,i)
            return '待官方终验'
        env=json.loads(evidence['body'] or '{}')
        if (evidence['state']!='COMPLETE' or env.get('state')!='COMPLETE' or env.get('http_status')!=200
            or not verify.extract_checks(env.get('body')) or decision.get('at','')<evidence['at']
            or (decision.get('verdicts') or {}).get('platform')!='PASS'
            or ((decision.get('report') or {}).get('platform') or {}).get('state')!='PASS'):
            return '终验未通过或待核'
        item['verified']=True
    if r.get('grade') and item['grade'] not in list('SAB')[:'SAB'.index(r['grade'])+1]:return '评级未达标'
    if 'corr' in r and (item['corr'] is None or item['corr']>=r['corr']):return '相关性缺失或超限'
    if r['atom'] and 'SINGLE_DATA_SET' not in str(details.get('classifications')):return '非 ATOM'
    info=json.loads(a['mult_info'] or '{}')
    if r.get('mult') and (a['mult'] is None or a['mult']<r['mult']):return '倍率未达标'
    if r.get('theme') and not any(r['theme'] in (str(x.get('id')).upper(),str(x.get('name')).upper()) for x in info.get('themes',[]) if isinstance(x,dict)):
        return '主题不符'
    if r.get('category'):
        cats={p['cat'] for p in h._extract_pyramids({},details,{},({},3))}
        if not cats:cats={p['cat'] for p in h._extract_pyramids({}, {},info,({},3))}
        if r['category'] not in cats or len(cats)>2:return '金字塔不匹配或超过两塔'
    return '达标'


def independent(c,items,threshold,anchors):
    if not items:return []
    seq={}
    for item in items+[dict(id=i) for i in anchors]:
        i=item['id']
        points=h.analytics.slice_pnl_window(h.series(c,i),4)
        if not points and not c.execute("select 1 from jobs where id=? and kind='pnl'",(i,)).fetchone():
            verify.enqueue(c,i,pnl=True)
        daily={(a[0],b[0]):(b[1]-a[1])/20000000 for a,b in zip(points,points[1:])}
        if len(daily)<30 or not all(map(math.isfinite,daily.values())) or len(set(daily.values()))<2:
            item['reason']='待补有效 PnL'
            continue
        seq[i]=daily
    pairs=h.analytics.vectorized_corrs(seq,seq,same_ids=True,digits=None) if seq else []
    measured={frozenset((a,b)):v for a,b,v,_ in pairs}
    for item in items:
        i=item['id']
        if i not in seq:continue
        conflicts=[]
        for j in anchors:
            v=measured.get(frozenset((i,j)))
            if v is None or abs(v)>=threshold:
                conflicts.append(dict(id=j,corr=v))
        if conflicts:
            item['conflicts']=conflicts
            item['reason']='与已提交候选互相关超限' if any(x['corr'] is not None for x in conflicts) else '待补已提交候选互相关'
    eligible=[x for x in items if x['reason']=='达标']
    # Missing comparisons block joint selection; keep them separate from measured evidence.
    blockers=[[a,b,threshold] for a,b in combinations([x['id'] for x in eligible],2) if frozenset((a,b)) not in measured]
    selected=h.analytics.solve_mis(eligible,pairs+blockers,threshold=threshold)['selected']
    for item in eligible:
        i=item['id']
        if i in selected:continue
        conflicts=[]
        for j in selected:
            v=measured.get(frozenset((i,j)))
            if v is None or abs(v)>=threshold:
                conflicts.append(dict(id=j,corr=v))
        item['conflicts']=conflicts
        item['reason']='候选互相关超限' if any(x['corr'] is not None for x in conflicts) else '互相关共同样本不足'
    return selected


def evaluate(c,i,include=False):
    t,r=managed(c,i)
    prev=c.execute('select * from task_score where task_id=?',(i,)).fetchone()
    accepted=set(json.loads(prev['accepted'])) if prev else set()
    state=t['state']
    tally=Counter()
    ids=[]
    seen=set()
    submitted=[]
    anchors=[]
    details=[]
    fields,ops=set(),set()
    dispatched=store.dispatched_ids(c)
    for row in c.execute(h.prefix+' join task_result tr on tr.id=a.id where tr.task_id=? order by tr.reported,a.id',(i,)):
        a=dict(row)
        item=dict(id=a['id'],route=a['route'],region=a['region'],mult=a['mult'],sh=a['sh'])
        reason='已发送提交 · 见提交回执' if a['id'] in dispatched and not a['submitted'] else match(c,a,r,item)
        if r['route']=='RA' and a['id'] in accepted and 'raScore' not in item:
            item.update(ra_score.for_row(c,a,verify.cfg))
        if reason=='达标':
            if a['fp'] and a['fp'] in seen:reason='重复表达式与设置'
            else:
                seen.add(a['fp'])
                ids.append(a['id'])
                if r['goal']=='coverage':
                    f,o=h.coverage.features(a['code'])
                    fields.update(f)
                    ops.update(o)
        if a['submitted'] and a['submitted']!='UNKNOWN' and (json.loads(a['asset'] or '{}').get('status')=='ACTIVE'):
            if a['id'] in accepted and (r['route']!='RA' or item.get('raScorePass')):submitted.append(a['id'])
            if a['route']==r['route'] and a['region']==r.get('region'):anchors.append(a['id'])
        item['reason']=reason
        tally[reason]+=1
        details.append(item)
    reserved=c.execute('select coalesce(sum(n),0) from task_batch_slot where task_id=?',(i,)).fetchone()[0]
    used=max(reserved,len(details))
    goal=r['goal']
    tower=pyramid(c,r) if goal=='pyramid' else None
    until=r.get('dispatch_until')
    priorities={x['id']:x.get('operatorPenalty',0) for x in details}
    if tower:
        threshold=.5 if r['route']=='PPA' else .7
        tower['pairLimit']=threshold
        ids=independent(c,[x for x in details if x['reason']=='达标'],threshold,anchors)
        tally=Counter(x['reason'] for x in details)
    scores={x['id']:x['raScore'] for x in details if x.get('raScore') is not None}
    ids.sort(key=lambda k:-scores[k] if k in scores else priorities[k])
    count=len(ids)+(len(submitted) if until or r['route']=='RA' else 0)
    target=r['target']
    budget=r.get('budget')
    met=count>=target
    inventory_ok=True
    if goal=='coverage':
        inv=get(c,'inventory',{})
        inventory_ok=bool(inv.get('complete') and inv.get('quarter')==h.coverage._quarter_bounds()[0])
        fields.difference_update(inv.get('used_fields',[]))
        ops.difference_update(inv.get('used_operators',[]))
        met=met and inventory_ok and len(fields)>=r.get('fields',0) and len(ops)>=r.get('operators',0)
    expired=bool(until and datetime.now(timezone.utc)>=datetime.fromisoformat(until))
    if until:
        if t['state']!='DONE':accepted.update(ids)
        if met:state='DONE'
        elif expired:state='EXPIRED'
    elif not until and state in ('ACTIVE','AWAIT_SUBMIT','BUDGET','HANDOFF'):
        if met:accepted.update(ids)
        if tower and tower['lit'] and (r['route']!='RA' or met):state='DONE'
        elif not tower and len(submitted)>=target:state='DONE'
        elif met or (not tower and state=='AWAIT_SUBMIT' and r['route']!='RA'):state='AWAIT_SUBMIT'
        elif budget is not None and used>=budget:state='BUDGET'
        elif state=='AWAIT_SUBMIT':state='ACTIVE'
    if state!=t['state']:
        c.execute('update task set state=?,rev=rev+1,updated=? where id=?',(state,now(),i))
        event(c,'Hub 验收',i,dict(state=state,count=count,submitted=submitted,target=target,accepted=sorted(accepted)))
    summary=dict(state=state,rev=t['rev']+int(state!=t['state']),target=target,qualified=count,
                 verified=sum(bool(x.get('verified')) for x in details),reported=len(details),checked=sum(bool(x.get('passed')) for x in details),
                 used=used,budget=budget,remaining=None if budget is None else max(0,budget-used),
                 stop=expired or state!='ACTIVE',dispatch_until=until,expired=expired,met=met,ids=ids,submitted=submitted,reasons=dict(tally),
                 shortfall=max(0,target-count),accepted=sorted(accepted),
                 pyramid=tower,fields=len(fields),operators=len(ops),inventory_ok=inventory_ok)
    if r['route'] in ('RA','PPA'):
        execution=verify.cfg['execution']
        summary['operatorPolicy']=dict(method='Genius · 每条去重，排除 ts_backfill 和 group_backfill',
            limit=execution['max_distinct_operators'], penalties=execution['signal_hygiene']['ra_operator_penalty'],
            penalized=sum(bool(priorities.get(k)) for k in ids),
            blocked=sum(bool(x.get('operatorBlocked')) for x in details))
    if r['route']=='RA':
        summary['operatorPolicy'].update(minScore=ra_score.minimum(verify.cfg),
            below=sum(x.get('raScorePass') is False for x in details),
            pending=sum('raScoreReason' in x for x in details))
        history=(json.loads(prev['summary']).get('historicalAccepted') if prev and t['state']=='DONE' else None)
        summary['historicalAccepted']=history if history is not None else summary['accepted']
        summary['historicalOverLine']=sum(x.get('raScorePass') is True and x['id'] in summary['historicalAccepted'] for x in details)
        summary['accepted']=sorted(accepted.intersection(ids+submitted))
    if until:
        summary['validated']=time.time()
        summary['feedback']=feedback.summary(c,i,len(details),details)
        if summary['feedback']['blocked']:summary['stop']=True
    raw=js(summary)
    if not prev or prev['summary']!=raw:
        c.execute('insert or replace into task_score values(?,?,?)',(i,raw,js(sorted(accepted))))
    if include:summary['candidates']=details
    return summary


def owner(c,b):
    t,r=managed(c,b.get('task_id'))
    if not t['owner'] or t['owner']!=b.get('actor'):raise HTTPException(409,'请使用当前任务认领身份')
    return t,r


def reserve(c,b):
    t,r=owner(c,b)
    i=t['id']
    batch=b.get('batch')
    n=b.get('n')
    if not valid(batch) or type(n)!=int or n<1:raise HTTPException(422,'批次标识或数量无效')
    # During a burst only reservations change. Reuse a recent validation
    # until a result, review, ownership change or deadline invalidates it.
    p=None
    if r.get('dispatch_until') and t['state']=='ACTIVE' and datetime.now(timezone.utc)<datetime.fromisoformat(r['dispatch_until']):
        cached=c.execute('select summary from task_score where task_id=?',(i,)).fetchone()
        if cached:
            snapshot=json.loads(cached[0])
            if (snapshot['rev']==t['rev'] and 0<=time.time()-snapshot.get('validated',0)<3
                and snapshot['reported']==c.execute('select count(*) from task_result where task_id=?',(i,)).fetchone()[0]):
                p=snapshot
    if p is None:p=evaluate(c,i)
    if p['stop']:return dict(p,allowed=False)
    slot=c.execute('select * from task_batch_slot where task_id=? and batch=?',(i,batch)).fetchone()
    if slot:
        from backend.tasks import mining_watch
        if r['route']=='RA' and mining_watch.retry_reservation(c,i,t['owner'],slot,n):
            return dict(p,allowed=True,reused=True)
        return dict(p,allowed=False,message='批次已登记，禁止重复派发')
    if p['remaining'] is not None and n>p['remaining']:return dict(p,allowed=False,message='请缩小批次至剩余预算')
    c.execute('insert into task_batch_slot(task_id,batch,n) values(?,?,?)',(i,batch,n))
    if not r.get('dispatch_until'):return dict(evaluate(c,i),allowed=True)
    p['used']=c.execute('select sum(n) from task_batch_slot where task_id=?',(i,)).fetchone()[0]
    c.execute('update task_score set summary=? where task_id=?',(js(p),i))
    return dict(p,allowed=True)


def link(c,t,i,batch=None,family=None):
    if c.execute('select 1 from task_result where task_id=? and id=?',(t['id'],i)).fetchone():return False
    if batch:
        if not c.execute("""update task_batch_slot set received=received+1
                where task_id=? and batch=? and received<n""",(t['id'],batch)).rowcount:
            raise HTTPException(409,'未登记批次或结果数量超过批次额度')
    else:
        p=evaluate(c,t['id'])
        if p['stop']:raise HTTPException(409,'任务已停止派发，仅接收已登记批次的回执')
        c.execute('insert into task_batch_slot values(?,?,1,1)',(t['id'],'report:'+i))
    feedback.record(c,t,i,batch,family)
    c.execute('insert into task_result values(?,?,?)',(t['id'],i,now()))
    return True


def collect(c,b):
    t,r=owner(c,b)
    if not valid(b.get('batch')):raise HTTPException(422,'缺少批次标识')
    for doc in b.get('results',[]):
        i=doc.get('id')
        if not valid(i) or doc.get('author')!=ACCOUNT or doc.get('dateSubmitted'):raise HTTPException(422,'回测身份或状态不符')
        if doc.get('type')!=('SUPER' if r['route'].startswith('SA') else 'REGULAR'):
            raise HTTPException(422,'回测类型与任务不匹配')
        existing=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if existing and existing['fp'] and not verify.target_matches(dict(existing),doc):
            raise HTTPException(409,'已有 Alpha 的内容或提交状态与回传结果不符')
        if not link(c,t,i,b['batch'],b.get('family')):continue
        ingest(c,dict(doc,route=r['route']),'Hub task:'+t['id'],batch_route=r['route'])
        h.multcalc.refresh_one(c,i,doc)
        # RA waits for incremental native history checks.
        if r['route']=='RA':continue
        row=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if row and not row['submitted'] and row['stage'] not in ('PARKED','RETIRED') and row['gate_pass']:
            verify.enqueue(c,i)
    return evaluate(c,t['id'])


def reconcile_batches():
    """Link archived runner receipts missed by the live callback, without replaying simulations."""
    with connect() as c:
        slots={(r['task_id'],r['batch']):r['n'] for r in c.execute("""select b.* from task_batch_slot b
            join task t on t.id=b.task_id where t.mirror=0 and b.received<b.n and length(b.batch)=64
            and t.state in ('ACTIVE','BUDGET','HANDOFF','AWAIT_SUBMIT')""")}
        if not slots:return 0
        roots=[(Path(r[0])/'runs').resolve() for r in c.execute('select path from sources')]
        files=c.execute("""select path,digest from files where substr(path,-69,64) in
            (select value from json_each(?)) and substr(path,-5)='.json'""",(js([b for _,b in slots]),)).fetchall()
    added=0
    for path,digest in files:
        try:
            if not digest or not any(Path(path).resolve().is_relative_to(root) for root in roots):continue
            raw=gzip.decompress((store.DATA/'objects'/digest[:2]/(digest+'.gz')).read_bytes())
            if store.sha(raw)!=digest:continue
            doc=json.loads(raw)
            meta=doc.get('metadata') or {}
            tid,batch=meta.get('hub_task_id'),doc.get('batch_key')
            if (tid,batch) not in slots or Path(path).stem!=batch or len(doc.get('payload',[]))!=slots[tid,batch]:continue
            key='batch_receipt:'+tid+':'+batch
            with connect() as c:
                if get(c,key)==digest:continue
                c.execute('begin immediate')
                t,r=owner(c,dict(task_id=tid,actor=meta.get('hub_actor')))
                linked=[]
                unmatched=[]
                for result in doc['alpha_results']:
                    if result.get('status')!='COMPLETE':continue
                    detail=result.get('details') or {}
                    i=detail.get('id')
                    a=c.execute('select * from alpha where id=?',(i,)).fetchone()
                    if a and a['route']=='UNCLASSIFIED' and r['route'] in ('RA','PPA') and detail.get('type')=='REGULAR':
                        c.execute('update alpha set route=? where id=?',(r['route'],i))
                        a=c.execute('select * from alpha where id=?',(i,)).fetchone()
                    if c.execute('select 1 from task_result where task_id=? and id=?',(tid,i)).fetchone():continue
                    if not a or a['submitted'] or a['route']!=r['route'] or not verify.target_matches(dict(a),detail):
                        unmatched.append(i)
                        continue
                    if a['route'].startswith('SA') and (json.loads(a['settings'])!=detail.get('settings') or
                            json.loads(a['code'])!=[detail.get('selection'),detail.get('combo')]):
                        unmatched.append(i)
                        continue
                    if link(c,t,i,batch,meta.get('family')):linked.append(i)
                if unmatched:
                    if get(c,key+':pending')!=unmatched:
                        event(c,'批次目标待核',tid,dict(batch=batch,ids=unmatched))
                        store.put(c,key+':pending',unmatched)
                    if not linked:continue
                else:
                    store.put(c,key,digest)
                    c.execute('delete from kv where k=?',(key+':pending',))
                event(c,'批次回执对账',tid,dict(batch=batch,added=linked,failed=len(doc.get('failures') or [])))
            added+=len(linked)
            if linked:refresh_task(tid)
        except (ValueError,KeyError,TypeError,AttributeError,OSError,EOFError,HTTPException):
            logging.exception('批次回执对账失败 %s',Path(path).name)
    return added


def refresh_task(i):
    def run(attempt):
        with connect() as c:
            c.execute('begin immediate' if attempt else 'begin')
            return evaluate(c,i)
    return store.retry_local(run)


def monitor():
    while True:
        try:
            with connect() as c:
                ids=[x[0] for x in c.execute("""select id from task where mirror=0
                    and state in ('ACTIVE','AWAIT_SUBMIT','BUDGET','HANDOFF')
                    and json_type(body,'$.acceptance')='object'""")]
            for i in ids:
                try:
                    refresh_task(i)
                except Exception:logging.exception('任务验收失败 %s',i)
        except Exception:logging.exception('任务扫描失败')
        time.sleep(15)
