"""Local operator console: web approval for submissions, native approval for tags."""
import ctypes, secrets, threading, time, json
from backend.storage.storehub import dispatched_ids
from backend.storage.storehub import ACCOUNT, connect, get, put, now, event, valid, ingest, js, sha
from backend.platform.verification import remote, cfg, refresh_pool, fresh, ROUTES, SA_ROUTES, signal_status, prior_pass, local_signals, cooldown_until

gate=threading.Lock()
# Only the latest eligible web preview per Alpha can authorize a submission.
_preview_lock=threading.Lock()
_submissions={}
_batch_preview={}
TAG='PowerPoolSelected'
def init():
    with _preview_lock:
        _submissions.clear()
        _batch_preview.clear()
    with connect() as c:
        c.execute("""create table if not exists intents(
            ref text primary key,id text,action text,at text,state text,body text,reason text)""")
        c.execute("update intents set state='UNCERTAIN' where state='DISPATCHING'")
        c.execute("update intents set state='EXPIRED' where state='PREVIEW'")
        c.executemany('delete from basket where id=?',[(i,) for i in dispatched_ids(c)])
        c.execute("delete from basket where id in (select id from alpha where submitted is not null and submitted!='UNKNOWN')")
        c.execute("create unique index if not exists one_pending on intents(id) where state in ('PREVIEW','DISPATCHING','UNCERTAIN')")

def current(i):
    r=remote('/alphas/'+i)
    r.raise_for_status()
    x=r.json()
    if x.get('id')!=i or x.get('author')!=ACCOUNT:raise ValueError('账户或目标不一致')
    return x

def _has_intents(c):
    return bool(c.execute("select 1 from sqlite_master where type='table' and name='intents'").fetchone())

def receipt_message(c,row):
    event_row=c.execute("select body from events where kind='回执' and target=? order by seq desc limit 1",(row['ref'],)).fetchone()
    receipt=json.loads(event_row[0]) if event_row else {}
    status=receipt.get('status')
    response=f'HTTP {status}' if status else '未记录 HTTP 响应'
    if row['reason'] and row['reason'].startswith(response):return row['reason']
    if receipt.get('message'):response+=' · '+receipt['message']
    action={'submit':'提交','add':'添加标签','remove':'移除标签'}.get(row['action'],row['action'])
    return f"{row['id']} {action} · {response} · {row['reason']}"

def response_message(res):
    try:body=res.json()
    except ValueError:return ''
    if not isinstance(body,dict):return ''
    return next((body[k][:300] for k in ('message','detail','error','status') if isinstance(body.get(k),str)),'')

def super_snapshot(body):
    return {k:body.get(k) for k in ('id','type','author','name','selection','combo','settings')}

def _submission_alerts(c,a,d,problem):
    """Detect submission pitfalls inspired by BrainAuto: Pure PPA lockout and 0-tower / >2-tower alerts."""
    alerts=[]
    pure_ppa=False
    towers=[]
    route=a.get('route') or ''
    if route in SA_ROUTES or route not in ROUTES:
        return alerts,pure_ppa,towers
    i=a['id']
    check_row=c.execute("select body from evidence where id=? and kind='check' and state='COMPLETE'",(i,)).fetchone()
    details_row=c.execute("select body from evidence where id=? and kind='details' and state='COMPLETE'",(i,)).fetchone()
    check_body=(json.loads(check_row[0]).get('body') or {}) if check_row else {}
    details_body=(json.loads(details_row[0]).get('body') or {}) if details_row else {}
    from lib.gates import extract_checks
    from backend.research import multiplier as multcalc
    checks=extract_checks(check_body) or extract_checks(details_body)
    metrics=details_body.get('is') or {}
    sharpe=metrics.get('sharpe') if metrics.get('sharpe') is not None else a.get('sh')
    settings=a.get('settings')
    if isinstance(settings,str):
        try:settings=json.loads(settings or '{}')
        except Exception:settings={}
    if route=='PPA':
        ra_gate=multcalc.evaluate_checks_gate(checks,'RA',sharpe,False)
        if ra_gate is None:
            ra_gate=multcalc.numeric_gate_pass({**a,'route':'RA','eligible':0,'sh':sharpe,'fit':metrics.get('fitness',a.get('fit')),'turn':metrics.get('turnover',a.get('turn'))},settings)
        if ra_gate==0:
            pure_ppa=True
            alerts.append(dict(
                code='PURE_PPA_LOCKOUT',
                level='danger',
                name='纯 PPA 占位提醒',
                message='此为纯 PPA（未达常规 RA 门槛），提交后今日可能无法继续提交后续 PPA（平台已知限制），建议放到今日最后提交。',
            ))
    # Pyramid inspection from official /check, details, or inferred meta
    seen=set()
    for ck in checks:
        if isinstance(ck,dict) and ck.get('name')=='MATCHES_PYRAMID':
            for p in ck.get('pyramids') or []:
                if isinstance(p,dict) and p.get('name') and p['name'] not in seen:
                    seen.add(p['name']);towers.append(p['name'])
    if not towers:
        for p in details_body.get('pyramids') or []:
            if isinstance(p,dict) and p.get('name') and p['name'] not in seen:
                seen.add(p['name']);towers.append(p['name'])
    if not towers and a.get('mult_info'):
        try:
            mi=json.loads(a['mult_info']) if isinstance(a['mult_info'],str) else a['mult_info']
            for p in (mi or {}).get('pyramids') or []:
                if isinstance(p,dict) and p.get('name') and p['name'] not in seen:
                    seen.add(p['name']);towers.append(p['name'])
        except Exception:pass
    has_check=bool(check_row or details_row)
    if has_check and not problem:
        if len(towers)==0:
            alerts.append(dict(
                code='ZERO_PYRAMID',
                level='warn',
                name='0 塔提醒',
                message='此 Alpha 为 0 塔，本次提交不会点亮任何金字塔，请确认是否继续。',
            ))
        elif len(towers)>2:
            alerts.append(dict(
                code='OVER_TWO_PYRAMIDS',
                level='warn',
                name='超过 2 塔提醒',
                message=f'此 Alpha 命中 {len(towers)} 个金字塔（超过 2 塔），提交后不计入有效点塔统计。',
            ))
        else:
            from backend.research.coverage_hub import current_inventory
            inv=current_inventory(c)
            pyr_counts=inv.get('pyramids') or {}
            threshold=cfg['pyramid_completion']['min_alpha_count']
            if inv.get('complete') and all(pyr_counts.get(t,0)>=threshold for t in towers):
                alerts.append(dict(
                    code='NO_NEW_PYRAMID',
                    level='info',
                    name='金字塔已达标提醒',
                    message=f"所命中金字塔（{'、'.join(towers)}）本季均已达标（≥{threshold}），本次提交不会新点亮塔。",
                ))
    # PnL curve health inspection (when cached PnL is available)
    pnl_row=c.execute("select body from evidence where id=? and kind='pnl' and state='COMPLETE'",(i,)).fetchone()
    if pnl_row:
        try:
            from backend.research import analytics
            raw_pnl=json.loads(pnl_row[0])
            pts=[[r[0],r[1]] for r in (raw_pnl.get('body') or raw_pnl).get('records',[]) if isinstance(r,list) and len(r)>=2 and isinstance(r[1],(int,float))]
            ph=analytics.pnl_health(pts)
            if ph['status'] in ('FAIL','WARN') and ph['issues']:
                alerts.append(dict(
                    code='PNL_HEALTH',
                    level='danger' if ph['status']=='FAIL' else 'warn',
                    name='PnL 曲线体检提醒',
                    message='；'.join(x['message'] for x in ph['issues']),
                ))
        except Exception:
            pass
    return alerts,pure_ppa,towers

