from backend.storage.storehub import *
import threading
from contextlib import contextmanager
from lib.gates import fresh,evaluate,correlation_max,ra_grade,ppa_grade,high_performance_ra
from lib.candidates import classify_vf_tier
from lib.api import retry_after
from lib.common import ProcessLock
from backend.research import research_status
from lib.superalpha import check_decision as sa_decision, sa_route
from lib.gates import decision, comparison, item

SA_ROUTES=('SA_OWN','SA_NOT_OWN')
ROUTES=('RA','PPA')+SA_ROUTES
CORR_ROUTES=(*SA_ROUTES,'PPA')
QUOTAS={'REGULAR_SUBMISSION','SUPER_SUBMISSION','NON_SELF_SUPER_ALPHA'}
from fastapi import HTTPException

cfg=policy()
cfg={**cfg,'evidence':{**cfg['evidence'],'correlation_max_age_hours':30*24}}
client=Client(timeout=20)
lock=threading.Lock()
net_sem=threading.Semaphore(3)
claim_lock=threading.Lock()
_inflight=set()
FAST_KINDS=('details','pnl','yearly')
SLOW_KINDS=('check','pc')
PC_SLOTS=3
PC_WINDOW=3600
PC_BACKOFF=7200
PC_INTERVAL=10
ALL_KINDS=FAST_KINDS+SLOW_KINDS

def _ensure_auth():
    with lock:
        if client.cookies is None:
            client.login()
            try:verified=client.request('GET','/users/self').json().get('id')==ACCOUNT
            except Exception:
                client.cookies=None
                raise
            if not verified:
                client.cookies=None
                raise RuntimeError('账户未核实')
        return client.cookies

def endpoint_scope(path):
    path=path.partition('?')[0]
    if path.startswith('/alphas/'):
        suffix=path.split('/',3)[3] if path.count('/')>=3 else ''
        return {'':'details','check':'check','correlations/prod':'pc','correlations/self':'sc','correlations/power-pool':'ppc','recordsets/pnl':'pnl',
                'recordsets/yearly-stats':'yearly','submit':'submit'}.get(suffix,'alpha:'+suffix)
    return path


def cooldown_until(c,scope):
    # Pre-upgrade cooldowns lacked endpoint metadata. Preserve them for background polling.
    legacy=get(c,'cooldown',0) if scope in ('pc','/users/self/alphas','/users/self/activities/simulations') else 0
    return max(legacy,get(c,'cooldown:global',0),get(c,'cooldown:'+scope,0))


def note_rate_limit(path,response,method='GET'):
    endpoint=path.partition('?')[0]
    scope=endpoint_scope(endpoint)
    if str(response.headers.get('X-RateLimit-Scope','')).lower() in ('global','account','user'):
        scope='global'
    until=time.time()+retry_after(response.headers,60)
    with connect() as c:
        c.execute('begin immediate')
        if endpoint_scope(endpoint) in ('check','pc','sc','ppc'):
            counter=endpoint_scope(endpoint)+'429'
            streak=min(8,get(c,counter,0)+1)
            put(c,counter,streak)
            if streak>1:until=max(until,time.time()+min(7200,60*2**(streak-1)))
        key='cooldown:'+scope
        until=max(get(c,key,0),until)
        put(c,key,until)
        event(c,'接口限流',endpoint,dict(method=method,scope=scope,status=429,retryAfter=response.headers.get('Retry-After'),until=until))
    logging.warning('BRAIN HTTP 429 %s %s scope=%s Retry-After=%s',method,endpoint,scope,response.headers.get('Retry-After'))


def failure_reason(exc):
    status=getattr(getattr(exc,'response',None),'status_code',None)
    if status:return f'HTTP {status} · '+{401:'登录失效',403:'权限不足',429:'接口限流'}.get(status,'平台请求失败')
    if isinstance(exc,RuntimeError) and str(exc) in ('账户未核实','接口冷却中'):return str(exc)
    if 'Timeout' in type(exc).__name__:return '网络请求超时'
    if 'Connection' in type(exc).__name__:return '网络连接失败'
    if isinstance(exc,sqlite3.OperationalError):return '本地数据库操作失败：'+str(exc)[:100]
    return type(exc).__name__

def remote(path):
    scope=endpoint_scope(path)
    with connect() as c:
        if cooldown_until(c,scope)>time.time():raise RuntimeError('接口冷却中')
    cookies=_ensure_auth()
    with net_sem:
        with connect() as c:
            if cooldown_until(c,scope)>time.time():raise RuntimeError('接口冷却中')
        if hasattr(client.local,'session'):client.local.session.cookies.update(cookies)
        r=client.request('GET',path)
        if r.status_code==401:
            with lock:client.cookies=None
        if r.status_code==429:note_rate_limit(path,r)
        elif scope in ('check','pc','sc','ppc') and 200<=r.status_code<300:
            with connect() as c:
                if get(c,scope+'429',0):put(c,scope+'429',0)
        return r

def refresh_pool():
    results=[]
    for typ in ['REGULAR','SUPER']:
        rows=[]
        while True:
            r=remote(f'/users/self/alphas?type={typ}&status=ACTIVE&limit=100&offset={len(rows)}')
            r.raise_for_status()
            x=r.json()
            page=x['results']
            rows.extend(page)
            if len(rows)>=x['count'] or not page:break
        if len(set(y['id'] for y in rows))!=x['count']:raise ValueError('分页不完整')
        results.extend(rows)
    with connect() as c:
        old={r[0] for r in c.execute('select id from alpha where asset is not null')}
        new={a['id'] for a in results}
        for a in results: ingest(c,a,'BRAIN · ACTIVE',asset=True)
        for i in old-new:c.execute("update alpha set asset=json_set(asset,'$.status','RECHECK') where id=?",(i,))
        put(c,'livePool',True)
        put(c,'poolAt',now())
        if new!=old:
            put(c,'poolChange',now())
            for aid in new-old:enqueue(c,aid,4,True)
            for r in c.execute('select id from basket').fetchall():
                if r[0] in new:c.execute("delete from basket where id=?",r)
            event(c,'提交池变化','ACTIVE',{'added':len(new-old),'removed':len(old-new)})
    return len(results)

def enqueue(c,i,priority=5,pnl=False,force=False,kinds=None):
    a=c.execute('select route,submitted from alpha where id=?',(i,)).fetchone()
    if not a or not valid(i):return False
    readonly_only=bool(pnl) or (kinds is not None and all(k in ('pnl','yearly') for k in kinds))
    if not readonly_only and (a['route'] not in (*ROUTES,'SA') or a['submitted']):return False
    if not readonly_only and c.execute('select 1 from pc_outcome where id=? and discarded',(i,)).fetchone():return False
    req_kinds=list(kinds) if kinds is not None else (['pnl'] if pnl else ['details','check']+(['pc'] if a[0]=='RA' else []))
    correlation_only=req_kinds==['pc']
    if correlation_only and a['route'] in CORR_ROUTES:req_kinds=['check']
    elif req_kinds==['pc'] and a['route']!='RA':return False
    for k in req_kinds:
        if k not in ALL_KINDS:continue
        if k=='pc' and a['route']!='RA':continue
        e=c.execute('select at,state from evidence where id=? and kind=?',(i,k)).fetchone()
        if k in ('pnl','yearly'):
            if not force and e and e[1]=='COMPLETE':continue
        elif not (correlation_only and a['route'] in CORR_ROUTES) and not (force and k in ('details','check')) and e and e[1]=='COMPLETE' and current_evidence(k,e[0],get(c,'poolChange','')):continue
        if k=='check' and a['route'] in CORR_ROUTES:
            if priority<5 and c.execute("select 1 from jobs where id=? and kind='check' and state='FAILED'",(i,)).fetchone():continue
            if not c.execute("select 1 from jobs where id=? and kind='check' and state='QUEUED'",(i,)).fetchone():
                c.execute('delete from sa_poll where id=?',(i,))
                put(c,'saPending:'+i,dict(full=not correlation_only))
        if k=='pc':
            c.execute("delete from pc_poll where id=? and not exists(select 1 from jobs where id=? and kind='pc' and state='QUEUED')",(i,i))
        c.execute("""insert into jobs values(?,?,'QUEUED',0,0,?,'') on conflict(id,kind) do update set
        due=case when state='QUEUED' then due else 0 end,reason=case when state='QUEUED' then reason else '' end,
        priority=max(priority,excluded.priority),state='QUEUED',tries=case when state='QUEUED' then tries else 0 end""",(i,k,priority))
    return True


