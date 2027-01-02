from backend.platform.verification import *
from backend.platform import operator_ui
from backend.research import coverage_hub as coverage
from backend.platform import account_sync as account
from backend.research import multiplier as multcalc
from backend.research import analytics
from backend.research import ra_score
from backend.research import recommendations
from backend.research import research_status
from backend.tasks import work_queue
from collections import Counter
import numpy as np
import secrets, socket, io, shutil
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse,StreamingResponse
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager
sys.path.append(str(BASE/'vendor'))
PORT=int(os.getenv('WQ_PORT','8765'))
token=secrets.token_urlsafe()
key=DATA/'agent.key'
if not key.exists():key.write_text(secrets.token_urlsafe(32))
agentkey=key.read_text()
busy=threading.Lock()

OPS_COUNT_VER='genius_distinct_v2'

def _backfill_ops_count(c,limit=200000):
    need_full=get(c,'opsCountVer')!=OPS_COUNT_VER
    if need_full:
        rows=c.execute("select id,code from alpha where code is not null and coalesce(route,'') not like 'SA%'").fetchall()
    else:
        rows=c.execute("select id,code from alpha where ops_count is null and code is not null and coalesce(route,'') not like 'SA%' limit ?",(limit,)).fetchall()
    if not rows:
        if need_full:put(c,'opsCountVer',OPS_COUNT_VER)
        return 0
    updates=[(count_operators(code),rid) for rid,code in rows]
    c.executemany("update alpha set ops_count=? where id=?",updates)
    if need_full:put(c,'opsCountVer',OPS_COUNT_VER)
    return len(updates)

def sync(live=False):
    if not busy.acquire(False):return
    try:
        errors=[]
        def step(name,fn):
            try:fn()
            except Exception as ex:
                errors.append(name+': '+type(ex).__name__)
                logging.exception('sync %s',name)
        if live:
            step('提交池',refresh_pool)
            step('账户',refresh_info)
            step('Genius',account.refresh_genius)
        step('扫描',scan)
        from backend.tasks import task_acceptance
        step('批次对账',lambda:retry_local(lambda _:task_acceptance.reconcile_batches()))
        from backend.storage import ba_catalog
        step('字段目录',ba_catalog.sync)
        from backend.research import screening
        def refresh_screen():
            with connect() as c:
                full=get(c,'screenOpsVer')!=OPS_COUNT_VER
            screening.rebuild(fetch=not full,full=full)
            if full:
                with connect() as c:put(c,'screenOpsVer',OPS_COUNT_VER)
        step('粗筛',refresh_screen)
        def verify_local(attempt):
            with connect() as c:
                if attempt:c.execute('begin immediate')
                import_verifications(c)
                _backfill_ops_count(c)
        step('终验导入',lambda:retry_local(verify_local))
        step('覆盖',coverage.rebuild)
        step('倍率',multcalc.recompute_all)
        step('容量',account.latest_capacity)
        with connect() as c:put(c,'syncError','；'.join(errors))
    except Exception as ex:
        logging.exception('sync')
        with connect() as c:put(c,'syncError',type(ex).__name__)
    finally:busy.release()

def backup():
    from backend.storage import snapshots
    return snapshots.snapshot()

def schedule():
    while True:
        try:
            with connect() as c:
                budget=get(c,'autoBudget',0)
                if budget:
                    n=c.execute("select count(*) from events where kind='auto' and substr(at,1,10)=?",(now()[:10],)).fetchone()[0]
                    for r in c.execute("""select id from tracked_alpha where route!='RA' and grade in ('A','S') and submitted is null and stage in ('ACTIVE','STALE_POOL')
                    and not exists(select 1 from kv where k='passed:'||tracked_alpha.id)
                    and not exists(select 1 from kv where k='decision:'||tracked_alpha.id and json_extract(v,'$.verdicts.platform')='PASS')
                    and id not in (select target from events where kind='auto' and substr(at,1,10)=?) order by grade desc limit ?""",(now()[:10],max(0,budget-n))).fetchall():
                        if enqueue(c,r[0],1):event(c,'auto',r[0])
            with connect() as c:
                previous=get(c,'remoteAt',0)
                interval=get(c,'refreshInterval',0)
            if interval and time.time()-previous>=interval*60:
                with connect() as c:put(c,'remoteAt',time.time())
                sync(True)
                account.refresh_resources()
            else:sync()
        except Exception:logging.exception('scheduler')
        try:
            with connect() as c:last=get(c,'lastBackup')
            if last!=now()[:10]:
                backup()
                with connect() as c:put(c,'lastBackup',now()[:10])
        except Exception:logging.exception('backup')
        time.sleep(300)

@asynccontextmanager
async def lifespan(app):
    setup()
    operator_ui.init()
    with connect() as c:
        put(c,'reading',{})
        import_verifications(c)
        sync_pc_outcomes(c)
    start_workers()
    from backend.tasks import task_acceptance
    threading.Thread(target=task_acceptance.monitor,daemon=True).start()
    from backend.tasks import mining_watch
    threading.Thread(target=mining_watch.worker,daemon=True,name='mining-heartbeat').start()
    threading.Thread(target=recommendations.worker,args=(recommendation_plan,),daemon=True).start()
    for fn in [schedule,account.history_worker,account.status_worker]:threading.Thread(target=fn,daemon=True).start()
    yield
app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

@app.middleware('http')
async def guard(req:Request,next):
    host=req.headers.get('host')
    if host not in ('localhost:'+str(PORT),'127.0.0.1:'+str(PORT),'testserver') or req.headers.get('origin') not in (None,'http://'+host):return JSONResponse({},403)
    if req.url.path.startswith('/api/'):
        agent=req.headers.get('x-agent-key')==agentkey
        req.state.agent=agent
        if req.url.path!='/api/session' and not agent and req.headers.get('x-hub')!=token:return JSONResponse({},403)
        if agent and req.url.path.startswith(('/api/operator','/api/admin','/api/personal','/api/manage','/api/export')):return JSONResponse({},403)
        if agent and req.url.path=='/api/session':return JSONResponse({},403)
    res=await next(req)
    res.headers['Cache-Control']='no-store'
    res.headers['X-Frame-Options']='DENY'
    return res