def basket_readiness(c,a,*,check_quota=False):
    """Fast local-only readiness check for basket cards and pre-submit preview."""
    i=a['id']
    blockers=[];warnings=[]
    if _has_intents(c):
        if i in dispatched_ids(c):
            blockers.append(dict(code='ALREADY_SENT',message='已发送提交，请查看任务队列中的提交回执',fix=None))
        for row in c.execute("select ref,id,action,at,reason from intents where state='UNCERTAIN' and id=?",(i,)):
            msg=receipt_message(c,row)
            blockers.append(dict(code='UNCERTAIN_INTENT',message=msg+'。为避免重复操作，请只读核对',fix='verify',ref=row['ref']))
    if a['route'] not in ROUTES or a['submitted'] or a['stage'] in ('RETIRED','PARKED','SUBMITTED','PC_DISCARDED'):
        blockers.append({'code':'INVALID_STATE','message':'请先核实在队状态和 RA、PPA、Own SA 或 Not Own SA 路线','fix':None})
    d=get(c,'decision:'+i,{}) or {}
    proof=prior_pass(c,a)
    times,problem=signal_status(c,a,d,submission=True)
    if proof and proof.get('at','')>d.get('at',''):d=proof
    if problem and not blockers:blockers.append(problem)
    local=local_signals(c,i).get(i)
    vals=d.get('verdicts') or {}
    report=d.get('report') or {}
    route=a['route']
    grade=report.get('ra_grade' if route=='RA' else 'ppa_grade')
    if route=='RA':
        pc_grade=c.execute("select grade from pc_outcome where id=? and route='RA' and not discarded",(i,)).fetchone()
        if pc_grade and pc_grade[0]:grade=pc_grade[0]
    for key,label in [('project','项目质量'),('robustness','稳健性')]:
        section=report.get(key) or {}
        notes=[f"{t['name']} ({t['state']})" for t in section.get('items',[]) if t.get('state') in ('UNKNOWN','FAIL')]
        if notes or section.get('state')!='PASS' or vals.get(key)!='PASS':
            warnings.append(dict(name=label,message='、'.join(notes) or section.get('state') or '待核'))
    materials=[]
    snapshot={}
    description=None
    from backend.platform.verification import cached_sa_pc
    cached_pc=cached_sa_pc(c,i) if route in SA_ROUTES else None
    if route in (*SA_ROUTES,'PPA'):
        sa=route in SA_ROUTES
        saved=c.execute("select body,at from evidence where id=? and kind='details' and state='COMPLETE'",(i,)).fetchone()
        cached=get(c,'submitDetails:'+i,{})
        live=cached.get('body') if cached.get('at','') >= (saved[1] if saved else '') else None
        body=live or ((json.loads(saved[0]).get('body') or {}) if saved else proof.get('super_snapshot',{}))
        if sa:
            snapshot=super_snapshot(body)
        if not body:
            materials.append('提交预览时自动读取 BRAIN 资料')
        elif live or local or problem:
            from backend.platform.description_assist import clean
            description=description_fields(body,sa)
            _,issues=clean(description,sa)
            materials.extend(issues)
        elif (report.get('descriptions') or {}).get('state')!='PASS':
            desc=report.get('descriptions') or {}
            if not sa:materials.append('补齐 PPA 三段描述（至少 100 字符）')
            else:
                if not (snapshot.get('name') or '').strip():materials.append('填写 SA 名称')
                pending=desc.get('pending') or []
                for key in ('Selection','Combo'):
                    if not pending or any(k.startswith(key.upper()+'_') for k in pending):
                        materials.append(f'补齐 {key} 描述（至少 100 字符）')
        if sa and body and not all(isinstance(snapshot[k],dict) and snapshot[k].get('code') for k in ('selection','combo')):
            blockers.append(dict(code='SA_CODE',message='请核对 Selection 与 Combo 表达式',fix='details'))
    keys=['SUPER_SUBMISSION'] if route in SA_ROUTES else ['REGULAR_SUBMISSION']
    if route=='SA_NOT_OWN':keys.append('NON_SELF_SUPER_ALPHA')
    limits=get(c,'limits',{}) if check_quota else {}
    quotas={k:limits.get(k) or {} for k in keys}
    quota=quotas[keys[0]]
    alerts,pure_ppa,pyramids=_submission_alerts(c,dict(a),d,problem)
    return dict(
        ok=not blockers,materials=materials,super_snapshot=snapshot,description=description,
        quotas=quotas,localSignal=local,
        blockers=blockers,
        warnings=warnings,
        alerts=alerts,
        pure_ppa=pure_ppa,
        pyramids=pyramids,
        verdicts=vals,grade=grade,review=d.get("at"),
        remaining=quota.get('remaining'),
        quota_at=quota.get('at'),
        evidence=times,cachedPC=cached_pc,
    )