def pc_thresholds(c):
    sh,fit=research_status.ra_floors(cfg)
    minimum=dict(sh=sh,fit=fit)
    return dict(minimum=minimum,**get(c,'pcThresholds',minimum))


def pc_order(c):
    limits=pc_thresholds(c)
    def preferred(route,region,settings,sh,fit):
        if not number(sh) or not number(fit) or sh<limits['sh'] or fit<limits['fit']:return 0
        if route=='RA':
            st=json.loads(settings or '{}')
            s,f=research_status.ra_floors(cfg,region or st.get('region'),st.get('delay'))
            return int(sh>=s and fit>=f)
        if route in SA_ROUTES:
            tier=cfg['superalpha'][route[3:].lower()]
            return int(sh>tier['sharpe_gt'] and fit>tier['fitness_gt'])
        return 0
    c.create_function('pc_preferred',5,preferred)
    return preferred


def recover_unknown(c):
    """Retain original evidence and one audit record per recovery attempt."""
    sent=dispatched_ids(c)
    counts={}
    rows=c.execute("""select j.*,a.route,a.stage,a.submitted,o.discarded,e.at evidence_at
        from jobs j left join alpha a using(id)
        left join pc_outcome o on o.id=j.id and o.route=a.route
        left join evidence e on e.id=j.id and e.kind=j.kind
        where j.state='UNKNOWN'""").fetchall()
    for row in rows:
        i,k=row['id'],row['kind']
        invalid=(i in sent or row['submitted'] or row['discarded'] or
                 row['stage'] in ('RETIRED','PARKED','SUBMITTED') or
                 row['route'] not in ROUTES or (k=='pc' and row['route']!='RA'))
        if invalid:
            c.execute("delete from jobs where id=? and kind=? and state='UNKNOWN'",(i,k))
            if k=='pc':c.execute("delete from pc_poll where id=?",(i,))
            result='归档'
        else:
            if k not in ALL_KINDS:continue
            if k=='check':enqueue(c,i,priority=1,kinds=['details'])
            enqueue(c,i,priority=1,kinds=[k],force=True)
            result='重查'
        event(c,'UNKNOWN '+result,i,dict(row))
        counts[result]=counts.get(result,0)+1
    return counts


def auto_pc_next(c,kind):
    """Fill available lanes after manual work, excluding deferred PC retries."""
    if (kind not in SLOW_KINDS or os.getenv('WQ_OFFLINE')=='1' or not get(c,'autoPC',True)
            or (kind=='pc' and cooldown_until(c,'pc')>time.time()) or get(c,'autoPause:'+kind,0)>time.time()):
        return
    pc_order(c)
    priority_only=False
    if kind=='pc':
        pending,manual,preferred=c.execute("""select count(*),max(j.priority>=5 and p.started is null),
            sum(p.started is null and pc_preferred(a.route,a.region,a.settings,a.sh,a.fit))
            from jobs j join alpha a using(id) left join pc_poll p using(id)
            where j.kind='pc' and j.state='QUEUED' and (p.started is not null or j.due<=?)""",(time.time(),)).fetchone()
        priority_only=pending>=PC_SLOTS
        if manual or (priority_only and (preferred or not get(c,'pcThresholds'))):return
    elif c.execute("select 1 from jobs j left join sa_poll p using(id) where kind=? and state='QUEUED' and (p.started is not null or j.due<=?)",(kind,time.time())).fetchone():
        return
    routes=('RA',) if kind=='pc' else tuple(r for r in CORR_ROUTES
            if cooldown_until(c,'ppc' if r=='PPA' else 'pc')<=time.time())
    ids=research_status.coarse_ids(c,cfg)
    if not ids:return
    row=c.execute("""select a.id,a.route,pc_preferred(a.route,a.region,a.settings,a.sh,a.fit) preferred
        from alpha a join screen_audit s using(id)
        where a.id in (select value from json_each(?)) and s.reason='passed'
          and a.route in (select value from json_each(?))
          and not exists(select 1 from kv where k='auto_pc:'||a.id)
          and not exists(select 1 from jobs j where j.id=a.id and (state='QUEUED' or (kind='check' and state='FAILED')))
        order by preferred desc,a.sh desc,a.fit desc,a.id limit 1""",(js(sorted(ids)),js(routes))).fetchone()
    if not row or (priority_only and not row['preferred']):return
    i,route=row['id'],row['route']
    if not enqueue(c,i,priority=1,kinds=['pc']):
        return
    if kind=='check':enqueue(c,i,priority=1,kinds=['details'])
    put(c,'auto_pc:'+i,dict(route=route,at=now(),kind=kind))
    event(c,'自动查 PC',i,dict(route=route,kind=kind))
    return i


def schedule_pc(kind):
    """Idle scans stay read-only. Recheck the queue after a concurrent write."""
    def reserve(attempt):
        with connect() as c:
            c.execute('pragma busy_timeout=1000')
            c.execute('begin')
            return auto_pc_next(c,kind)
    return retry_local(reserve)


def pc_grade(a,pc,decision,audit):
    """Apply the project's RA grade without fabricating a final check."""
    meta=json.loads(a['meta'] or '{}')
    report=decision.get('report') or {}
    verdicts=decision.get('verdicts') or meta.get('verdicts') or {}
    metrics=dict(sharpe=a['sh'],fitness=a['fit'],prod_corr=pc,
                 basket_max_corr=audit.get('maxAbs',(meta.get('metrics') or {}).get('basket_max_corr')))
    entry=dict(route='RA',subtype='ATOM' if a['atom'] else 'REGULAR',metrics=metrics)
    tier=classify_vf_tier(entry,cfg,code=a['code'])
    gates={k:report.get(k) or dict(state=verdicts.get(k,'UNKNOWN'))
           for k in ('platform','project','robustness')}
    return ra_grade(gates,tier,high_performance_ra(metrics,pc,cfg)),tier


def route_pc(c,i):
    """Reconcile one result, using the same rules on receipt and on rescan."""
    a=c.execute("""select a.*,s.phase,u.body audit,e.val,e.at pc_at from alpha a
        left join screen_result s using(id) left join screen_audit u using(id)
        left join evidence e on e.id=a.id and e.kind='pc' and e.state='COMPLETE'
        where a.id=?""",(i,)).fetchone()
    if not a or a['route'] not in ('RA',*SA_ROUTES) or a['submitted'] or a['stage'] in ('SUBMITTED','RETIRED','PARKED'):
        c.execute('delete from pc_outcome where id=?',(i,))
        return
    route=a['route']
    d=get(c,'decision:'+i,{})
    receipt=get(c,'study_pc:'+i,{})
    meta=json.loads(a['meta'] or '{}')
    readings=[(receipt.get('at'),receipt.get('value')),
              (meta.get('observed_at'),(meta.get('metrics') or {}).get('prod_corr'))]
    if route=='RA':
        readings.append((a['pc_at'],a['val']))
    else:
        partial=get(c,'saPC:'+i,{})
        readings.append((partial.get('at'),partial.get('value')))
    check=c.execute("select at,body from evidence where id=? and kind='check' and state='COMPLETE'",(i,)).fetchone()
    if check:
        tests=extract_checks(json.loads(check['body']).get('body'))
        readings.extend((check[0],t.get('value')) for t in tests if t.get('name')=='PROD_CORRELATION'
                        and (route!='RA' or (number(t.get('value')) and t['value']>=.7)))
    rejected=get(c,'rejectedPC:'+i,{})
    if rejected.get('route')==route:readings.append((rejected['at'],rejected['value']))
    if not any(number(v) for _,v in readings):
        readings.append((d.get('at'),d.get('pc')))
    previous=c.execute('select * from pc_outcome where id=? and route=?',(i,route)).fetchone()
    if previous:readings.insert(0,(previous['at'],previous['pc']))
    valid_readings=[(at or '',v) for at,v in readings if number(v)]
    sc=get(c,'rejectedSC:'+i,{})
    sc_failed=sc.get('route')==route
    if not valid_readings and not sc_failed:return
    at,pc=max(reversed(valid_readings),key=lambda x:x[0],default=(sc.get('at'),None))
    # Keep confirmed production conflicts across rescans and later lower readings.
    high=[r for r in valid_readings if r[1]>=.7]
    if high:at,pc=max(high,key=lambda r:r[0])
    discard=sc_failed or bool(high)
    proof=prior_pass(c,a)
    auto=get(c,'auto_pc:'+i,{}).get('route')==route
    if not discard and not proof and not (a['phase'] or auto or (previous and previous['discarded'] and a['pc_at'])):
        c.execute('delete from pc_outcome where id=?',(i,))
        return
    grade=vf=None
    if not discard and route=='RA':
        grade,vf=pc_grade(a,pc,d or proof,json.loads(a['audit'] or '{}'))
    c.execute('insert or replace into pc_outcome values(?,?,?,?,?,?,?)',(i,route,pc,at,grade,vf,int(discard)))
    if discard:
        c.execute("update jobs set state='FAILED',reason='相关性超限，已废弃' where id=? and kind in ('pc','check','details') and state='QUEUED'",(i,))
        c.execute('update sa_poll set ended=? where id=? and ended is null',(time.time(),i))
        c.execute('update pc_poll set ended=? where id=? and ended is null',(time.time(),i))
        c.execute('delete from screen_result where id=?',(i,))
        c.execute('delete from basket where id=?',(i,))
    else:
        phase='PLATFORM' if proof or a['phase']=='PLATFORM' else 'CORRELATED'
        c.execute("""insert into screen_result values(?,?,1,?)
            on conflict(id) do update set phase=excluded.phase""",(i,i,phase))
    if sc_failed:
        if not previous or not previous['discarded']:
            event(c,'SC 废弃',i,sc)
    elif not previous or previous['pc']!=pc:
        event(c,'PC 废弃' if discard else 'PC 通过',i,dict(pc=pc,grade=grade,route=route))