@app.get('/api/session')
def session():return {'token':token}

def many(c,q,args=()):return [dict(r) for r in c.execute(q,args)]
def single(c,i):
    row=c.execute('select * from alpha where id=?',(i,)).fetchone()
    if not row:raise HTTPException(404,'Alpha 不存在')
    return dict(row)

PYR_ABBR={
    'ANALYST':'ANL','BROKER':'BRK','EARNINGS':'ERN','FUNDAMENTAL':'FND',
    'IMBALANCE':'IMB','INSIDERS':'INS','INSTITUTIONS':'IST','MACRO':'MAC',
    'MODEL':'MDL','NEWS':'NWS','OPTION':'OPT','OTHER':'OTH','PV':'PV',
    'RISK':'RSK','SENTIMENT':'SNT','SHORTINTEREST':'SI','SOCIALMEDIA':'SOC',
}

def _pyramid_ctx(c):
    inv=coverage.current_inventory(c)
    return inv.get('pyramids') or {},cfg['pyramid_completion']['min_alpha_count']

def _extract_pyramids(m,asset,mult_info,pyr_ctx):
    counts,threshold=pyr_ctx
    names=[]
    for src in ((mult_info or {}).get('pyramids') if isinstance(mult_info,dict) else None, asset.get('pyramids') if isinstance(asset,dict) else None):
        for p in src or []:
            nm=p.get('name') if isinstance(p,dict) else (p if isinstance(p,str) else None)
            if nm and nm not in names:names.append(nm)
    if not names and m.get('pyramid'):
        for part in str(m['pyramid']).replace(',',';').split(';'):
            nm=part.strip()
            if nm and nm not in names:names.append(nm)
    out=[]
    for nm in names:
        parts=nm.split('/')
        cat=parts[2].upper() if len(parts)>=3 else nm.upper()
        cnt=int(counts.get(nm,0) or 0)
        out.append(dict(name=nm,cat=cat,abbr=PYR_ABBR.get(cat,cat[:3]),count=cnt,threshold=threshold,lit=cnt>=threshold))
    return out

def view(c,a,pyr_ctx=None,coarse=None):
    a=dict(a)
    a.update(ra_score.for_row(c,a,cfg))
    a['source_stage']=a['stage']
    if coarse is None:
        coarse=research_status.coarse_ids(c,cfg,[a['id']],variants=True)
    a['stage']=research_status.display_stage(a['id'],a['source_stage'],coarse)
    m=json.loads(a.pop('meta',None) or '{}')
    metrics=m.get('metrics') or {}
    a['role']=m.get('role')
    study=get(c,'study:'+a['id'],{})
    if study.get('route')==a['route'] and study.get('at','')>(m.get('observed_at') or ''):
        m.update(verdicts=study.get('verdicts'),observed_at=study.get('at'))
    screen=c.execute('select representative,peers,phase from screen_result where id=?',(a['id'],)).fetchone()
    if screen:
        a.update(dict(screen))
        if screen['phase']=='SCREEN':
            audit=c.execute('select body from screen_audit where id=?',(a['id'],)).fetchone()
            if audit:a['screenAudit']=json.loads(audit[0])
        if a['stage'] not in ('RETIRED','PARKED','SUBMITTED') and (screen['phase']=='CORRELATED' or not a['stage'] or a['stage']=='SHORTLIST'):
            a['stage']={'PLATFORM':'READY_REVIEW','CORRELATED':'WAIT_CHECK'}.get(screen['phase'],'SHORTLIST')
    decision=get(c,'decision:'+a['id'],{})
    a.update(pc=decision.get('pc',metrics.get('prod_corr')),ppc=decision.get('ppc',metrics.get('ppc')),sc=decision.get('sc',metrics.get('self_corr')),verdicts=decision.get('verdicts',m.get('verdicts',{})),observed=decision.get('at',m.get('observed_at')),summary=m.get('expression_summary'),pyramid=m.get('pyramid'),grade=decision.get('grade') or a.get('grade'))
    if a['route'] in SA_ROUTES:
        a['sc']=get(c,'saSC:'+a['id'],{}).get('value',a['sc'])
        a['pc']=get(c,'saPC:'+a['id'],{}).get('value',a['pc'])
    if a['route']=='PPA':
        a['ppc']=get(c,'ppaPPC:'+a['id'],{}).get('value',a['ppc'])
    kind='ppc' if a['route']=='PPA' else 'pc'
    if a[kind] is None:a[kind]=get(c,'study_'+kind+':'+a['id'],{}).get('value')
    if a['route']=='RA':
        pc=c.execute("select val,at from evidence where id=? and kind='pc' and state='COMPLETE'",(a['id'],)).fetchone()
        if pc and pc[0] is not None:a.update(pc=pc[0],pcAt=pc[1])
    tags_list=json.loads(a.get('tags') or '[]')
    a['selected']='PowerPoolSelected' in tags_list
    a['tagsList']=tags_list
    asset=json.loads(a.pop('asset',None) or '{}')
    a['assetStatus']=asset.get('status')
    a['vf']=decision.get('report',{}).get('vf_tier') or m.get('vf_tier') or metrics.get('vf_tier')
    if a['route'].startswith('SA'):
        a['ops']=None
    else:
        a.update(complexity(a.get('code'),cfg['execution']))
    a['settings']=json.loads(a['settings'] or '{}')
    a['mult_info']=json.loads(a['mult_info']) if isinstance(a.get('mult_info'),str) and a['mult_info'] else a.get('mult_info')
    if a['route'].startswith('SA'):
        a.update(ppc=None,pyramid=None,pyramids=[],mult=None,mult_info=None,selected=False,vf=None,grade=None,atom=0)
    else:
        pyrs=_extract_pyramids(m,asset,a['mult_info'],pyr_ctx or _pyramid_ctx(c))
        a['pyramids']=pyrs
        if not a.get('pyramid') and pyrs:
            a['pyramid']=', '.join(p['name'] for p in pyrs)
    proof=prior_pass(c,a)
    outcome=c.execute('select * from pc_outcome where id=? and route=?',(a['id'],a['route'])).fetchone()
    if outcome and not a['submitted'] and a['stage'] not in ('RETIRED','PARKED','SUBMITTED'):
        a.update(pc=outcome['pc'],pcAt=outcome['at'],pcGrade=outcome['grade'],originalGrade=a.get('grade'),
                 grade=outcome['grade'] or a.get('grade'),vf=outcome['vf'] or a['vf'])
        if outcome['discarded']:
            a['stage']='PC_DISCARDED'
            for kind in ('PC','SC'):
                failure=get(c,'rejected'+kind+':'+a['id'],{})
                if failure.get('route')==a['route'] and failure.get('reason'):
                    a['rejection']=failure
                    if kind=='SC':a.update(stage='SC_DISCARDED',sc=failure['value'])
        elif not proof:a['stage']='WAIT_CHECK'
    local=local_signals(c,a['id']).get(a['id']) if screen else None
    a['localReady']=bool(local)
    a['ready']=bool(not a['submitted'] and a['id'] not in dispatched_ids(c) and a['stage'] not in ('RETIRED','PARKED','SUBMITTED','PC_DISCARDED','SC_DISCARDED')
                    and a['route'] in ROUTES and (local or proof or (decision and not signal_status(c,a,decision,submission=True)[1])))
    if a['route']=='PPA' and number(a['ppc']) and a['ppc']>=cfg['project_gates']['PPA']['power_pool_correlation_lt']:
        a['ready']=False
    if a['ready']:
        a['passedAt']=proof.get('at') or (None if local else a['observed'])
        a['grade']=a.get('grade') or proof.get('grade')
        a['stage']='LOCAL_READY' if local else 'CHECK_PASSED'
    if a['route']!='PPA' and not a['submitted']:
        a['basketSC']=get(c,'basketSC:'+a['id'])
    a['recommended']=a['ready'] and a.get('flag') not in ('暂搁','待优化','待复查') and all(a['verdicts'].get(k)=='PASS' for k in ('project','robustness'))
    return a