def inspect_preview(i,action):
    """Read-only local preview for the Web confirmation dialog (never prompts or mutates)."""
    if not valid(i) or action not in ('submit','add','remove'):raise ValueError('操作无效')
    with connect() as c:
        row=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if not row:raise ValueError('目标 Alpha 不存在')
        a=dict(row)
        tags=json.loads(a.get('tags') or '[]')
        asset=json.loads(a.get('asset') or '{}')
        settings=json.loads(a.get('settings') or '{}')
        mult_info=json.loads(a['mult_info']) if a.get('mult_info') else None
        if action=='submit':
            r=basket_readiness(c,a,check_quota=True)
            if r['super_snapshot']:a['code']=js(r['super_snapshot'])
            return dict(
                account=ACCOUNT,id=i,action=action,route=a['route'],region=a['region'],
                code=a['code'],settings=settings,mult=a.get('mult'),mult_info=mult_info,
                basket=[row[0] for row in c.execute('select id from basket order by pos')],
                old_tags=tags,new_tags=tags,can_proceed=r['ok'],**r,
            )
        blockers=[];warnings=[]
        if _has_intents(c) and c.execute("select 1 from intents where state='UNCERTAIN' and id=?",(i,)).fetchone():
            blockers.append({'code':'UNCERTAIN_INTENT','message':'该 Alpha 存在未核实操作回执，请先只读核对','fix':'verify'})
        if not a.get('submitted') or asset.get('status')!='ACTIVE':
            blockers.append({'code':'NOT_ACTIVE','message':'仅可操作已提交且平台状态为 ACTIVE 的资产','fix':'sync'})
        if a['route'].startswith('SA'):
            blockers.append({'code':'NOT_REGULAR','message':'仅限 REGULAR 资产操作 PowerPoolSelected 标签','fix':None})
        if action=='add' and not a.get('eligible'):
            blockers.append({'code':'NOT_ELIGIBLE','message':'缺少 Power Pool 资格（POWER_POOL_ELIGIBLE）','fix':None})
        if (TAG in tags)==(action=='add'):
            blockers.append({'code':'ALREADY_TARGET','message':'本地快照显示标签已处于目标状态，请先同步平台资产','fix':'sync'})
        new_tags=tags+[TAG] if action=='add' else [t for t in tags if t!=TAG]
        return dict(
            account=ACCOUNT,id=i,action=action,route=a['route'],region=a['region'],
            code=a['code'],settings=settings,mult=a.get('mult'),mult_info=mult_info,
            old_tags=tags,new_tags=new_tags,blockers=blockers,warnings=warnings,
            verdicts={},remaining=None,quota_at=None,evidence={},ok=len(blockers)==0,can_proceed=len(blockers)==0,
        )

def submission_evidence(c,i,a,*,require_materials=False):
    r=basket_readiness(c,a,check_quota=True)
    if require_materials and r['materials']:raise ValueError('；'.join(r['materials']))
    if not r['ok']:raise ValueError(r['blockers'][0]['message'])
    return dict(super_snapshot=r['super_snapshot'],description=r['description'],verdicts=r['verdicts'],review=r['review'],grade=r['grade'],remaining=r['remaining'],
                basket=[row[0] for row in c.execute('select id from basket order by pos')],
                warnings=[w['name']+'：'+w['message'] for w in r['warnings']])

def cooldown_message():
    from datetime import datetime,timezone,timedelta
    with connect() as c:
        until,label=max((cooldown_until(c,k),label) for k,label in
                        [('details','Alpha 详情'),('submit','提交'),('global','账户全局')])
    if until>datetime.now(timezone.utc).timestamp():
        end=datetime.fromtimestamp(until,timezone(timedelta(hours=8)))
        return f'BRAIN {label}接口冷却中，提交请求尚未发送。请在北京时间 {end:%m-%d %H:%M:%S} 后重新准备提交。'