def sync_pc_outcomes(c):
    ids=c.execute("""select id from screen_result union select id from pc_outcome
        union select id from evidence where kind in ('pc','check') and state='COMPLETE'
        union select substr(k,10) from kv where k glob 'study_pc:*'
        union select substr(k,8) from kv where k glob 'passed:*'""").fetchall()
    for i, in ids:route_pc(c,i)


def finish_pc(c,i,k,ok,env):
    if ok:route_pc(c,i)
    if get(c,'auto_pc:'+i,{}).get('kind')==k:
        event(c,'自动 PC 完成' if ok else '自动 PC 待核',i,dict(kind=k))
        if not ok:put(c,'autoPause:'+k,time.time()+60)

def alpha_verdict(report):
    platform=report.get('platform') or {}
    items=platform.get('items') or []
    quota=QUOTAS | {t.get('name') for t in items if str(t.get('name')).startswith(('POWER_POOL_DESCRIPTION_', 'SELECTION_DESCRIPTION_', 'COMBO_DESCRIPTION_'))}
    if not any(t.get('name') in quota for t in items):
        return platform.get('state')
    states=[t.get('state',t.get('verdict')) for t in items if t.get('name') not in quota]
    return 'FAIL' if 'FAIL' in states else 'PASS' if states and all(v=='PASS' for v in states) else 'UNKNOWN'

def evidence_hours(kind):
    return cfg['evidence']['correlation_max_age_hours' if kind=='pc' else 'final_check_max_age_hours']


def current_evidence(kind,at,changed):
    return fresh(at,evidence_hours(kind)) and (kind!='check' or not changed or
        datetime.fromisoformat(at.replace('Z','+00:00'))>datetime.fromisoformat(changed.replace('Z','+00:00')))


def target_matches(a,body):
    if (body.get('id')!=a['id'] or body.get('author')!=ACCOUNT or body.get('status')!='UNSUBMITTED'
            or body.get('dateSubmitted')):return False
    if a['route'] in SA_ROUTES:return body.get('type')=='SUPER'
    settings=a['settings'] if isinstance(a['settings'],dict) else json.loads(a['settings'] or '{}')
    return (body.get('type')=='REGULAR' and isinstance(body.get('regular'),dict) and a['code']
            and body['regular'].get('code')==a['code'] and body.get('settings')==settings)


def import_verifications(c):
    """Import a complete source snapshot once, without mixing runs or replacing newer local checks."""
    # Preserve local decisions written before independent pass records existed.
    for row in c.execute("""select a.id,a.route,a.code,a.settings,d.v,t.body details,e.body checks
            from kv d join alpha a on a.id=substr(d.k,10)
            join evidence t on t.id=a.id and t.kind='details' and t.state='COMPLETE'
            join evidence e on e.id=a.id and e.kind='check' and e.state='COMPLETE'
            where d.k glob 'decision:*' and json_extract(d.v,'$.verdicts.platform')='PASS'
            and e.at<=json_extract(d.v,'$.at') and t.at<=json_extract(d.v,'$.at')
            and not exists(select 1 from kv where k='passed:'||a.id)""").fetchall():
        body=json.loads(row['details']).get('body') or {}
        if target_matches(row,body):
            save_pass(c,row['id'],check_pass(row['id'],row['route'],body,json.loads(row['checks']),
                                            json.loads(row['v']).get('report') or {}))
    root=(SOURCE/'tracking/evidence').resolve()
    changed=get(c,'poolChange','')
    rows=c.execute("""select a.id,a.route,a.code,a.settings,json_extract(a.meta,'$.evidence_path') path
        from alpha a where submitted is null and stage in ('READY_REVIEW','ACTIVE','ALTERNATIVE','STALE_POOL')
        and json_extract(a.meta,'$.evidence_path') is not null
        union select a.id,a.route,a.code,a.settings,json_extract(d.v,'$.path')
        from kv d join alpha a on a.id=substr(d.k,7)
        where d.k glob 'study:*' and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','PARKED')
        and json_extract(d.v,'$.route')=a.route and json_extract(d.v,'$.path') is not null
        and json_extract(d.v,'$.verdicts.platform')='PASS'""").fetchall()
    for a in rows:
        i=a['id']
        if a['route'] not in ROUTES:continue
        try:
            path=(SOURCE/a['path']).resolve()
            raw=(path.parent/'platform.json').resolve()
            if not all(p.is_relative_to(root) for p in (path,raw)):continue
            report=read(path)
            if report.get('alpha_id')!=i or report.get('route')!=a['route']:continue
            data=read(raw)
            ev={'details':data.get('details') or {},'check':data.get('check') or {}}
            if a['route']=='RA':ev['pc']=data.get('correlation') or {}
            if any(e.get('state')!='COMPLETE' or e.get('http_status')!=200 or
                   not current_evidence(k,e.get('observed_at'),changed) for k,e in ev.items()):continue
            if not target_matches(a,ev['details'].get('body') or {}):continue
            if not extract_checks(ev['check'].get('body')):continue
            if 'pc' in ev and correlation_max(ev['pc']) is None:continue
            local=dict(c.execute("select kind,at from evidence where id=? and kind in ('details','check','pc')",(i,)))
            if any(local.get(k,'')>e['observed_at'] for k,e in ev.items()):continue
            if all(local.get(k)==e['observed_at'] for k,e in ev.items()) and get(c,'decision:'+i):continue
            c.execute('savepoint adopt_snapshot')
            try:
                for kind,e in ev.items():
                    row=(i,kind,e['observed_at'],'COMPLETE',correlation_max(e) if kind=='pc' else None,js(e))
                    c.execute('insert or replace into evidence values(?,?,?,?,?,?)',row)
                    c.execute('insert into history values(?,?,?,?,?,?)',row)
                    c.execute("update jobs set state='DONE',reason='' where id=? and kind=? and state='UNKNOWN'",(i,kind))
                assess(c,i,data.get('review'))
            except Exception:
                c.execute('rollback to adopt_snapshot')
                raise
            finally:c.execute('release adopt_snapshot')
        except (OSError,ValueError,KeyError,AttributeError,TypeError):
            logging.exception('无法复用来源终验 %s',i)


def prior_pass(c,a):
    proof=get(c,'passed:'+a['id'],{})
    if get(c,'descriptionChanged:'+a['id']):return {}
    if (proof.get('route')==a['route'] and proof.get('account',ACCOUNT)==ACCOUNT and proof.get('at')):
        return proof
    return {}