prefix="select a.*,p.star,p.note,p.rating,p.flag from alpha a left join personal p using(id) "
PC_SQL="""coalesce((select pc from pc_outcome o where o.id=a.id and o.route=a.route),case when a.route='RA' then
    (select val from evidence e where e.id=a.id and e.kind='pc' and e.state='COMPLETE') end,
    json_extract(d.v,'$.pc'),json_extract(a.meta,'$.metrics.prod_corr'),
    (select json_extract(v,'$.value') from kv where k='study_pc:'||a.id and a.route!='PPA'))"""
SORT_META={
    'id':('a.id','asc',False,False),
    'grade':("case coalesce(json_extract(d.v,'$.grade'),a.grade) when 'S' then 4 when 'A' then 3 when 'B' then 2 when 'C' then 1 else null end",'desc',True,False),
    'route':('a.route','asc',False,False),
    'region':('a.region','asc',False,False),
    'sh':('a.sh','desc',False,False),
    'Sharpe':('a.sh','desc',False,False),
    'fit':('a.fit','desc',False,False),
    'Fitness':('a.fit','desc',False,False),
    'turn':('a.turn','asc',False,False),
    'dd':('a.dd','asc',False,False),
    '低回撤':('a.dd','asc',False,False),
    'ret':('a.ret','desc',False,False),
    'pc':(PC_SQL,'asc',True,False),
    'ppc':("coalesce((select json_extract(v,'$.value') from kv where k='ppaPPC:'||a.id),json_extract(d.v,'$.ppc'),json_extract(a.meta,'$.metrics.ppc'))",'asc',True,False),
    'sc':("coalesce((select json_extract(v,'$.value') from kv where k='saSC:'||a.id),json_extract(d.v,'$.sc'),json_extract(a.meta,'$.metrics.self_corr'))",'asc',True,False),
    'mult':('a.mult','desc',False,False),
    'ops':('a.ops_count','asc',False,False),
    'created':('datetime(a.created)','desc',False,False),
    '最新':('datetime(a.created)','desc',False,False),
    'observed':("datetime(coalesce(json_extract(d.v,'$.at'),json_extract(a.meta,'$.observed_at')))",'desc',True,False),
    'submitted':("case when a.submitted='UNKNOWN' then null else datetime(a.submitted) end",'desc',False,False),
    '提交时间':("case when a.submitted='UNKNOWN' then null else datetime(a.submitted) end",'desc',False,False),
    'stage':('a.stage','asc',False,False),
    'rating':("case p.rating when 'S' then 4 when 'A' then 3 when 'B' then 2 when 'C' then 1 else null end",'desc',False,False),
    'selected':("case when a.tags like '%PowerPoolSelected%' then 1 else 0 end",'desc',False,True),
    'pyramid':("json_extract(a.meta,'$.pyramid')",'asc',False,False),
}
CREATED_WINDOWS={'24h':'-1 day','3d':'-3 days','7d':'-7 days','30d':'-30 days','90d':'-90 days'}