def refresh_local_review(i):
    from backend.api.actions import local_sc_gate
    with connect() as c:
        a=c.execute('select id,region,route from alpha where id=?',(i,)).fetchone()
        if a and a['route'] in ('RA',*SA_ROUTES) and local_signals(c,i).get(i):
            local_sc_gate(c,a)


def submission_preview(i):
    refresh_local_review(i)
    result=inspect_preview(i,'submit')
    if result['route'] not in (*SA_ROUTES,'PPA') or cooldown_message():
        return result
    if not result['localSignal'] and not result['materials'] and not result['blockers']:
        return result
    if any(b['code']!='SA_CODE' for b in result['blockers']):
        return result
    try:
        doc=current(i)
        if doc.get('status')!='UNSUBMITTED' or doc.get('dateSubmitted'):
            raise ValueError('BRAIN 状态已变化，请同步资产')
        with connect() as c:
            if doc.get('type')!=('SUPER' if result['route'] in SA_ROUTES else 'REGULAR'):
                raise ValueError('Alpha 类型不匹配')
            put(c,'submitDetails:'+i,dict(at=now(),body=doc))
        return inspect_preview(i,'submit')
    except Exception as exc:
        message=str(exc) if type(exc) is ValueError else 'BRAIN 资料读取失败，请重试'
        result.update(ok=False,can_proceed=False,materials=[],blockers=[dict(code='DETAILS',message=message,fix='details')])
        return result


def prepare_preview(i,action):
    result=submission_preview(i) if action=='submit' else inspect_preview(i,action)
    if action=='submit':
        cooling=cooldown_message()
        with _preview_lock:
            _submissions.pop(i,None)
            if cooling:
                result['cooling']=cooling
            elif result['can_proceed']:
                token=secrets.token_urlsafe(32)
                _submissions[i]=(token,ACCOUNT)
                result['confirmation']=token
    return result

def consume_confirmation(i,token):
    with _preview_lock:
        pending=_submissions.get(i) if valid(i) else None
        if not pending or not isinstance(token,str) or token!=pending[0]:
            raise ValueError('请重新准备提交并在网页确认')
        _,account=_submissions.pop(i)
    if account!=ACCOUNT:raise ValueError('账户不一致')
    with connect() as c:
        a=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if not a:raise ValueError('目标不存在')
        submission_evidence(c,i,a)
    return (account,i)

def preview(i,action):
    if not valid(i) or action not in ('submit','add','remove'):raise ValueError('操作无效')
    with connect() as c:
        a=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if not a:raise ValueError('目标不存在')
        review=submission_evidence(c,i,a) if action=='submit' else {}
    x=current(i)
    tags=x.get('tags') or []
    if not isinstance(tags,list) or not all(isinstance(t,str) for t in tags):raise ValueError('标签格式异常')
    is_sa=action=='submit' and a['route'] in SA_ROUTES
    if x.get('type')!=('SUPER' if is_sa else 'REGULAR'):raise ValueError('Alpha 类型已变')
    if action=='submit':
        if x['status']!='UNSUBMITTED' or x.get('dateSubmitted'):raise ValueError('已提交或状态已变')
    else:
        if x['status']!='ACTIVE' or not x.get('dateSubmitted'):raise ValueError('仅操作已提交且活跃的资产')
        if action=='add' and 'POWER_POOL_ELIGIBLE' not in str(x.get('classifications')):raise ValueError('缺少 Power Pool 资格')
        if (TAG in tags)==(action=='add'):raise ValueError('标签已处于目标状态，请同步')
    target=tags+[TAG] if action=='add' else [t for t in tags if t!=TAG] if action=='remove' else tags
    return dict(account=ACCOUNT,id=i,action=action,modified=x.get('dateModified'),old=tags,new=target,**review)

def discard_basket_peers(c,anchor):
    from backend.api.actions import returns
    from backend.research.analytics import vectorized_corrs
    from backend.platform.verification import route_pc
    row=c.execute("select region,route from alpha where id=?",(anchor,)).fetchone()
    if not row or not row[0] or row[1] not in ('RA',*SA_ROUTES):return
    sent=dispatched_ids(c)
    peers={i:route for i,route in c.execute("""select a.id,a.route from basket b join alpha a using(id)
        where a.region=? and a.id<>? and a.submitted is null
        and coalesce(a.stage,'') not in ('PARKED','RETIRED','SUBMITTED')""",(row[0],anchor))
        if i not in sent and route in ('RA',*SA_ROUTES)}
    if not peers:return
    left=returns(c,anchor)
    if len(left)<30:return
    for _,i,value,days in vectorized_corrs({anchor:left},{i:returns(c,i) for i in peers},digits=None):
        if not value>=.7:continue
        reason=f'与已提交 {anchor} 本地互相关 {value:.6f} ≥ 0.7（{days} 个共同区间）'
        put(c,'rejectedSC:'+i,dict(at=now(),route=peers[i],value=value,other=anchor,
                                  days=days,source='basket',reason=reason))
        route_pc(c,i)