def local_signals(c,aid=None):
    """Screened representatives with a recorded route correlation, independent of /check."""
    rows=c.execute("""select a.id,a.route,o.pc,o.at,
        coalesce((select json_extract(v,'$.value') from kv where k='ppaPPC:'||a.id),json_extract(d.v,'$.ppc'),json_extract(a.meta,'$.metrics.ppc'),
                 json_extract(a.meta,'$.ppc'),json_extract(k.v,'$.value')) ppc
        from screen_result s cross join alpha a on a.id=s.id
        left join pc_outcome o on o.id=a.id and o.route=a.route
        left join kv d on d.k='decision:'||a.id left join kv k on k.k='study_ppc:'||a.id
        where s.representative=s.id and (s.phase='CORRELATED' or (s.phase='PLATFORM' and
          ((a.route in ('RA','SA_OWN','SA_NOT_OWN') and a.gate_pass=1) or
           exists(select 1 from screen_log l where l.id=s.id and l.reason in ('passed','CORRELATED')))))
          and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','PARKED','SUBMITTED')
          and coalesce(o.discarded,0)=0""" + (' and s.id=?' if aid else ''),(aid,) if aid else ())
    ready={}
    for r in rows:
        if r['route']=='PPA':
            if number(r['ppc']) and r['ppc']<cfg['project_gates']['PPA']['power_pool_correlation_lt']:
                ready[r['id']]=dict(ppc=r['ppc'])
        elif r['route'] in ('RA',*SA_ROUTES) and number(r['pc']) and r['pc']<.7:
            ready[r['id']]=dict(pc=r['pc'],at=r['at'])
    return ready


def submission_identity(a,body):
    return (body.get('id')==a['id'] and body.get('author')==ACCOUNT
            and body.get('status')=='UNSUBMITTED' and not body.get('dateSubmitted')
            and body.get('type')==('SUPER' if a['route'] in SA_ROUTES else 'REGULAR'))


def local_review(c,i):
    """Use screened metrics, current pool coverage and a dated PC observation."""
    local=local_signals(c,i).get(i)
    if not local or 'pc' not in local or not current_evidence('pc',local.get('at'),''):return None
    sc=get(c,'basketSC:'+i,{})
    if not sc.get('sufficient') or sc.get('value',-1)>=.7:return None
    from backend.api.actions import sc_pool,sc_version
    region=c.execute('select region from alpha where id=?',(i,)).fetchone()[0]
    if not region or sc.get('version')!=sc_version(c,region,sc_pool(c,region)):return None
    return dict(pc=local['at'],sc=sc['at'])


def finish_local_review(c,i):
    if not local_review(c,i):return False
    c.execute("""update jobs set state='DONE',reason='指标、本地 SC 和 PC 已达标'
                 where id=? and kind in ('check','pc') and state='QUEUED'""",(i,))
    for table in ('sa_poll','pc_poll'):
        c.execute(f'update {table} set ended=?,started=null where id=? and ended is null',(time.time(),i))
    c.execute("delete from kv where k in (?,?)",('basketReview:'+i,'saPending:'+i))
    return True


def signal_status(c,a,d,*,submission=False):
    """Keep a verified check across time and pool changes; check the target separately."""
    i,route=a['id'],a['route']
    matches=submission_identity if submission else target_matches
    local=local_signals(c,i).get(i)
    if route=='PPA':
        ppc=get(c,'ppaPPC:'+i,{}).get('value')
        if number(ppc) and ppc>=cfg['project_gates']['PPA']['power_pool_correlation_lt']:
            return {},dict(code='PPC_LIMIT',message=f'PPC {ppc} 超限',fix=None)
    recheck=get(c,'basketRecheckAt:'+i)
    if local and route in ('RA',*SA_ROUTES) and (recheck or get(c,'basketSC:'+i) or
            submission):
        evidence=local_review(c,i)
        if evidence:return evidence,None
        if not current_evidence('pc',local.get('at'),''):
            return {},dict(code='RECHECK',message='请刷新 PC（有效期 30 天）',fix='check')
        return {},dict(code='RECHECK',message='请重算当前提交池的本地 SC',fix='check')
    if local and not recheck:return ({'pc':local['at']} if local.get('at') else {}),None
    if get(c,'descriptionChanged:'+i):return {},dict(code='RECHECK',message='描述已更新，等待重新终验',fix='check')
    if c.execute('select 1 from pc_outcome where id=? and route=? and discarded',(i,route)).fetchone():
        sc=get(c,'rejectedSC:'+i,{})
        if sc.get('route')==route:
            return {},dict(code='SC_DISCARDED',message=sc['reason'],fix=None)
        return {},dict(code='PC_DISCARDED',message='PC ≥ 0.7，已移至废弃区。',fix=None)
    proof=prior_pass(c,a)
    if proof and not recheck:
        times={'check':proof['at']}
        if not submission and proof.get('fp'):
            settings=json.loads(a['settings']) if isinstance(a['settings'],str) else a['settings']
            if proof['fp']!=fingerprint(a['code'],settings):
                return times,dict(code='TARGET_CHANGED',message='表达式或设置与通过时不同，请核对目标。',fix='check')
        detail=c.execute("select at,body from evidence where id=? and kind='details' and state='COMPLETE'",(i,)).fetchone()
        if detail and detail[0]>=proof['at'] and not matches(a,json.loads(detail[1]).get('body') or {}):
            return times,dict(code='TARGET_CHANGED',message='账户、类型或提交状态已变化，请核对目标。',fix='check')
        if (d.get('at','')>=proof['at'] and (d.get('verdicts') or {}).get('platform')=='FAIL'):
            return times,dict(code='PLATFORM_NOT_PASS',message='保留历史通过记录，最近一次终验失败，请查看失败项。',fix='check')
        return times,None
    need=['details','check']+(['pc'] if route=='RA' else [])
    rows={k:(at,state,json.loads(raw)) for k,at,state,raw in c.execute(
        "select kind,at,state,body from evidence where id=? and kind in ('details','check','pc')",(i,))}
    times={k:rows[k][0] for k in need if k in rows and rows[k][1]=='COMPLETE'}
    if c.execute("select 1 from jobs where id=? and state='QUEUED' and kind not in ('pnl','yearly')",(i,)).fetchone():
        return times,dict(code='JOB_PENDING',message='正在获取官方结果，完成后即可继续。',fix='queue')
    if recheck and (any(times.get(k,'')<recheck for k in ('details','check')) or
                    not current_evidence('check',times['check'],get(c,'poolChange','')) or
                    (route=='RA' and ('pc' not in times or not current_evidence('pc',times['pc'],'')))):
        return times,dict(code='RECHECK',message='等待有效的重验结果，请查看任务队列。',fix='check')
    def retry(message):
        return times,dict(code='RECHECK',message=message,fix='check')
    if any(k not in times or times[k]>d.get('at','') for k in need):
        return retry('缺少完整的终验通过记录，请查询官方结果。')
    details=rows['details'][2].get('body') or {}
    if rows['details'][2].get('http_status')!=200 or rows['details'][2].get('state')!='COMPLETE' or not matches(a,details):return retry('账户、提交状态或 Alpha 类型有变，请更新详情。')
    report=d.get('report') or {}
    platform=report.get('platform') or {}
    if (report.get('route')!=route or report.get('alpha_id',i)!=i or (d.get('verdicts') or {}).get('platform')!='PASS'
            or platform.get('state')!='PASS' or any(t.get('state')!='PASS' for t in platform.get('items',[]))):
        return times,dict(code='PLATFORM_NOT_PASS',message='官方终验尚未通过，请查看检查结果。',fix='check')
    check=rows['check'][2]
    if check.get('http_status')!=200 or check.get('state')!='COMPLETE':return retry('请更新官方终验。')
    name='POWER_POOL_CORRELATION' if route=='PPA' else 'PROD_CORRELATION'
    corr=[t for t in extract_checks(check.get('body')) if t.get('name')==name]
    if route=='RA':
        pc=correlation_max(rows['pc'][2])
        if pc is None:return retry('请补取官方 PC 结果。')
        if not corr and pc<cfg['project_gates']['RA']['prod_correlation_lt']:return times,None
    if len(corr)!=1 or corr[0].get('result')!='PASS':return retry('官方相关性检查尚未通过。')
    return times,None


def pc_candidates(c):
    return {i for i, in c.execute("""select o.id from pc_outcome o join alpha a using(id)
        join screen_result s using(id)
        where not o.discarded and o.route=a.route and s.phase='CORRELATED'
        and a.submitted is null and coalesce(a.stage,'') not in ('PARKED','RETIRED','SUBMITTED')""")} - dispatched_ids(c)