def listing(c,tab='候选池',q='',grade='',route='',region='',sort='推荐',page=0,size=40,group='',order='',created='',gate='',status='',tag='',sub_days='',unlit='',max_ops='',max_pc='',max_sc='',min_sh='',variants='',ra_band=''):
    base_where=[{'全库筛选':'1','研究池':'1','候选台账':'1','已提交':'a.submitted is not null','PPA':'a.submitted is not null and a.eligible=1','已选':'a.submitted is not null and a.tags like \'%PowerPoolSelected%\'','退役带标签':"a.submitted is not null and a.tags like '%PowerPoolSelected%' and coalesce(json_extract(a.asset,'$.status'),'')!='ACTIVE'",'已停放':"a.stage='PARKED'",'收藏':'p.star=1','待优化':"p.flag='待优化'",'已淘汰':"a.stage='RETIRED'",'待复查':"(a.stage='STALE_POOL' or p.flag='待复查') and a.submitted is null",'暂搁':"p.flag='暂搁'",'未选 PPA':"a.submitted is not null and a.eligible=1 and a.tags not like '%PowerPoolSelected%'",'全部回测':'1','达标回测':'1','篮子':'a.id in (select id from basket)'}.get(tab,'0')]
    base_args=[]
    pool=tab in ('候选池','提交候选','可提交')
    grade_sql="coalesce((select grade from pc_outcome o where o.id=a.id and o.route=a.route),json_extract(d.v,'$.grade'),a.grade)"
    pc_sql=PC_SQL
    sc_sql="coalesce((select json_extract(v,'$.value') from kv where k='saSC:'||a.id),json_extract(d.v,'$.sc'),json_extract(a.meta,'$.metrics.self_corr'))"
    expanded=variants=='1' or bool(q.strip()) or tab not in ('全库筛选','候选台账','研究池','粗筛','达标回测','全部回测')
    if not expanded:
        base_where.append("a.id not in (select id from screen_result where representative!=id)")
    coarse=research_status.coarse_ids(c,cfg,variants=expanded) if tab=='粗筛' or sort=='stage' else None
    if tab=='待终验':
        base_args.append(js(list(local_signals(c))))
        base_where=["a.id in (select id from screen_result where phase='CORRELATED')",
                    "a.id not in (select value from json_each(?))",
                    "not exists(select 1 from kv where k='decision:'||a.id and json_extract(v,'$.verdicts.platform') in ('PASS','FAIL'))"]
    if tab=='粗筛':
        base_where=['a.id in (select value from json_each(?))']
        base_args=[js(sorted(coarse))]
    if pool or tab=='待复查':
        passed=platform_candidates(c,review=not pool)
        if tab in ('候选池','提交候选'):
            passed={**dict.fromkeys(pc_candidates(c)),**passed}
        base_where=['a.id in (select key from json_each(?))',"coalesce(a.stage,'')!='RETIRED'"]
        base_args=[js(passed)]
    if tab=='废弃区':
        base_where=["a.id in (select id from pc_outcome where discarded)",
                    "exists(select 1 from pc_outcome o where o.id=a.id and o.route=a.route)",
                    "coalesce(a.stage,'') not in ('RETIRED','PARKED','SUBMITTED')"]
    if region:
        base_where.append('a.region=?');base_args.append(region)
    if grade:
        base_where.append(grade_sql+"=?");base_args.append(grade)
    if gate=='mult':
        base_where.append('a.mult>1')
    if unlit=='1':
        inv=coverage.current_inventory(c)
        thr=cfg['pyramid_completion']['min_alpha_count']
        lit=sorted(k for k,v in (inv.get('pyramids') or {}).items() if isinstance(v,(int,float)) and v>=thr)
        base_where.append("coalesce(a.route,'') not like 'SA%'")
        base_where.append("""(
            exists (select 1 from json_each(coalesce(json_extract(a.mult_info,'$.pyramids'),'[]')) jp
                    where json_extract(jp.value,'$.name') is not null
                    and json_extract(jp.value,'$.name') not in (select value from json_each(?)))
            or (json_extract(a.meta,'$.pyramid') is not null and json_extract(a.meta,'$.pyramid')!=''
                and json_extract(a.meta,'$.pyramid') not in (select value from json_each(?)))
        )""")
        base_args+=[js(lit),js(lit)]
    # The scheduler owns the migration. Reads can race it on a large ledger.
    ops_expr='a.ops_count'
    if (max_ops or sort in ('ops','推荐')) and get(c,'opsCountVer')!=OPS_COUNT_VER:
        c.create_function('genius_count',1, count_operators, deterministic=True)
        ops_expr="case when coalesce(a.route,'') not like 'SA%' then genius_count(a.code) end"
    if max_ops:
        try:
            op_lim=int(max_ops)
            base_where.append(f"({ops_expr})<=?")
            base_args.append(op_lim)
        except ValueError:pass
    if max_pc:
        try:
            pc_lim=float(max_pc)
            base_where.append(f"{pc_sql} is not null and {pc_sql}<=?")
            base_args.append(pc_lim)
        except ValueError:pass
    if max_sc:
        try:
            sc_lim=float(max_sc)
            base_where.append(f"{sc_sql} is not null and {sc_sql}<=?")
            base_args.append(sc_lim)
        except ValueError:pass
    if min_sh:
        try:
            sh_min=float(min_sh)
            base_where.append("a.sh is not null and a.sh>=?")
            base_args.append(sh_min)
        except ValueError:pass
    if status:
        if status=='INACTIVE':
            base_where.append("coalesce(json_extract(a.asset,'$.status'),'')!='ACTIVE'")
        else:
            base_where.append("json_extract(a.asset,'$.status')=?");base_args.append(status)
    if tag:
        base_where.append("a.tags like ?");base_args.append('%'+tag+'%')
    if sub_days:
        if sub_days in CREATED_WINDOWS:
            base_where.append("a.submitted is not null and a.submitted!='UNKNOWN' and datetime(a.submitted)>=datetime('now',?)")
            base_args.append(CREATED_WINDOWS[sub_days])
    if created:
        if created in CREATED_WINDOWS:
            base_where.append("a.created is not null and a.created!='' and datetime(a.created)>=datetime('now',?)")
            base_args.append(CREATED_WINDOWS[created])
        elif re.fullmatch(r'\d{4}-\d{2}-\d{2}',created):
            base_where.append("a.created is not null and a.created!='' and datetime(a.created)>=datetime(?)")
            base_args.append(created+' 00:00:00')
    if q:
        base_where.append("(a.id like ? or a.code like ? or a.meta like ? or p.note like ?)")
        base_args+=['%'+q+'%']*4
    spec=SORT_META.get(sort)
    need_dec=bool(pool or grade or max_pc or max_sc or sort=='推荐' or (spec and spec[2]))
    joins=" left join personal p on p.id=a.id"+(" left join kv d on d.k='decision:'||a.id" if need_dec else "")
    # Pool and review IDs already use the official verification rules above.
    source='tracked_alpha'
    if pool or tab=='待复查':
        source='alpha'
    elif tab in ('已提交','PPA','已选','未选 PPA','退役带标签'):
        source='hub_alpha'
    elif tab in ('已停放','已淘汰','废弃区'):
        source='alpha'
        base_where.append('a.submitted is null')
    if ra_band or sort in ('推荐','raScore'):
        scores=ra_score.index(c,cfg,passed if pool or tab=='待复查' else None) if group!='SA' else {}
        c.create_function('ra_points',1,scores.get)
        if ra_band in ('pass','below','pending'):
            base_where.append("a.route='RA'")
            if ra_band=='pending':base_where.append("ra_points(a.id) is null")
            else:
                base_where.append("ra_points(a.id) "+('>=?' if ra_band=='pass' else '<?'))
                base_args.append(ra_score.minimum(cfg))
    ra_cnt,sa_cnt=c.execute("select coalesce(sum(coalesce(a.route,'') not like 'SA%'),0),coalesce(sum(coalesce(a.route,'') like 'SA%'),0) from "+source+" a"+joins+" where "+' and '.join(base_where),base_args).fetchone()
    counts={'RA':ra_cnt,'SA':sa_cnt}
    where=list(base_where)
    args=list(base_args)
    if group=='SA':where.append("coalesce(a.route,'') like 'SA%'")
    elif group=='RA':where.append("coalesce(a.route,'') not like 'SA%'")
    if route:
        if route=='ATOM':where.append("a.atom=1")
        elif route=='SA' and group!='SA':where.append("a.route like 'SA%'")
        else:where.append('a.route=?');args.append(route)
    tail=' where '+' and '.join(where)
    if sort=='raScore':
        spec=('ra_points(a.id)','desc',False,False)
    if spec:
        expr,default_dir,_,no_null=spec
        if sort=='ops':expr=ops_expr
        if sort=='stage':
            c.create_function('display_stage',2,lambda i,s:research_status.display_stage(i,s,coarse))
            expr='display_stage(a.id,a.stage)'
        if sort=="grade":expr=expr.replace("coalesce(json_extract(d.v,'$.grade'),a.grade)",grade_sql)
        direction=order if order in ('asc','desc') else default_dir
        null_guard='' if no_null else f"nullif({expr},'') is null asc,"
        order_sql=f"{null_guard}{expr} {direction},a.sh desc,a.id"
    elif sort=='推荐':
        execution=cfg['execution']
        def adjusted(sh,ops,route):
            if str(route).startswith('SA') or sh is None:return sh
            if ops is None or ops>execution['max_distinct_operators']:return None
            return sh-operator_penalty(ops,execution)/100
        c.create_function('genius_adjusted',3,adjusted)
        order_sql=f"case when ra_points(a.id)>={ra_score.minimum(cfg)} then 0 when ra_points(a.id) is null then 1 else 2 end,ra_points(a.id) desc,case {grade_sql} when 'S' then 1 when 'A' then 2 when 'B' then 3 when 'C' then 4 else 5 end,a.sh is null,genius_adjusted(a.sh,{ops_expr},a.route) desc,a.id"
    else:
        order_sql="a.sh is null,a.sh desc,a.id"
    if not route:count=counts[group] if group in counts else ra_cnt+sa_cnt
    else:count=c.execute("select count(*) from "+source+" a"+joins+tail,args).fetchone()[0]
    pyr_ctx=_pyramid_ctx(c)
    rows=c.execute("select a.*,p.star,p.note,p.rating,p.flag from "+source+" a"+joins+tail+' order by '+order_sql+' limit ? offset ?',args+[size,page*size]).fetchall()
    if coarse is None:
        coarse=research_status.coarse_ids(c,cfg,[r['id'] for r in rows],variants=True)
    items=[view(c,a,pyr_ctx,coarse) for a in rows]
    if pool:
        for item in items:
            at=passed[item['id']]
            if not at:
                item['observed']=item.get('pcAt')
                item['check_current']=False
                continue
            item['observed']=at
            item['passedAt']=at
            item['check_current']=current_evidence('check',at,get(c,'poolChange','')) if at else False
    return dict(total=count,counts=counts,items=items)