def rejected_correlations(c,i,res):
    from backend.platform.verification import route_pc, number
    try:body=res.json()
    except ValueError:return
    data=body.get('is') if isinstance(body,dict) else None
    if not isinstance(data,dict):return
    row=c.execute('select route from alpha where id=?',(i,)).fetchone()
    if not row or row[0] not in ('RA',*SA_ROUTES):return
    changed=False
    for t in data.get('checks') or []:
        if not isinstance(t,dict) or t.get('result')!='FAIL':continue
        key={'SELF_CORRELATION':'rejectedSC:', 'PROD_CORRELATION':'rejectedPC:'}.get(t.get('name'))
        value=t.get('value')
        if not key or not number(value) or value<.7:continue
        put(c,key+i,dict(at=now(),value=value,route=row[0],reason=receipt_failure(res)))
        changed=True
    if changed:route_pc(c,i)


def record(ref,state,reason,submission=None):
    with connect() as c:
        c.execute("update intents set state=?,reason=? where ref=? and state!='VERIFIED'",(state,reason,ref))
        if state=='REJECTED' and submission:rejected_correlations(c,*submission)
        if state=='UNCERTAIN':
            c.execute("delete from basket where id in (select id from intents where ref=? and action='submit')",(ref,))
        event(c,state,ref,reason,'本机操作台')

RECEIPT_WINDOW=3600


def receipt_failure(res):
    try:body=res.json()
    except ValueError:return ''
    data=body.get('is') if isinstance(body,dict) else None
    if not isinstance(data,dict):return ''
    reasons=[]
    for check in data.get('checks') or []:
        if not isinstance(check,dict) or check.get('result')!='FAIL':continue
        name=check.get('name','检查项')
        label={'SELF_CORRELATION':'自相关 SC','PROD_CORRELATION':'生产相关 PC'}.get(name,name)
        text=f'{label} 失败'
        if check.get('value') is not None:text+=f" · 实际 {check['value']}"
        if check.get('limit') is not None:text+=f" · 门槛 {check['limit']}"
        if name=='SELF_CORRELATION':
            related=data.get('selfCorrelated') or {}
            rows=related.get('records',[]) if isinstance(related,dict) else []
            ids=[r[0] for r in rows if isinstance(r,list) and r and valid(r[0])]
            if ids:text+=' · 关联 '+', '.join(ids[:5])
        reasons.append(text)
    return '；'.join(reasons)


def check_receipt(ref,i):
    # GET only. An HTTP 403 without failed checks may be an access error.
    res=remote('/alphas/'+i+'/submit')
    failure=receipt_failure(res)
    if failure and res.status_code in (200,400,403,422):
        with connect() as c:
            c.execute('begin immediate')
            reason=f'HTTP {res.status_code} · {failure}'
            if c.execute("update intents set state='REJECTED',reason=? where ref=? and id=? and action='submit' and state in ('DISPATCHING','UNCERTAIN')",(reason,ref,i)).rowcount:
                event(c,'回执',ref,dict(status=res.status_code,method='GET',at=now(),message=failure))
                rejected_correlations(c,i,res)
                event(c,'REJECTED',ref,reason)
        return False,res
    if res.status_code in (201,202,429) or res.headers.get('Retry-After') is not None:
        return None,res
    # A completed or unavailable receipt can be reconciled by an ACTIVE asset.
    if verify(ref,details_only=True):return True,res
    return None,res


def poll_receipt(ref,i,initial):
    from backend.platform.verification import retry_after,failure_reason
    started=time.monotonic()
    delay=retry_after(initial.headers,2)
    tries=0
    note='已发送，等待 BRAIN 提交结果'
    while True:
        remaining=RECEIPT_WINDOW-(time.monotonic()-started)
        if remaining<=0:break
        with connect() as c:
            if not c.execute("update intents set reason=? where ref=? and state='DISPATCHING'",(note,ref)).rowcount:return
            put(c,'receiptProgress:'+ref,dict(started=time.time()-(time.monotonic()-started),tries=tries,nextPoll=(time.time()+delay)*1000 if delay<remaining else None))
        time.sleep(min(remaining,delay))
        if time.monotonic()-started>=RECEIPT_WINDOW:break
        tries+=1
        with connect() as c:
            progress=get(c,'receiptProgress:'+ref,{})
            put(c,'receiptProgress:'+ref,dict(progress,tries=tries,nextPoll=None))
        try:
            outcome,res=check_receipt(ref,i)
            if outcome is not None:return
            delay=retry_after(res.headers,60 if res.status_code==429 else 10)
            note=f'回执 HTTP {res.status_code} · '+('平台限流，等待重查' if res.status_code==429 else '等待平台确认')
        except Exception as exc:
            with connect() as c:
                if c.execute('select state from intents where ref=?',(ref,)).fetchone()[0]!='DISPATCHING':return
                delay=max(15,cooldown_until(c,'submit')-time.time())
            note=failure_reason(exc)+' · 稍后重新读取回执'
    record(ref,'UNCERTAIN','等待回执已达 1 小时，请只读核对 · '+note)