def platform_candidates(c,review=False):
    """Show the last successful check even after a pool change or a later attempt."""
    local=local_signals(c)
    found={} if review else dict.fromkeys(local)
    rows=c.execute("""select a.id,a.route,a.code,a.settings,d.v,a.stage,p.flag from alpha a
        left join kv d on d.k='decision:'||a.id
        left join personal p on p.id=a.id
        where a.id in (
            select substr(k,10) from kv where k glob 'decision:*'
            union select substr(k,8) from kv where k glob 'passed:*'
            union select id from screen_result where phase='PLATFORM'
            union select id from alpha where stage in ('STALE_POOL','READY_REVIEW')
            union select id from personal where flag='待复查'
        ) and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','PARKED','SUBMITTED')
        and not exists(select 1 from pc_outcome o where o.id=a.id and o.route=a.route and o.discarded)""")
    for a in rows:
        if a['id'] in local and not (review and a['flag']=='待复查'):continue
        d=json.loads(a['v'] or '{}')
        proof=prior_pass(c,a)
        times,problem=signal_status(c,a,d,submission=True) if not proof else ({'check':proof['at']},None)
        if review:
            if a['flag']!='待复查' and c.execute("""select 1 from pc_outcome o join screen_result s using(id)
                    where o.id=? and not o.discarded and s.phase='CORRELATED'""",(a['id'],)).fetchone():continue
            if problem or a['flag']=='待复查':found[a['id']]=times.get('check')
        elif not problem:found[a['id']]=times.get('check')
    for i, in c.execute("select id from kv cross join alpha on id=substr(k,8) where k glob 'ppaPPC:*' and route='PPA' and json_extract(v,'$.value')>=?",(cfg['project_gates']['PPA']['power_pool_correlation_lt'],)):
        found.pop(i,None)
    for i in dispatched_ids(c):found.pop(i,None)
    return found


def assess_sa(i,route,ev,meta,cached=None):
    details=ev['details']
    body=details.get('body') or {}
    checks=extract_checks(ev['check'].get('body'))
    native=sa_decision(dict(details=details,check=ev['check'],correlation={}),cfg)
    items=[dict(t,state=t['verdict']) for t in native['items'] if t.get('name') not in QUOTAS]
    valid=(details.get('state')=='COMPLETE' and details.get('http_status')==200
           and fresh(details.get('observed_at'),cfg['evidence']['final_check_max_age_hours'])
           and body.get('id')==i and body.get('author')==ACCOUNT and body.get('type')=='SUPER'
           and body.get('status')=='UNSUBMITTED' and not body.get('dateSubmitted')
           and (body.get('settings') or {}).get('simulationMode')=='FULL'
           and sa_route(body,checks)==route)
    items.append(item('super_identity','PASS' if valid else 'UNKNOWN','核实账户、类型、路线与目标状态'))
    if not any(t['name']=='PROD_CORRELATION' for t in items):
        items.append(item('PROD_CORRELATION','UNKNOWN','待取官方相关性结论'))
    m=body.get('is') or {}
    tier=cfg['superalpha'][route[3:].lower()]
    pc=next((t.get('value') for t in checks if t.get('name')=='PROD_CORRELATION'),None)
    if not number(pc) and cached:pc=cached['value']
    research=[comparison(k,m.get(k),lambda x:x>tier[k+'_gt'],'>'+str(tier[k+'_gt'])) for k in ('sharpe','fitness')]
    research.append(comparison('ProdCorr',pc,lambda x:x<tier['prod_correlation_lt'],'<'+str(tier['prod_correlation_lt'])))
    sa=cfg['superalpha']
    research.append(comparison('turnover',m.get('turnover'),lambda x:sa['turnover_min_inclusive']<=x<sa['turnover_max_exclusive'],'2% ≤ TO < 40%'))
    previous=meta.get('verdicts') or {}
    history=previous.get('robustness','UNKNOWN') if meta.get('route')==route else 'UNKNOWN'
    return dict(route=route,alpha_id=i,platform=decision(items),descriptions=native['descriptions'],
                project=decision(research),robustness=decision([item('SA 研究复核',history,'来源项目有效历史与稳健性结论')]))


def record_limits(c,i,at,checks):
    """Share completed official quota readings across verification and manual preview."""
    from backend.platform.account_sync import NY,parse
    limits=get(c,'limits',{})
    readings={}
    for x in checks:
        name=x.get('name')
        if name not in QUOTAS or x.get('result') not in ('PASS','FAIL'):continue
        used,lim=x.get('value'),x.get('limit')
        if type(used) not in (float,int) or type(lim) not in (float,int) or min(used,lim)<0:continue
        if at>limits.get(name,{}).get('at',''):
            readings[name]=dict(used=used,limit=lim,at=at,id=i,day=parse(at).astimezone(NY).date().isoformat(),
                                result=x['result'],remaining=max(0,lim-used))
    if readings:put(c,'limits',{**limits,**readings})
    return readings

def assess(c,i,source_review=None):
    a=dict(c.execute('select * from alpha where id=?',(i,)).fetchone())
    ev={r['kind']:json.loads(r['body']) for r in c.execute("select * from evidence where id=? and kind in ('details','check','pc')",(i,))}
    if a['route'] not in (*ROUTES,'SA') or not all(k in ev for k in (['details','check','pc'] if a['route']=='RA' else ['details','check'])):return
    meta=json.loads(a['meta'] or '{}')
    review=(SOURCE/(meta.get('review_path') or '.')).resolve()
    rev=read(review) if review.is_relative_to(SOURCE) and review.suffix=='.json' else {}
    if source_review and not rev:rev=source_review
    if a['route'].startswith('SA'):
        body=ev['details'].get('body') or {}
        route=sa_route(body,extract_checks(ev['check'].get('body')))
        if a['route']=='SA' and route and body.get('type')=='SUPER' and body.get('id')==i and body.get('author')==ACCOUNT:
            c.execute('update alpha set route=? where id=?',(route,i))
            a['route']=route
        if a['route'] not in SA_ROUTES:return
        cached=cached_sa_pc(c,i)
        result=assess_sa(i,a['route'],ev,meta,cached)
    else:
        result=evaluate(ev['details'],ev['check'],ev.get('pc',{}),a['route'],cfg,rev)
    if a['route']=='RA':
        from lib.gates import RA_ADVISORIES
        platform=result['platform']
        checks_by_name={t.get('name'):t for t in extract_checks(ev['check']['body'])}
        items=[]
        for t in platform['items']:
            name=t['name']
            if name=='REGULAR_SUBMISSION':continue
            if name in RA_ADVISORIES and ev['check']['state']=='COMPLETE' and checks_by_name.get(name,{}).get('result')=='WARNING':
                platform.setdefault('advisories',[]).append(checks_by_name[name])
            else:items.append(t)
        platform.update(decision(items))
        result['ra_grade']=ra_grade(result,result.get('vf_tier'),result.get('high_performance_ra'))
    result['ready_for_manual_review']=result['platform']['state']=='PASS' and ev['details']['body'].get('status')=='UNSUBMITTED'
    verdicts={k:result[k]['state'] for k in ['platform','project','robustness']}
    m=ev['details']['body'].get('is') or {}
    pc=correlation_max(ev.get('pc'))
    checks=extract_checks(ev['check']['body'])
    vals={x.get('name'):x.get('value') for x in checks}
    if a['route'] in SA_ROUTES:pc=vals.get('PROD_CORRELATION')
    if ev['check']['state']=='COMPLETE' and ev['check'].get('http_status')==200:
        record_limits(c,i,ev['check']['observed_at'],checks)
    grade=None
    if a['route']=='RA':
        tier=result.get('vf_tier')
        grade=result.get('ra_grade')
    else:grade=result.get('ppa_grade')
    save_pass(c,i,check_pass(i,a['route'],ev['details']['body'],ev['check'],result))
    put(c,'decision:'+i,dict(verdicts=verdicts,grade=grade,at=now(),pc=pc,ppc=vals.get('POWER_POOL_CORRELATION'),sc=vals.get('SELF_CORRELATION'),report=result))
    changed=get(c,'descriptionChanged:'+i)
    if changed and all(ev[k].get('state')=='COMPLETE' and ev[k].get('observed_at','')>=changed for k in ('details','check')):
        c.execute('delete from kv where k=?',('descriptionChanged:'+i,))
    route_pc(c,i)
    from backend.research import multiplier
    multiplier.refresh_one(c,i)