@app.get('/api/alphas')
def alphas(tab:str='候选池',q:str='',grade:str='',route:str='',region:str='',sort:str='推荐',page:int=0,group:str='',order:str='',created:str='',gate:str='',status:str='',tag:str='',sub_days:str='',unlit:str='',max_ops:str='',max_pc:str='',max_sc:str='',min_sh:str='',variants:str='',ra_band:str=''):
    with connect() as c:return listing(c,tab,q,grade,route,region,sort,page,group=group,order=order,created=created,gate=gate,status=status,tag=tag,sub_days=sub_days,unlit=unlit,max_ops=max_ops,max_pc=max_pc,max_sc=max_sc,min_sh=min_sh,variants=variants,ra_band=ra_band)

def series(c,i):
    if not valid(i):raise HTTPException(422,'ID 格式不正确')
    r=c.execute("select body from evidence where id=? and kind='pnl' and state='COMPLETE'",(i,)).fetchone()
    d=json.loads(r[0]) if r else read(STATE/'pnl_cache'/(i+'.json'))
    if not d:
        a=single(c,i)
        path=(SOURCE/(json.loads(a['meta'] or '{}').get('pnl_path') or '.')).resolve()
        if path.is_relative_to(SOURCE) and path.suffix=='.json':d=read(path)
    records=(d.get('body') or d).get('records',[])
    points=([r.get('date'),r.get('pnl')] if isinstance(r,dict) else r for r in records)
    return [[r[0],r[1]] for r in points if isinstance(r,list) and len(r)>=2 and isinstance(r[0],str) and number(r[1])]