def verify(ref,details_only=False):
    with connect() as c:r=c.execute('select * from intents where ref=?',(ref,)).fetchone()
    if not r or r['state'] not in ('DISPATCHING','UNCERTAIN'):raise ValueError('没有待核实的操作')
    p=json.loads(r['body'])
    if p['action']=='submit' and not details_only:
        if r['state']=='DISPATCHING':raise ValueError('正在自动查询回执，请查看任务队列')
        outcome,res=check_receipt(ref,p['id'])
        if outcome is False:return False
        return bool(outcome)
    x=current(p['id'])
    if p['action']=='description':
        i=p['id']
        if description_fields(x,p['route']!='PPA')!=p['new'] or x.get('status')!='UNSUBMITTED':
            record(ref,'UNCERTAIN','描述尚未回读一致，请稍后核对')
            return False
        with connect() as c:
            c.execute("update intents set state='VERIFIED',reason='描述已回读' where ref=?",(ref,))
            put(c,'submitDetails:'+i,dict(at=now(),body=x))
            event(c,'VERIFIED',ref,dict(id=i,action='description'),'本人')
        return True
    ok=x.get('status')=='ACTIVE' and bool(x.get('dateSubmitted'))
    if p['action']!='submit':ok=ok and sorted(x.get('tags') or [])==sorted(p['new'])
    if not ok:
        if details_only:return False
        record(ref,'UNCERTAIN',f"平台回读 {x.get('status') or '未知'}，提交时间 {x.get('dateSubmitted') or '暂无'}，等待确认")
        return False
    with connect() as c:
        ingest(c,x,'BRAIN · 本人操作回读',asset=True)
        if p['action']=='submit':
            c.execute('delete from basket where id=?',(p['id'],))
            put(c,'poolChange',now())
            try:discard_basket_peers(c,p['id'])
            except Exception as exc:
                event(c,'篮子互相关计算异常',p['id'],dict(error=type(exc).__name__))
        c.execute("update intents set state='VERIFIED',reason=? where ref=?",(f"已回读 {x['status']} · 提交时间 {x['dateSubmitted']}",ref))
        event(c,'VERIFIED',ref,{'id':p['id'],'action':p['action']},'本人')
    if p['action']=='submit':
        from backend.platform.verification import enqueue
        with connect() as c:
            enqueue(c,p['id'],10,True)
        from backend.platform.account_sync import submission_changed
        submission_changed()
        refresh_pool()
    return True

def prompt(p):
    name={'add':'添加 PowerPoolSelected','remove':'移除 PowerPoolSelected'}[p['action']]
    text=f"账户：{ACCOUNT}\nAlpha：{p['id']}\n操作：{name}\n当前标签：{p['old']}\n变更后：{p['new']}"
    return ctypes.windll.user32.MessageBoxW(None,text+'\n\n确认后将实际写入 BRAIN，是否继续？','WQ Hub · 本人确认',0x04|0x30|0x100|0x40000)==6

def operate(p,ref,approval=None,release_gate=True):
    from lib.api import BASE
    from backend.platform import verification as v
    state='PREVIEW'
    try:
        if p['action']=='submit':
            if approval!=(ACCOUNT,p['id']):raise ValueError('缺少本条网页确认')
            refresh_local_review(p['id'])
            prepare_submission_description(p['id'],ref)
            p=preview(p['id'],'submit')
        else:
            deadline=time.monotonic()+120
            if not prompt(p):
                record(ref,'CANCELLED','本人取消')
                return
            if preview(p['id'],p['action'])!=p or time.monotonic()>=deadline:
                record(ref,'EXPIRED','预览已过期或目标已变化')
                return
        with connect() as c:
            if p['action']=='submit':
                c.execute('begin immediate')
                row=c.execute('select * from alpha where id=?',(p['id'],)).fetchone()
                if not row:raise ValueError('目标不存在')
                submission_evidence(c,p['id'],row,require_materials=True)
            if not c.execute("update intents set state='DISPATCHING',body=? where ref=? and state='PREVIEW'",(js(p),ref)).rowcount:return
            event(c,'CONFIRMED',ref,p,'本人')
        state='DISPATCHING'
        url=BASE+'/alphas/'+p['id']
        # Single synchronous click, fixed endpoint, no redirect, no retry.
        session=v.client.local.session
        opts=dict(allow_redirects=False,timeout=20,proxies=v.client.proxies)
        if p['action']=='submit':res=session.post(url+'/submit',**opts)
        else:res=session.patch(url,json={'tags':p['new']},**opts)
        with connect() as c:event(c,'回执',ref,dict(status=res.status_code,at=now(),message=response_message(res)))
        if res.status_code==429:
            v.note_rate_limit('/alphas/'+p['id']+('/submit' if p['action']=='submit' else '/tags'),res,
                              'POST' if p['action']=='submit' else 'PATCH')
        if res.status_code in (400,401,403,404,422,429):
            record(ref,'REJECTED','HTTP '+str(res.status_code)+' '+(receipt_failure(res) or response_message(res)),
                   (p['id'],res) if p['action']=='submit' else None)
            return
        if p['action']=='submit':
            if release_gate:
                gate.release()
                release_gate=False
            poll_receipt(ref,p['id'],res)
        else:verify(ref)
    except Exception as e:
        with connect() as c:actual=c.execute('select state from intents where ref=?',(ref,)).fetchone()[0]
        if actual not in ('VERIFIED','REJECTED'):
            if state=='DISPATCHING':
                record(ref,'UNCERTAIN',v.failure_reason(e))
            else:
                reason=cooldown_message() if p['action']=='submit' else None
                if not reason:
                    detail=str(e) if type(e) is ValueError else v.failure_reason(e)
                    reason=f'发送前核对失败，尚未发送：{detail}'
                record(ref,'NOT_SENT',reason)
    finally:
        if release_gate:gate.release()