def defer_pc(c,i,clock):
    c.execute("update pc_poll set started=null,ended=? where id=?",(clock,i))
    c.execute("""update jobs set due=max(due,?),reason='本轮等待超时，稍后自动重试'
                 where id=? and kind='pc' and state='QUEUED'""",(clock+PC_BACKOFF,i))
    event(c,'PC 延迟重试',i,dict(delay=PC_BACKOFF))


def claim_job(kinds=None):
    allowed=tuple(kinds) if kinds else ALL_KINDS
    with claim_lock:
        with connect() as c:
            clock=time.time()
            if 'pc' in allowed:
                for i, in c.execute("""select p.id from pc_poll p join jobs j using(id)
                        where j.kind='pc' and j.state='QUEUED' and p.started<=?""",(clock-PC_WINDOW,)).fetchall():
                    if (i,'pc') not in _inflight:defer_pc(c,i,clock)
            if 'check' in allowed:
                for i,started in c.execute("select id,started from sa_poll where ended is null and started<=?",(clock-PC_WINDOW,)).fetchall():
                    if (i,'check') in _inflight:continue
                    c.execute("update sa_poll set started=null,ended=? where id=?",(clock,i))
                    c.execute("update jobs set due=max(due,?),reason='本轮超时 · 延迟 2 小时重试' where id=? and kind='check' and state='QUEUED'",(started+PC_WINDOW+PC_BACKOFF,i))
                    event(c,'相关性延迟重试',i,dict(delay=PC_BACKOFF))
            check_blocked=cooldown_until(c,'check')>clock
            allowed=tuple(k for k in allowed if k=='check' or cooldown_until(c,k)<=clock)
            if not allowed:return None
            placeholders=','.join('?'*len(allowed))
            pc_order(c)
            rows=c.execute(f"""select j.*,a.route,p.started from jobs j join alpha a using(id)
              left join pc_poll p on p.id=j.id and j.kind='pc'
              where j.state='QUEUED' and due<=? and j.kind in ({placeholders})
                and (j.kind in ('pnl','yearly') or not exists(select 1 from pc_outcome o where o.id=j.id and o.discarded))
                and (?=0 or j.kind!='check' or (a.route in ('SA_OWN','SA_NOT_OWN','PPA')
                    and not exists(select 1 from kv where k='saPending:'||j.id and json_extract(v,'$.full')=1)))
              order by p.started is not null desc,j.priority>=5 desc,
                case when j.kind='pc' then pc_preferred(a.route,a.region,a.settings,a.sh,a.fit) else 0 end desc,
                priority desc,due,j.id limit 20""",(clock,*allowed,check_blocked)).fetchall()
            for r in rows:
                key=(r['id'],r['kind'])
                if key in _inflight:continue
                if r['kind']=='pc' and r['started'] is None:
                    active=c.execute("""select count(*) from pc_poll p join jobs j using(id)
                        where j.kind='pc' and j.state='QUEUED' and p.started is not null""").fetchone()[0]
                    if active>=PC_SLOTS:continue
                    c.execute("""insert into pc_poll values(?,?,1,null) on conflict(id) do update set
                        started=excluded.started,round_no=round_no+1,ended=null""",(r['id'],clock))
                if r['kind']=='check' and r['route'] in CORR_ROUTES:
                    c.execute('''insert into sa_poll values(?,?,1,null,0) on conflict(id) do update set
                        started=excluded.started,round_no=round_no+1,ended=null,attempt=0
                        where started is null or ended is not null''',(r['id'],clock))
                _inflight.add(key)
                return dict(r)
    return None

_pc_guard=threading.Lock()
_pc_users=0
_pc_lock=None

@contextmanager
def pc_workspace():
    # Share one workspace lock across Hub requests while excluding external runners.
    global _pc_users,_pc_lock
    with _pc_guard:
        if not _pc_users:
            _pc_lock=ProcessLock(STATE/'production_correlation.lock')
            _pc_lock.__enter__()
        _pc_users+=1
    try:
        yield
    finally:
        with _pc_guard:
            _pc_users-=1
            if not _pc_users:_pc_lock.__exit__(None,None,None)

def sc_ready(j):
    from backend.api.actions import local_sc_gate
    i,k=j['id'],j['kind']
    with connect() as c:
        a=c.execute('select id,region,route,submitted,stage from alpha where id=?',(i,)).fetchone()
        if not a or a['submitted'] or a['stage'] in ('SUBMITTED','PARKED','RETIRED'):return True
        if c.execute('select 1 from pc_outcome where id=? and discarded',(i,)).fetchone():return False
        reason=local_sc_gate(c,a)
        if not reason:
            if get(c,'basketRecheckAt:'+i) and local_signals(c,i).get(i):
                if finish_local_review(c,i):return False
                if k=='check' and a['route']=='RA':
                    c.execute("update jobs set state='DONE',reason='本地 SC 达标，补查 PC' where id=? and kind='check'",(i,))
                    enqueue(c,i,kinds=['pc'])
                    return False
                if k=='check' and a['route'] in SA_ROUTES:
                    put(c,'saPending:'+i,dict(full=False,pcOnly=True))
            return True
        state='QUEUED' if reason.startswith('自动补取') else 'FAILED'
        c.execute("""update jobs set state=?,reason=?,due=? where id=? and kind=? and state='QUEUED'""",
                  (state,reason,time.time()+10,i,k))
        table='pc_poll' if k=='pc' else 'sa_poll'
        c.execute(f'update {table} set started=null,ended=? where id=?',(time.time(),i))
        return False


def process_job(j):
    i,k=j['id'],j['kind']
    try:
        if k in SLOW_KINDS and j['route'] in ('RA',*SA_ROUTES) and not sc_ready(j):return
        if k=='pc':
            try:
                with pc_workspace():
                    return _process_job(j)
            except RuntimeError as exc:
                if 'Another process holds' not in str(exc):raise
                with connect() as c:
                    c.execute("update jobs set due=?,reason='PC 接口占用，等待空闲' where id=? and kind='pc'",
                              (time.time()+10,i))
                return
        return _process_job(j)
    finally:
        with claim_lock:_inflight.discard((i,k))


def request_pc(i,path):
    """Keep each poll, including 429s, empty bodies and transport failures."""
    at=now()
    start=time.monotonic()
    response=error=None
    try:
        response=remote(path)
        return response
    except Exception as exc:
        error=type(exc).__name__
        raise
    finally:
        elapsed=round((time.monotonic()-start)*1000)
        try:
            headers=response.headers if response is not None else {}
            raw=response.content if response is not None else None
            with connect() as c:
                c.execute("""insert into pc_request_log
                    (id,at,elapsed_ms,http_status,retry_after,content_type,body_bytes,body,error)
                    values(?,?,?,?,?,?,?,?,?)""",
                    (i,at,elapsed,getattr(response,'status_code',None),headers.get('Retry-After'),
                     headers.get('Content-Type'),len(raw) if raw is not None else None,
                     raw.decode('utf-8',errors='replace') if raw is not None else None,error))
        except Exception:
            logging.exception('PC 查询日志写入失败 %s',i)


def cached_sa_pc(c,i):
    row=c.execute('''select o.pc,o.at,o.discarded from alpha a left join pc_outcome o
        on a.id=o.id and a.route=o.route where a.id=? and a.route in (?,?)''',(i,*SA_ROUTES)).fetchone()
    if not row or row[2]:return None
    partial=get(c,'saPC:'+i,{})
    readings=[(row[1],row[0]),(partial.get('at'),partial.get('value'))]
    valid=[(at,value) for at,value in readings if at and number(value) and -1<=value<=1 and current_evidence('pc',at,'')]
    if not valid:return None
    at,value=max(valid)
    if value<.7:return dict(at=at,value=value)


def sa_result(tests):
    by_name={t.get('name'):t for t in tests}
    prod=by_name.get('PROD_CORRELATION',{})
    pc=prod.get('value') if prod.get('result') in ('PASS','FAIL') else None
    if not number(pc) or not -1<=pc<=1:pc=None
    failures=[]
    for key,label in [('SELF_CORRELATION','SC'),('PROD_CORRELATION','PC')]:
        t=by_name.get(key,{})
        if t.get('result')=='FAIL':
            failures.append(f"{label} 检查失败 · 实际 {t.get('value','未知')} · 门槛 {t.get('limit',0.7)}")
    suffix=f' · PC {pc} 已保存' if pc is not None else ''
    if failures:return 'FAILED','；'.join(failures)+suffix,pc
    if pc is not None:return 'DONE',f'PC {pc} · 已保存',pc
    if any(t.get('result')=='ERROR' for t in tests):return 'QUEUED','平台检查异常，等待重试',None
    return 'QUEUED','平台计算中 · 等待 PC',None