def yearly_stats(c,i):
    if not valid(i):return None
    r=c.execute("select at,body from evidence where id=? and kind='yearly' and state='COMPLETE'",(i,)).fetchone()
    if not r:return None
    try:return analytics.parse_yearly_stats(json.loads(r[1]),r[0])
    except Exception:return None

@app.get('/api/work-queue')
def work_status(compact:bool=False):
    return work_queue.snapshot(compact)

@app.get('/api/recommendations')
def recommendation_plan():
    from backend.api.actions import returns
    return recommendations.cached_plan(returns,yearly_stats)

@app.get('/api/screen-history')
def screen_history_rows(q:str='',before:int=0):
    with connect() as c:
        args=[]
        conditions=[]
        if q.strip():
            conditions.append('l.id=?')
            args.append(q.strip())
        if before:
            conditions.append('l.seq<?')
            args.append(before)
        where=' where '+' and '.join(conditions) if conditions else ''
        return many(c,"""select l.seq,l.id,l.at,l.mode,l.reason,a.created,s.first_at,s.last_at,
            json_extract(l.body,'$.against') as against from screen_log l
            left join alpha a on a.id=l.id left join screen_current s on s.id=l.id"""
            +where+' order by l.seq desc limit 101',args)

@app.get('/api/detail/{i}')
def detail(i:str):
    if not valid(i):raise HTTPException(400)
    with connect() as c:
        a=single(c,i)
        if not a['submitted'] and not c.execute("""select 1 from tracked_alpha where id=? union all
                select 1 from basket where id=? union all select 1 from kv where k=? union all
                select 1 from pc_outcome where id=? union all
                select 1 from alpha where id=? and (stage in ('PARKED','RETIRED','READY_REVIEW','STALE_POOL')
                     or id in (select id from personal where flag='待复查') or exists(select 1 from kv where k='decision:'||alpha.id))""",
                (i,i,'passed:'+i,i,i)).fetchone():
            raise HTTPException(404,'请从全库筛选结果选择 Alpha')
        is_sa=(a.get('route') or '').startswith('SA')
        pnl_pts=series(c,i)
        return dict(contribution=None if is_sa else coverage.delta(c,[i]),item=view(c,c.execute(prefix+' where id=?',(i,)).fetchone()),meta=json.loads(a['meta'] or '{}'),asset=json.loads(a['asset'] or '{}'),pnl=pnl_pts,pnlHealth=analytics.pnl_health(pnl_pts),yearly=yearly_stats(c,i),sources=many(c,'select * from origins where id=?',(i,)),opinions=[json.loads(x[0]) for x in c.execute('select entry from opinions where id=?',(i,))],checks=many(c,'select kind,state,at,val from history where id=? order by at desc limit 20',(i,)),decision=get(c,'decision:'+i))

@app.post('/api/research-reference')
def research_reference(b:dict):
    from lib.webdata import reference
    region,delay=b.get('region'),b.get('delay')
    ids,methods=b.get('dataset_ids'),b.get('methods')
    if not isinstance(region,str) or not re.fullmatch('[A-Za-z]{3}',region) or type(delay) is not int or delay not in (0,1):
        raise HTTPException(422,'请指定地区和 Delay 0 或 1')
    if not isinstance(ids,list) or not 1<=len(ids)<=10 or not all(isinstance(x,str) and re.fullmatch('[a-zA-Z0-9_-]{1,80}',x) for x in ids):
        raise HTTPException(422,'请指定 1–10 个数据集 ID')
    if methods is not None:
        if not isinstance(methods,list) or len(methods)>32 or not all(isinstance(x,str) and re.fullmatch('[a-zA-Z0-9_]{1,64}',x) for x in methods):
            raise HTTPException(422,'中性化参数应为方法名称列表')
        methods=[x.upper() for x in methods]
    return reference(region,delay,ids,root=SOURCE,methods=methods,detail=True)

@app.get('/api/catalog')
def catalog_view(region:str='',delay:str='',universe:str='',dataset:str='',q:str='',page:int=0,size:int=30):
    with connect() as c:
        dw=['1'];da=[]
        fw=['1'];fa=[]
        if region:
            dw.append('region=?');da.append(region);fw.append('region=?');fa.append(region)
        if delay!='':
            try:
                d_int=int(delay)
                dw.append('delay=?');da.append(d_int);fw.append('delay=?');fa.append(d_int)
            except ValueError:pass
        if universe:
            dw.append('universe=?');da.append(universe);fw.append('universe=?');fa.append(universe)
        if dataset:
            fw.append('dataset_id=?');fa.append(dataset)
        if q:
            like='%'+q+'%'
            dw.append('(id like ? or name like ? or description like ?)');da+=[like]*3
            fw.append('(id like ? or dataset_id like ? or description like ?)');fa+=[like]*3
        ds=many(c,'select * from datasets where '+' and '.join(dw)+' order by coalesce(alpha_count,0) desc,id limit 60',da)
        ftotal=c.execute('select count(*) from hub_fields where '+' and '.join(fw),fa).fetchone()[0]
        fs=many(c,'select * from hub_fields where '+' and '.join(fw)+' order by coalesce(user_count,0) desc,id limit ? offset ?',fa+[size,page*size])
        ops_n=len(get(c,'operatorsCatalog',{}) or {})
        return dict(datasets=ds,fields=fs,fields_total=ftotal,operators_count=ops_n)