def request_prompt(i,action,confirmation=None):
    if action=='submit':
        cooling=cooldown_message()
        if cooling:raise ValueError(cooling)
    if not gate.acquire(False):raise ValueError('已有操作正在处理，请稍后再试')
    try:
        approval=consume_confirmation(i,confirmation) if action=='submit' else None
        p=dict(id=i,action=action) if approval else preview(i,action)
        ref=secrets.token_hex(12)
        with connect() as c:
            if c.execute("select 1 from intents where state='UNCERTAIN' and id=?",(i,)).fetchone():raise ValueError('先核实上次操作')
            reason='网页已确认，正在复核' if approval else '等待本机确认'
            c.execute('insert into intents values(?,?,?,?,?,?,?)',(ref,i,action,now(),'PREVIEW',js(p),reason))
        threading.Thread(target=operate,args=(p,ref,approval),daemon=True).start()
        return ref
    except Exception:
        gate.release()
        raise


def description_fields(doc,sa):
    if sa:
        return dict(name=doc.get('name') or '',**{k:(doc.get(k) or {}).get('description') or '' for k in ('selection','combo')})
    return dict(text=(doc.get('regular') or {}).get('description') or '')


def prepare_submission_description(i,ref):
    from lib.api import BASE
    from backend.platform import verification as v
    from backend.platform.description_assist import clean,fill_missing
    with connect() as c:
        row=c.execute("select a.* from alpha a join intents t using(id) where a.id=? and t.ref=? and t.state='PREVIEW' and t.action='submit'",(i,ref)).fetchone()
        if not row:raise ValueError('本条提交已处理')
        route=row['route']
        if route not in (*SA_ROUTES,'PPA'):return
        submission_evidence(c,i,row)
        c.execute("update intents set reason='正在核对并自动补齐描述' where ref=?",(ref,))
    sa=route in SA_ROUTES
    def read():
        doc=current(i)
        if doc.get('status')!='UNSUBMITTED' or doc.get('dateSubmitted') or doc.get('type')!=('SUPER' if sa else 'REGULAR'):
            raise ValueError('平台提交状态或类型已变化')
        return doc
    doc=read()
    changes=fill_missing(route,doc)
    if changes:
        latest=read()
        fields=('selection','combo','name','settings') if sa else ('regular','settings')
        if any(latest.get(k)!=doc.get(k) for k in fields):
            if clean(description_fields(latest,sa),sa)[1]:raise ValueError('生成期间平台资料有更新，请重新提交')
            doc=latest
        else:
            payload={('regular' if k=='text' else k):(value if k=='name' else {'description':value})
                     for k,value in changes.items()}
            with connect() as c:
                c.execute('begin immediate')
                row=c.execute('select * from alpha where id=?',(i,)).fetchone()
                if not row or row['route']!=route:raise ValueError('提交路线已变化')
                submission_evidence(c,i,row)
                if not c.execute("update intents set reason='正在写入并回读 BRAIN 描述' where ref=? and state='PREVIEW'",(ref,)).rowcount:
                    raise ValueError('本条提交已处理')
                event(c,'提交前补资料',ref,dict(id=i,fields=list(changes)),'本人')
            res=v.client.local.session.patch(BASE+'/alphas/'+i,json=payload,allow_redirects=False,timeout=20,proxies=v.client.proxies)
            with connect() as c:event(c,'描述写入回执',ref,dict(id=i,status=res.status_code))
            if res.status_code==429:v.note_rate_limit('/alphas/'+i,res,'PATCH')
            if not 200<=res.status_code<300:raise ValueError(f'描述写入失败 HTTP {res.status_code} '+response_message(res))
            for delay in (0,2,5):
                if delay:time.sleep(delay)
                doc=read()
                actual=description_fields(doc,sa)
                if all(actual[k].strip()==value.strip() for k,value in changes.items()) and not clean(actual,sa)[1]:break
            else:raise ValueError('平台描述尚未回读一致')
    with connect() as c:
        put(c,'submitDetails:'+i,dict(at=now(),body=doc))
        c.execute("update intents set reason='资料已齐，正在提交' where ref=?",(ref,))


def description_preview(i,b):
    from backend.platform.description_assist import clean
    with connect() as c:
        row=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if not row or row['submitted'] or row['route'] not in ('PPA','SA_OWN','SA_NOT_OWN'):
            raise ValueError('请选择未提交的 PPA 或 SA')
        a=dict(row)
    version=sha(js([a['route'],a['code'],a['settings']]).encode())
    if version!=b.get('version'):raise ValueError('目标变化，请重新生成')
    sa=a['route']!='PPA'
    new,issues=clean(b,sa)
    if issues:raise ValueError('；'.join(issues))
    doc=current(i)
    if doc.get('status')!='UNSUBMITTED' or doc.get('dateSubmitted') or doc.get('settings')!=json.loads(a['settings']):
        raise ValueError('平台状态或设置变化，请重新核对')
    if sa:
        pair=json.loads(a['code'])
        codes=[v.get('code') if isinstance(v,dict) else v for v in pair]
        if doc.get('type')!='SUPER' or codes!=[(doc.get(k) or {}).get('code') for k in ('selection','combo')]:
            raise ValueError('SA 表达式发生变化')
    elif doc.get('type')!='REGULAR' or (doc.get('regular') or {}).get('code')!=a['code']:
        raise ValueError('PPA 表达式发生变化')
    old=description_fields(doc,sa)
    if old==new:raise ValueError('BRAIN 已有相同内容，请直接打开提交预览')
    return dict(id=i,action='description',account=ACCOUNT,route=a['route'],version=version,old=old,new=new)