def save_ppc(c,i,value,at):
    limit=cfg['project_gates']['PPA']['power_pool_correlation_lt']
    put(c,'ppaPPC:'+i,dict(value=value,at=at))
    if value<limit:
        c.execute('''insert into screen_result(id,representative,peers,phase)
            select a.id,a.id,1,'CORRELATED' from alpha a join screen_audit u using(id)
            where a.id=? and a.route='PPA' and a.submitted is null and u.reason='passed'
              and coalesce(a.stage,'') not in ('PARKED','SUBMITTED','RETIRED')
            on conflict(id) do update set phase='CORRELATED'
              where representative=id and phase='SCREEN' ''',(i,))
    else:
        c.execute("delete from basket where id=?",(i,))
    event(c,'PPC 通过' if value<limit else 'PPC 超限',i,dict(ppc=value,limit=limit))


def independent_correlations(i,pending,attempt,ppa):
    # Never manufacture /check evidence from independent correlation values.
    wait=(15,30,60,120)[min(attempt,3)]
    notes=[]
    due=[]
    requests=0
    failed=False
    endpoints={'ppc':'power-pool'} if ppa else {'pc':'prod','sc':'self'}
    if not ppa and pending.get('pcOnly'):endpoints={'pc':'prod'}
    for key,suffix in endpoints.items():
        if key in pending:continue
        with connect() as c:
            until=max(cooldown_until(c,key),pending.get(key+'Due',0))
        if until>time.time():
            due.append(until)
            notes.append(key.upper()+' 等待接口恢复')
            continue
        try:
            path='/alphas/'+i+'/correlations/'+suffix
            if key=='pc':
                with pc_workspace():
                    requests+=1
                    res=request_pc(i,path)
            else:
                requests+=1
                res=request_pc(i,path)
            delay=max(wait,retry_after(res.headers,wait))
            if res.status_code==429:
                with connect() as c:delay=max(delay,cooldown_until(c,key)-time.time())
                note='官方限流 HTTP 429'
            elif res.status_code in (401,403,404):
                failed=True
                notes.append(key.upper()+' 请求失败 HTTP '+str(res.status_code))
                break
            elif res.status_code==200 and res.content and not res.headers.get('Retry-After'):
                body=res.json()
                value=correlation_max(dict(body=body,state='COMPLETE',http_status=200)) if isinstance(body,dict) else None
                if number(value) and -1<=value<=1:
                    pending[key]=value
                    with connect() as c:
                        if ppa:save_ppc(c,i,value,now())
                        else:put(c,'sa'+key.upper()+':'+i,dict(value=value,at=now()))
                        if key=='pc':route_pc(c,i)
                        put(c,'saPending:'+i,pending)
                    continue
                note='等待有效数值'
            else:note='平台计算中' if res.status_code in (200,202) else 'HTTP '+str(res.status_code)
        except Exception as exc:
            delay=wait
            note=failure_reason(exc)
        pending[key+'Due']=time.time()+delay
        due.append(pending[key+'Due'])
        notes.append(key.upper()+' '+note)
    limit=cfg['project_gates']['PPA']['power_pool_correlation_lt'] if ppa else .7
    for key in endpoints:
        if key not in pending:continue
        value=pending[key]
        text=f'{key.upper()} {value}'
        if value>=limit:
            failed=True
            text+=f' · 未通过（门槛 {limit}）'
        notes.append(text)
    state='FAILED' if failed else 'DONE' if not due else 'QUEUED'
    reason='；'.join(notes)
    with connect() as c:
        c.execute('begin immediate')
        put(c,'saPending:'+i,pending)
        c.execute("update jobs set state=?,tries=tries+?,due=?,reason=? where id=? and kind='check' and state='QUEUED'",
                  (state,requests,min(due) if state=='QUEUED' else 0,reason,i))
        c.execute("update sa_poll set attempt=attempt+1,ended=? where id=?",(None if state=='QUEUED' else time.time(),i))
        if state!='QUEUED':event(c,'PPC 查询结束' if ppa else 'SA PC 查询结束',i,dict(state=state,reason=reason))


def process_correlation_check(i,path,ppa):
    with connect() as c:
        poll=c.execute('select * from sa_poll where id=?',(i,)).fetchone()
        pending=get(c,'saPending:'+i,{})
        if not ppa:
            # Revalidate at every poll; never renew a cached observation on reuse.
            pending.pop('pc',None)
            cached=cached_sa_pc(c,i)
            if cached:pending['pc']=cached['value']
    attempt=poll['attempt'] if poll else 0
    if not pending.get('full'):
        return independent_correlations(i,pending,attempt,ppa)
    wait=(15,30,60,120)[min(attempt,3)]
    status=None
    body={}
    state,pc='QUEUED',None
    tests=[]
    try:
        r=request_pc(i,path)
        status=r.status_code
        wait=max(wait,retry_after(r.headers,wait))
        if status==429:
            reason='官方限流 · HTTP 429'
            with connect() as c:wait=max(wait,cooldown_until(c,'check')-time.time())
        elif status in (401,403,404):
            state,reason='FAILED',f'HTTP {status} · '+{401:'登录失效',403:'访问被拒绝',404:'Alpha 不存在'}[status]
        elif status in (200,202):
            body=r.json() if r.content else {}
            tests=extract_checks(body) if isinstance(body,dict) else []
            if ppa:
                value=next((t.get('value') for t in tests if t.get('name')=='POWER_POOL_CORRELATION' and t.get('result') in ('PASS','FAIL','WARNING')),None)
                if number(value) and -1<=value<=1:
                    limit=cfg['project_gates']['PPA']['power_pool_correlation_lt']
                    state='DONE' if value<limit else 'FAILED'
                    reason=f'PPC {value} · 门槛 {limit}'
                    pending['ppc']=value
                else:reason='等待 PPC'
            else:state,reason,pc=sa_result(tests)
        else:reason=f'平台请求异常 · HTTP {status}'
    except Exception as exc:
        reason='查询异常 · '+failure_reason(exc)
    clock=time.time()
    at=now()
    with connect() as c:
        c.execute('begin immediate')
        if not c.execute("update jobs set state=?,tries=tries+1,due=?,reason=? where id=? and kind='check' and state='QUEUED'",
                         (state,clock+wait,reason,i)).rowcount:return
        c.execute("update sa_poll set attempt=attempt+1,ended=? where id=?",(None if state=='QUEUED' else clock,i))
        if status==200 and tests:record_limits(c,i,at,tests)
        if pc is not None:
            put(c,'saPC:'+i,dict(at=at,value=pc))
            route_pc(c,i)
        if status==200 and tests:
            if ppa and 'ppc' in pending:save_ppc(c,i,pending['ppc'],at)
            for t in ([] if ppa else tests):
                key={'PROD_CORRELATION':'pc','SELF_CORRELATION':'sc'}.get(t.get('name'))
                if key and t.get('result') in ('PASS','FAIL') and number(t.get('value')):
                    pending[key]=t['value']
                    if key=='sc':put(c,'saSC:'+i,dict(at=at,value=t['value']))
            missing='ppc' not in pending if ppa else ('pc' not in pending or 'sc' not in pending)
            if pending.get('basket') and state!='FAILED':
                # A basket recheck needs the final /check, not a separate SA ProdCorr.
                if status!=200 or r.headers.get('Retry-After') or any(
                        t.get('result') in (None,'PENDING','ERROR') for t in tests):
                    state,reason='QUEUED','等待官方终验 SC / PC'
                    if pc is None and cached:
                        reason=f"复用 PC {cached['value']} · 等待官方终验完成"
                    c.execute("update jobs set state=?,reason=? where id=? and kind='check'",(state,reason,i))
                    c.execute('update sa_poll set ended=null where id=?',(i,))
                elif missing:
                    state,reason='UNKNOWN','官方终验缺少 SC 或 PC 数值'
                    c.execute("update jobs set state=?,reason=? where id=? and kind='check'",(state,reason,i))
                    c.execute('update sa_poll set ended=? where id=?',(clock,i))
            elif state!='FAILED' and missing:
                pending['full']=False
                put(c,'saPending:'+i,pending)
                c.execute("update jobs set state='QUEUED',due=?,reason='等待独立相关性查询' where id=? and kind='check'",(clock+retry_after(r.headers,1),i))
                c.execute('update sa_poll set ended=null where id=?',(i,))
                state='QUEUED'
        if state=='QUEUED' and not tests:return
        complete=status==200 and bool(tests) and not r.headers.get('Retry-After') and all(
            t.get('result') not in (None,'PENDING','ERROR') for t in tests)
        env=dict(body=body,http_status=status,observed_at=at,state='COMPLETE' if complete else 'UNKNOWN')
        values=(i,'check',at,env['state'],None,js(env))
        c.execute('insert or replace into evidence values(?,?,?,?,?,?)',values)
        c.execute('insert into history values(?,?,?,?,?,?)',values)
        if state!='QUEUED':event(c,'PPC 查询结束' if ppa else 'SA PC 查询结束',i,dict(state=state,reason=reason,pc=pc))
    with connect() as c:assess(c,i)