@app.get('/api/storage')
def storage_view():
    with connect() as c:return storage_stats(c)

def _base_pyramids(c):
    live=get(c,'pyramidAlphas',{}) or {}
    if live.get('pyramids'):
        return live['pyramids'],live.get('at')
    pool=read(STATE/'submitted_pool.json')
    return (pool.get('pyramids_body') or {}).get('pyramids',[]),pool.get('observed_at')

@app.get('/api/pyramids')
def pyramids_view(preset:str='quarter',start:str='',end:str=''):
    with connect() as c:
        base,at=_base_pyramids(c)
        threshold=cfg['pyramid_completion']['min_alpha_count']
        data=analytics.pyramid_matrix(c,base,preset=preset,start=start or None,end=end or None,threshold=threshold)
        data['at']=at
        return data

@app.get('/api/resources')
def live_resources():
    account.status_visible()
    with connect() as c:return account.resources(c)

@app.get('/api/home')
def home():
    from lib.runner import platform_day
    day=platform_day()
    quota={'day':day}
    if (STATE/'queue.sqlite3').exists():
        q=sqlite3.connect((STATE/'queue.sqlite3').as_uri()+'?mode=ro',uri=True)
        try:
            quota['sim']=q.execute('select coalesce(sum(json_array_length(payload)),0) from batches where booked_day=?',(day,)).fetchone()[0]
            quota['states']=dict(q.execute('select state,count(*) from batches where booked_day=? group by state',(day,)))
        finally:q.close()
    strategy=read(STATE/'genius/strategy.json')
    board=read(STATE/'genius/account.json').get('body',{}).get('leaderboard') or {}
    board={k:board.get(k) for k in ['geniusLevel','rank','pyramidCount','alphaCount','combinedPowerPoolAlphaPerformance']}
    th=read(STATE/'ppa_themes.json')
    themes=th.get('active_ppa_themes',[])+th.get('other_active_themes_not_ppa_eligibility',[])
    themes=[{k:t.get(k) for k in ['name','region','delay','start_date','end_date_as_announced','regular_multiplier','requirement','announcement_id','underutilized_fields_required','recommended_dataset_ids_by_region']} for t in themes if (t.get('end_date_as_announced') or '')>=now()[:10] and (t.get('start_date') or '')<=now()[:10]]
    pool=read(STATE/'submitted_pool.json')
    with connect() as c:
        coarse=research_status.coarse_ids(c,cfg)
        basket=[]
        for r in c.execute(prefix+' join basket b using(id) order by pos').fetchall():
            item=view(c,r,coarse=coarse)
            item['readiness']=operator_ui.basket_readiness(c,dict(r))
            basket.append(item)
        stats=dict(c.execute("""select count(*) submitted,
        coalesce(sum(tags like '%PowerPoolSelected%'),0) selected,
        coalesce(sum(tags like '%PowerPoolSelected%' and coalesce(json_extract(asset,'$.status'),'')!='ACTIVE'),0) retiredSelected
        from alpha where submitted is not null""").fetchone())
        stats.update(c.execute("""select count(*) total,coalesce(sum(stage='STALE_POOL'),0) stalePool,
            count(*) filter(where route='RA') ra,count(*) filter(where route='PPA') ppa,
            count(*) filter(where route like 'SA%') sa from tracked_alpha where id not in (select id from screen_result where representative!=id)""").fetchone())
        stats["screen"]=dict(get(c,'screenStats',{}),cursor=get(c,'screenCursor',''))
        stats["shortlist"]=len(coarse)
        jobs=[dict(row) for row in work_queue.daily_jobs(c,work_queue.queue_day())]
        auto_counts=Counter(j['state'] for j in jobs if j['automatic'])
        auto=dict(running=auto_counts['QUEUED'],done=auto_counts['DONE'],unknown=auto_counts['UNKNOWN'])
        auto['waiting']=c.execute("""select count(*) from alpha a join screen_audit s using(id)
            where a.id in (select value from json_each(?)) and s.reason='passed'
            and a.route in ('RA','SA_OWN','SA_NOT_OWN')
            and not exists(select 1 from kv where k='auto_pc:'||a.id)""",(js(sorted(coarse)),)).fetchone()[0]
        stats['autoPC']=dict(auto,enabled=get(c,'autoPC',True),thresholds=pc_thresholds(c),offline=os.getenv('WQ_OFFLINE')=='1')
        ready=set(platform_candidates(c))
        stats["ready"]=len(ready)
        stats["candidates"]=len(ready | pc_candidates(c))
        trend=many(c,"select substr(created,1,10) day,count(*) n from tracked_alpha where id not in (select id from screen_result where representative!=id) and created is not null group by day order by day desc limit 14")
        quota['submitted']=c.execute('select count(*) from alpha where substr(submitted,1,10)=?',(day,)).fetchone()[0]
        news=get(c,'info',{}).get('news',[])
        # Match dated, verified local policy to the account announcement.
        if '2026-12-07'<=day<='2027-01-03' and any(m['id']=='A6bGlLA' for m in news) and not any(t.get('announcement_id')=='A6bGlLA' for t in themes):
            themes.append(dict(name='USA/D1 TOP1000',announcement_id='A6bGlLA',end_date_as_announced='2027-01-03',regular_multiplier=2,requirement='USA · D1 · TOP1000，额外倍率以平台核定为准'))
        today_d=datetime.fromisoformat(day).date()
        for t in themes:
            end_s=t.get('end_date_as_announced')
            if end_s:
                try:t['days_left']=(datetime.fromisoformat(end_s[:10]).date()-today_d).days
                except Exception:pass
            if t.get('announcement_id')=='A6bGlLA':
                base="region='USA' and json_extract(settings,'$.delay')=1 and json_extract(settings,'$.universe')='TOP1000' and route not like 'SA%'"
                t['matched']=c.execute("select count(*) from tracked_alpha where id not in (select id from screen_result where representative!=id) and mult>1 and "+base).fetchone()[0]
                t['submitted']=c.execute("select count(*) from alpha where submitted is not null and substr(submitted,1,10)>='2026-12-07' and "+base).fetchone()[0]
            elif t.get('announcement_id')=='AdLZwbA':
                base="json_extract(settings,'$.delay')=1 and route not like 'SA%' and (eligible=1 or route='PPA') and json_extract(mult_info,'$.underutilized')=1"
                t['matched']=c.execute("select count(*) from alpha where id in (select value from json_each(?)) and route='PPA' and "+base,(js(sorted(coarse)),)).fetchone()[0]
                t['submitted']=c.execute("select count(*) from alpha where submitted is not null and substr(submitted,1,10)>='2026-12-21' and "+base).fetchone()[0]
        uncertain=c.execute("select count(*) from intents where state='UNCERTAIN'").fetchone()[0] if c.execute("select 1 from sqlite_master where type='table' and name='intents'").fetchone() else 0
        pending=[j['kind'] for j in jobs if j['state']=='QUEUED']
        pending_jobs=len(pending)
        fast_jobs=sum(kind in FAST_KINDS for kind in pending)
        slow_jobs=sum(kind in SLOW_KINDS for kind in pending)
        unknown_jobs=sum(j['state']=='UNKNOWN' for j in jobs)
        stale_review=len(platform_candidates(c,review=True))
        handoff_n=c.execute("select count(*) from task where state='HANDOFF'").fetchone()[0]
        blocked_n=c.execute("select count(*) from task where state='BLOCKED'").fetchone()[0]
        sync_err=get(c,'syncError') or ''
        basket_blocked=sum(1 for b in basket if b['readiness']['blockers'])
        todos=[]
        if uncertain:todos.append(dict(kind='uncertain',level='danger',title='平台操作回执待核实',count=uncertain,detail='有未确认结果的操作已冻结，需先只读对账'))
        if sync_err:todos.append(dict(kind='syncError',level='danger',title='最近同步异常 · '+sync_err,count=1,detail='打开系统设置检查日志并重试'))
        if stats['retiredSelected']:todos.append(dict(kind='retiredSelected',level='danger',title='退役/非活跃仍带 PP 标签',count=stats['retiredSelected'],detail='已提交池中存在非 ACTIVE 但仍标 PowerPoolSelected 的资产'))
        if basket_blocked:todos.append(dict(kind='basketBlocked',level='warn',title='提交篮子待核对',count=basket_blocked,detail=f'共 {len(basket)} 条在篮，其中 {basket_blocked} 条尚有阻断项'))
        if pending_jobs or unknown_jobs:todos.append(dict(kind='jobs',level='warn' if unknown_jobs else 'info',title='终验队列待处理',count=pending_jobs+unknown_jobs,detail=f'快通道 {fast_jobs} · 慢通道 {slow_jobs} · 异常待补 {unknown_jobs}'))
        if stale_review:todos.append(dict(kind='staleReview',level='warn',title='待复查候选',count=stale_review,detail='缺少通过记录或手工标记待复查的候选'))
        if handoff_n:todos.append(dict(kind='handoff',level='info',title='待接手研究任务',count=handoff_n,detail='已完成交接等待认领的研究任务'))
        if blocked_n:todos.append(dict(kind='blocked',level='warn',title='已阻塞研究任务',count=blocked_n,detail='需要排查原因或介入处理'))
        base_pyrs,pyr_at=_base_pyramids(c)
        pyr_matrix=analytics.pyramid_matrix(c,base_pyrs,preset='quarter',threshold=cfg['pyramid_completion']['min_alpha_count'])
        pyr_matrix['at']=pyr_at
        genius_live=get(c,'geniusLive',{}) or {}
        genius_data=analytics.genius_overview(genius_live,strategy,board)
        if genius_live.get('summary',{}).get('leaderboard'):
            lb=genius_live['summary']['leaderboard']
            board={k:lb.get(k) for k in ['geniusLevel','rank','pyramidCount','alphaCount','combinedPowerPoolAlphaPerformance']}
        return dict(cooldown=cooldown_until(c,'pc'),refreshInterval=get(c,'refreshInterval',0),savedBackup=get(c,'savedBackup',{}),resources=account.resources(c),cover=coverage.delta(c,[]),board=board,genius=genius_data,pyramidMatrix=pyr_matrix,info=get(c,'info',{}),quota=quota,account=ACCOUNT,stats=stats,todos=todos,basket=basket,trend=trend,themes=themes,themeAt=th.get('updated_at'),priorities=strategy.get('priorities'),ranks=genius_data['reference_ranks'],geniusAt=genius_data.get('at'),inventory=coverage.current_inventory(c),pyramids=base_pyrs,jobs=jobs[:40],pending=pending_jobs,queueSummary=dict(fast=fast_jobs,slow=slow_jobs,unknown=unknown_jobs),tasks=many(c,"select id,title,state,owner,updated,rev,mirror,json_extract(summary,'$.qualified') qualified,json_array_length(summary,'$.historicalAccepted') historical,json_extract(summary,'$.target') target from task left join task_score on task_score.task_id=task.id order by mirror,updated desc"),hiddenMirrors=len(get(c,'hiddenTasks',[])),sources=many(c,'select * from sources'),events=many(c,'select * from events order by seq desc limit 12'),busy=busy.locked(),**{k:get(c,k) for k in ['localAt','scan','poolAt','autoBudget','syncError','livePool']})