def confirm_description(ref):
    from lib.api import BASE
    from backend.platform import verification as v
    with connect() as c:
        row=c.execute("select * from intents where ref=? and action='description' and state='DRAFT'",(ref,)).fetchone()
    if not row or not fresh(row['at'],2/60):raise ValueError('预览过期，请重新预览')
    p=json.loads(row['body'])
    i=p['id']
    if description_preview(i,dict(p['new'],version=p['version']))!=p:raise ValueError('平台原文已变化，请重新预览')
    new=p['new']
    payload=({'regular':{'description':new['text']}} if 'text' in new else
             dict(name=new['name'],selection=dict(description=new['selection']),combo=dict(description=new['combo'])))
    with connect() as c:
        if c.execute("select 1 from intents where id=? and state in ('PREVIEW','DISPATCHING','UNCERTAIN')",(i,)).fetchone():
            raise ValueError('请先核对本条已有的操作回执')
        if not c.execute("update intents set state='DISPATCHING' where ref=? and state='DRAFT'",(ref,)).rowcount:
            raise ValueError('该预览已处理')
        event(c,'CONFIRMED',ref,p,'本人')
    try:
        res=v.client.local.session.patch(BASE+'/alphas/'+i,json=payload,allow_redirects=False,timeout=20,proxies=v.client.proxies)
        with connect() as c:event(c,'回执',ref,dict(status=res.status_code,at=now()))
        if res.status_code==429:
            v.note_rate_limit('/alphas/'+p['id']+('/submit' if p['action']=='submit' else '/tags'),res,
                              'POST' if p['action']=='submit' else 'PATCH')
        if res.status_code in (400,401,403,404,422,429):
            record(ref,'REJECTED','HTTP '+str(res.status_code))
            raise ValueError('BRAIN 拒绝写入：HTTP '+str(res.status_code))
        return verify(ref)
    except Exception:
        with connect() as c:
            c.execute("update intents set state='UNCERTAIN',reason='等待只读核对描述' where ref=? and state='DISPATCHING'",(ref,))
        raise


def batch_preview(basket,ids):
    with connect() as c:
        order=[r[0] for r in c.execute('select id from basket order by pos')]
    if basket!=order or not isinstance(ids,list) or not ids or ids!=[i for i in order if i in ids]:
        raise ValueError('篮子或选择已变化，请刷新后重新选择')
    rows=[]
    approved=[]
    for i in ids:
        row=submission_preview(i)
        if row['basket']!=order:raise ValueError('篮子已变化，请重新预览')
        if row['can_proceed']:
            approved.append(i)
        row.pop('basket')
        rows.append(row)
    result=dict(account=ACCOUNT,items=rows,ids=list(approved),cooling=cooldown_message())
    with _preview_lock:
        _batch_preview.clear()
        if approved and not result['cooling']:
            token=secrets.token_hex(24)
            _batch_preview[token]=(ACCOUNT,approved)
            result['confirmation']=token
    return result


def batch_status(batch):
    if len(batch)!=24 or any(ch not in '0123456789abcdef' for ch in batch):raise ValueError('批次无效')
    with connect() as c:
        rows=[dict(r) for r in c.execute("select id,state,reason from intents where ref like ? order by ref",(batch+':%',))]
    if not rows:raise ValueError('未找到批次')
    return dict(batch=batch,items=rows)


def _finish_batch(batch,reason):
    with connect() as c:
        c.execute("update intents set state='NOT_SENT',reason=? where ref like ? and state='PREVIEW'",(reason,batch+':%'))


def _run_batch(batch,approved):
    reason='前一条未核实成功，批次停止'
    try:
        for n,i in enumerate(approved):
            ref=f'{batch}:{n:06d}'
            with connect() as c:
                if c.execute('select 1 from pc_outcome where id=? and discarded',(i,)).fetchone():
                    c.execute("update intents set state='NOT_SENT',reason='相关性超限，已废弃' where ref=? and state='PREVIEW'",(ref,))
                    continue
            cooling=cooldown_message()
            if cooling:
                reason=cooling
                break
            operate(dict(id=i,action='submit'),ref,(ACCOUNT,i),release_gate=False)
            with connect() as c:
                if c.execute('select state from intents where ref=?',(ref,)).fetchone()[0]!='VERIFIED':break
    finally:
        try:_finish_batch(batch,reason)
        finally:gate.release()


def start_batch(ids,token):
    if not gate.acquire(False):raise ValueError('已有操作正在处理，请稍后再试')
    batch=secrets.token_hex(12)
    try:
        cooling=cooldown_message()
        if cooling:raise ValueError(cooling)
        with _preview_lock:
            entry=_batch_preview.pop(token,None) if isinstance(token,str) else None
        if not entry or entry[0]!=ACCOUNT or ids!=entry[1]:
            raise ValueError('请确认本账户的原始提交清单')
        approved=entry[1]
        with connect() as c:
            if c.execute("select 1 from intents where id in (select value from json_each(?)) and state in ('PREVIEW','DISPATCHING','UNCERTAIN')",(js(ids),)).fetchone():
                raise ValueError('请先核实上次提交')
            for n,i in enumerate(ids):
                c.execute('insert into intents values(?,?,?,?,?,?,?)',(f'{batch}:{n:06d}',i,'submit',now(),'PREVIEW',js(dict(id=i,action='submit')),'批次已确认，等待发送'))
            event(c,'BATCH_CONFIRMED',batch,dict(account=ACCOUNT,ids=ids),'本人')
        threading.Thread(target=_run_batch,args=(batch,approved),daemon=True).start()
        return dict(batch=batch)
    except Exception:
        try:_finish_batch(batch,'批次启动失败')
        finally:gate.release()
        raise