def cache_check_pc(c,i,tests,at):
    test=next((t for t in tests if t.get('name')=='PROD_CORRELATION'),{})
    value=test.get('value')
    if test.get('result') not in ('PASS','FAIL') or not number(value) or not -1<=value<=1:return
    if test['result']=='FAIL' and value<.7:return
    env=dict(state='COMPLETE',http_status=200,observed_at=at,source='check',body={'max':value})
    row=(i,'pc',at,'COMPLETE',value,js(env))
    c.execute('insert or replace into evidence values(?,?,?,?,?,?)',row)
    c.execute('insert into history values(?,?,?,?,?,?)',row)
    c.execute("update jobs set state='DONE',reason='复用官方终验 PC' where id=? and kind='pc' and state='QUEUED'",(i,))


def finish_recheck(c,i,tests,scope):
    if any(t.get('result')=='FAIL' for t in tests):return
    sc=next((t for t in tests if t.get('name')=='SELF_CORRELATION'),{})
    if number(sc.get('value')) and sc['value']>=.7:return
    estimate=get(c,'basketSC:'+i,{})
    if sc.get('result')!='PASS' and estimate.get('value',-1)>=.7:return
    if scope!='pool' and not c.execute('select 1 from basket where id=?',(i,)).fetchone():return
    if i in dispatched_ids(c):return
    if not c.execute("select 1 from alpha where id=? and route='RA' and submitted is null and coalesce(stage,'') not in ('PARKED','RETIRED','SUBMITTED')",(i,)).fetchone():return
    if c.execute('select 1 from pc_outcome where id=? and discarded',(i,)).fetchone():return
    # enqueue reuses fresh ProdCorr and merges concurrent jobs.
    enqueue(c,i,kinds=['pc'])


def _process_job(j):
    i,k=j['id'],j['kind']
    if k in SLOW_KINDS:
        with connect() as c:
            a=c.execute("select route,submitted,stage from alpha where id=?",(i,)).fetchone()
            if not a or a['submitted'] or a['stage'] in ('SUBMITTED','PARKED','RETIRED') or a['route']!=j['route']:
                c.execute("delete from jobs where id=? and kind=?",(i,k))
                return
    if k in ALL_KINDS:
        if k=='pc' and j['route']!='RA':
            with connect() as c:c.execute('delete from jobs where id=? and kind=?',(i,k))
            return
        path={'check':'/check','pc':'/correlations/prod','details':'','pnl':'/recordsets/pnl','yearly':'/recordsets/yearly-stats'}[k]
        if k=='check' and j['route'] in CORR_ROUTES:
            return process_correlation_check(i,'/alphas/'+i+path,j['route']=='PPA')
        wait=15 if k in SLOW_KINDS else 6
        try:
            endpoint='/alphas/'+i+path
            r=request_pc(i,endpoint) if k=='pc' else remote(endpoint)
            if r.status_code==429:
                with connect() as c:
                    c.execute("update jobs set due=?,tries=tries+(kind='pc'),reason='平台限流，等待恢复' where id=? and kind=?",
                              (time.time()+retry_after(r.headers,60),i,k))
                return
            b=r.json() if r.content else {}
            default_wait=8 if k in SLOW_KINDS else 4
            wait=max(4 if k in FAST_KINDS else 6,retry_after(r.headers,default_wait))
            if k=='pc':
                # Long calculations release request capacity progressively.
                wait=max(wait,PC_INTERVAL,min(60,10*(1+j['tries']//40)))
            ok=r.status_code==200 and isinstance(b,dict) and bool(b) and not r.headers.get('Retry-After')
            if k=='check':
                tests=extract_checks(b)
                ok=ok and bool(tests) and all(t.get('result') not in (None,'PENDING','ERROR') for t in tests)
            if k=='pc':ok=ok and number(b.get('max',b.get('maximum')))
            if k in ('pnl','yearly'):ok=ok and isinstance(b.get('records'),list) and bool(b.get('records'))
            env={'body':b,'http_status':r.status_code,'observed_at':now(),'state':'COMPLETE' if ok else 'UNKNOWN'}
            reason='' if ok else 'HTTP '+str(r.status_code)+' · 等待有效回执'
        except Exception as exc:
            ok=False
            reason=failure_reason(exc)
            wait=max(wait,min(300,5*2**min(j['tries'],6)))
            logging.warning('查询中断 %s %s: %s',i,k,reason)
            env={'state':'UNKNOWN','observed_at':now(),'body':{}}
        max_tries=12 if k in FAST_KINDS else 29
        with connect() as c:
            end=ok or (k!='pc' and j['tries']>=max_tries)
            if ok and k=='pc':c.execute('update pc_poll set ended=? where id=?',(time.time(),i))
            c.execute("update jobs set state=?,tries=tries+1,due=?,reason=? where id=? and kind=?",('DONE' if ok else 'UNKNOWN' if end else 'QUEUED',time.time()+wait,reason,i,k))
            if k=='check' and env.get('http_status')==200:
                record_limits(c,i,env['observed_at'],tests)
            if end:
                v=(i,k,env['observed_at'],env['state'],correlation_max(env) if k=='pc' else None,js(env))
                c.execute('insert or replace into evidence values(?,?,?,?,?,?)',v)
                c.execute('insert into history values(?,?,?,?,?,?)',v)
                if k=='check' and ok:
                    if j['route']=='RA':cache_check_pc(c,i,tests,env['observed_at'])
                    route_pc(c,i)
                if k=='check' and j['route']=='RA' and (scope:=get(c,'basketReview:'+i)):
                    c.execute('delete from kv where k=?',('basketReview:'+i,))
                    if ok:finish_recheck(c,i,tests,scope)
                if k in SLOW_KINDS:finish_pc(c,i,k,ok,env)
        if end and k not in ('pnl','yearly'):
            with connect() as c:assess(c,i)

def worker(kinds=None):
    interval=0.5 if kinds and set(kinds).issubset(FAST_KINDS) else 1.0
    next_auto=0
    while True:
        try:
            if os.getenv('WQ_OFFLINE')=='1':
                time.sleep(2)
                continue
            if kinds and kinds[0] in SLOW_KINDS and time.monotonic()>=next_auto:
                next_auto=time.monotonic()+10
                schedule_pc(kinds[0])
            j=claim_job(kinds)
            if not j:
                time.sleep(interval)
                continue
            process_job(j)
        except Exception:
            logging.exception('verification')
            time.sleep(interval)

def start_workers():
    for _ in range(2):
        threading.Thread(target=worker,args=(FAST_KINDS,),daemon=True,name='wq-fast-worker').start()
    for kind in ('check',)+('pc',)*PC_SLOTS:
        threading.Thread(target=worker,args=((kind,),),daemon=True,name='wq-'+kind).start()
def refresh_info():
    import html
    comps=remote('/users/self/competitions')
    comps.raise_for_status()
    data={'at':now(),'competitions':[dict(name=x['name'],rank=(x.get('leaderboard') or {}).get('rank'),end=x['endDate']) for x in comps.json()['results']]}
    feed=remote('/users/self/messages?limit=60&offset=0')
    feed.raise_for_status()
    data['news']=[dict(title=x.get('title'),id=x.get('id'),date=x.get('dateCreated'),text=html.unescape(re.sub('<[^>]+>',' ',x.get('description') or ''))[:2500]) for x in feed.json()['results'] if x.get('type')=='ANNOUNCEMENT']
    with connect() as c:put(c,'info',data)
