from backend.api.hub import *
from backend.api import usage
from openpyxl import Workbook
from backend.tasks import task_acceptance as acceptance
from backend.platform import description_assist as descriptions
from backend.storage import ba_catalog

@app.post('/api/manage')
def manage(b:dict):
    op=b.get('op')
    if op=='rescreen':
        from backend.research import screening
        if not busy.acquire(False):raise HTTPException(409,'后台同步中，请稍后再试')
        try:
            stats=screening.rebuild(full=True)
            return {'message':f"手动粗筛完成，处理 {stats['processed']} 条，粗筛通过 {stats['screened']} 条"}
        finally:
            busy.release()
    if op=='recommendRefresh':
        if os.getenv('WQ_OFFLINE')=='1':raise HTTPException(409,'当前处于离线模式')
        if recommendations.REFRESH.locked():raise HTTPException(409,'推荐正在刷新')
        threading.Thread(target=recommendations.refresh,args=(recommendation_plan,True),daemon=True).start()
        return {'message':'正在只读同步账户并重排推荐'}
    if op in ('recommendSkip','recommendRestore'):
        with connect() as c:
            c.execute('begin immediate')
            key='recommendSkip:'+account.platform_day()
            ids=set(get(c,key,[]))
            single(c,b['id'])
            if op=='recommendSkip':ids.add(b['id'])
            else:ids.discard(b['id'])
            put(c,key,sorted(ids))
        return {'message':'已更新今日推荐'}
    if op=='history':
        with connect() as c:
            put(c,'historyEnabled',bool(b.get('enabled')))
            event(c,'历史续传',str(bool(b.get('enabled'))),actor='本人')
        return {'message':'已启用断点续传' if b.get('enabled') else '本页完成后暂停'}
    if op in ('resource','catalog','genius','sync_catalog'):
        with connect() as c:
            c.execute('begin immediate')
            if get(c,'reading',{}).get('state')=='RUNNING':raise HTTPException(409,'后台正在读取')
            fields=coverage.delta(c,b.get('ids',[])[:50])['missing'] if op=='catalog' else []
            put(c,'reading',dict(state='RUNNING',op=op,at=now()))
        def read_more():
            error=''
            try:
                if op=='resource':account.refresh_resources()
                elif op=='genius':
                    refresh_pool()
                    account.refresh_genius()
                    coverage.rebuild()
                elif op=='sync_catalog':coverage.sync_catalog(b.get('region') or 'USA',int(b.get('delay',1)),b.get('universe') or 'TOP3000')
                else:coverage.load_fields(fields)
            except Exception as ex:
                error=type(ex).__name__
                logging.exception('read more')
            with connect() as c:put(c,'reading',dict(state='ERROR' if error else 'DONE',error=error,at=now(),op=op))
        threading.Thread(target=read_more,daemon=True).start()
        return {'message':'正在后台读取，结果将自动刷新'}
    if op=='cleanup_pnl':
        days=max(7,min(365,int(b.get('days',90))))
        with connect() as c:
            cur=c.execute("""delete from evidence where kind='pnl' and id in (
                select a.id from alpha a left join personal p using(id)
                where a.submitted is null and coalesce(p.star,0)=0
                and a.id not in (select id from basket)
            ) and datetime(at)<datetime('now',?)""",(f'-{days} days',))
            removed=cur.rowcount
            event(c,'清理PnL',str(removed),{'days':days},'本人')
            st=storage_stats(c)
        return {'message':f'已清理 {removed} 条超过 {days} 天的未提交 PnL 缓存','removed':removed,'storage':st}
    if op=='vacuum':
        before=DB.stat().st_size if DB.exists() else 0
        con=sqlite3.connect(DB,timeout=30,isolation_level=None)
        try:
            con.execute('pragma wal_checkpoint(TRUNCATE)')
            con.execute('VACUUM')
        finally:con.close()
        after=DB.stat().st_size if DB.exists() else 0
        freed=max(0,before-after)
        with connect() as c:
            event(c,'数据库压缩',f'{round(freed/1048576,2)}MB',{'before':before,'after':after},'本人')
            st=storage_stats(c)
        return {'message':f'VACUUM 完成：{round(before/1048576,2)} MB → {round(after/1048576,2)} MB（释放 {round(freed/1048576,2)} MB）','before_mb':round(before/1048576,2),'after_mb':round(after/1048576,2),'freed_mb':round(freed/1048576,2),'storage':st}
    if op in ['sync','live','backup']:
        if busy.locked():raise HTTPException(409,'正在同步，请稍后再试')
        threading.Thread(target=backup if op=='backup' else sync,args=() if op=='backup' else (op=='live',),daemon=True).start()
        return {'message':'后台任务已启动'}
    with connect() as c:
        if op=='source':
            p=Path(b['path']).resolve()
            if not p.is_dir() or not any((p/x).is_dir() for x in ('runs','tracking/state','inbox')) or '_archive' in p.parts:raise HTTPException(400,'请选择含 runs、tracking/state 或 inbox 的项目目录')
            c.execute('insert or ignore into sources values(?)',(str(p),))
        elif op=='interval':
            if b.get('minutes') not in (0,15,30,60,120):raise HTTPException(422)
            put(c,'refreshInterval',b['minutes'])
        elif op=='budget':put(c,'autoBudget',max(0,min(200,int(b['value']))))
        elif op=='autoPC':
            if not isinstance(b.get('enabled'),bool):raise HTTPException(422,'请指定自动查询开关')
            put(c,'autoPC',b['enabled'])
        elif op=='pcThresholds':
            floors=pc_thresholds(c)['minimum']
            if any(not number(b.get(k)) or b[k]<v for k,v in floors.items()):
                raise HTTPException(422,'Sharpe 和 Fitness 须达到平台最低标准')
            limits={k:b[k] for k in floors}
            if limits==floors:c.execute("delete from kv where k='pcThresholds'")
            else:put(c,'pcThresholds',limits)
        elif op=='basket':
            ids=list(dict.fromkeys(b['ids']))
            if len(ids)>50:raise HTTPException(400,'篮子最多 50 条')
            c.execute('begin immediate')
            prev=[r[0] for r in c.execute('select id from basket order by pos')]
            if b.get('prev')!=prev:raise HTTPException(409,'篮子已更新，请刷新')
            if dispatched_ids(c).intersection(ids):raise HTTPException(409,'包含已发送提交的 Alpha，请查看提交队列')
            for i in set(ids)-set(prev):
                if not c.execute('select 1 from tracked_alpha where id=?',(i,)).fetchone():
                    raise HTTPException(409,'请先选择通过筛选的 Alpha')
            c.execute('delete from basket')
            for n,i in enumerate(ids):
                if single(c,i)['submitted']:raise HTTPException(409,'包含已提交项')
                c.execute('insert into basket values(?,?)',(i,n))
        else:raise HTTPException(400)
        event(c,op,'settings',b,'本人')
    return {'message':'已保存'}

def retire_alpha(c,i):
    changed=c.execute("""update alpha set stage='RETIRED' where id=? and submitted is null
                         and coalesce(stage,'') not in ('RETIRED','SUBMITTED')""",(i,))
    if not changed.rowcount:return False
    c.execute('delete from basket where id=?',(i,))
    event(c,'Alpha淘汰',i,{'stage':'RETIRED'},'本人')
    c.execute("""insert into screen_log(id,at,mode,reason,body)
        values(?,?,'retire','RETIRED','{}')""",(i,now()))
    return True

def group_plan(c,ids):
    from backend.research import screen_history as history
    contexts=history.group_contexts(c)
    query="""select a.id,a.route,a.region,a.settings,a.code,x.digest,b.id as in_basket
        from alpha a left join screen_snapshot x using(id) left join basket b using(id)
        where a.submitted is null and coalesce(a.stage,'') not in ('SUBMITTED','RETIRED')
        and a.route in ('RA','PPA','SA_OWN','SA_NOT_OWN') and a.code is not null and """
    def identify(row):
        try:
            key=history.group_key(row,contexts)
            if key and key[1] and key[2] is not None and key[-1]:return key
        except (ValueError,TypeError,AttributeError,IndexError,KeyError):
            return None
    groups=set()
    found=set()
    for row in c.execute(query+'a.id in (select value from json_each(?))',(js(ids),)):
        key=identify(row)
        if key:
            groups.add(key)
            found.add(row['id'])
    missing=set(ids)-found
    if missing:
        raise HTTPException(409,'以下记录已变更或缺少分组依据，请取消勾选：'+'、'.join(sorted(missing)[:8]))
    prefixes={key[:4] for key in groups}
    members=[]
    basket_ids=[]
    scope=js(sorted({(k[0],k[1]) for k in groups}))
    for row in c.execute(query+"""json_valid(a.settings) and (a.route,a.region) in
        (select json_extract(value,'$[0]'),json_extract(value,'$[1]') from json_each(?))""",(scope,)):
        settings=json.loads(row['settings'])
        if not isinstance(settings,dict) or (row['route'],row['region'],settings.get('delay'),settings.get('neutralization')) not in prefixes:
            continue
        if identify(row) in groups:
            members.append(row['id'])
            if row['in_basket']:basket_ids.append(row['id'])
    keys=sorted(js(k) for k in groups)
    version=sha(js([keys,sorted(members),sorted(basket_ids)]).encode())
    return keys,members,dict(groups=len(keys),count=len(members),basket=len(basket_ids),version=version)

@app.post('/api/personal/retire-groups')
def retire_groups(b:dict,req:Request):
    if getattr(req.state,'agent',False):raise HTTPException(403,'仅本人可在界面执行整组删除')
    ids=b.get('ids')
    if not isinstance(ids,list) or not ids or not all(valid(i) for i in ids):
        raise HTTPException(422,'请选择有效的 Alpha')
    with connect() as c:
        c.execute('begin immediate' if 'version' in b else 'begin')
        keys,members,plan=group_plan(c,ids)
        if 'version' not in b:return plan
        if plan['version']!=b['version']:raise HTTPException(409,'分组成员或篮子已变化，请重新预览')
        c.executemany('insert or ignore into retired_groups values(?,?)',[(k,now()) for k in keys])
        for i in members:retire_alpha(c,i)
        event(c,'整组淘汰',plan['version'],dict(ids=ids,keys=keys,count=len(members)),'本人')
        return dict(plan,message=f'已淘汰 {len(keys)} 组，共 {len(members)} 条，后续粗筛跳过同组补位')

@app.post('/api/personal/retire')
def retire_batch(b:dict,req:Request):
    if getattr(req.state,'agent',False):raise HTTPException(403,'仅本人可在界面执行批量删除')
    ids=b.get('ids')
    if not isinstance(ids,list) or not ids or not all(valid(i) for i in ids):
        raise HTTPException(422,'请选择有效的 Alpha')
    ids=list(dict.fromkeys(ids))
    with connect() as c:
        updated=sum(retire_alpha(c,i) for i in ids)
    skipped=len(ids)-updated
    return dict(updated=updated,skipped=skipped,message=f'已移至「已淘汰」{updated} 条，跳过 {skipped} 条')

@app.post('/api/personal')
def personal(b:dict):
    i=b['id']
    with connect() as c:
        row=single(c,i)
        if b.get('retire'):
            if row['submitted'] or row['stage']=='SUBMITTED':
                raise HTTPException(409,'已提交 Alpha 保留在平台资产视图中')
            if not retire_alpha(c,i):
                return {'message':'该 Alpha 已标记为淘汰'}
            return {'message':'已标记为淘汰，记录仍保留在“已淘汰”视图'}
        if b.get('nominate') in ('RA','PPA'):
            cur=c.execute("update alpha set route=?,stage='STALE_POOL' where id=? and submitted is null and stage is null and route='UNCLASSIFIED'",(b['nominate'],i))
            if not cur.rowcount:raise HTTPException(409,'路线已变更')
        for k in ('star','note','rating','flag'):
            if k in b:
                c.execute('insert or ignore into personal(id) values(?)',(i,))
                c.execute('update personal set '+k+'=? where id=?',(b[k],i))
        event(c,'个人标记',i,b,'本人')
    return {'message':'标记已保存'}

@app.post('/api/personal/batch')
def personal_batch(b:dict):
    ids=list(dict.fromkeys(b.get('ids') or []))[:200]
    if not ids:raise HTTPException(422,'请至少选择一条 Alpha')
    updated=0;skipped=0
    with connect() as c:
        for i in ids:
            if not valid(i) or not c.execute('select 1 from alpha where id=?',(i,)).fetchone():
                skipped+=1;continue
            changed=False
            if b.get('nominate') in ('RA','PPA'):
                cur=c.execute("update alpha set route=?,stage='STALE_POOL' where id=? and submitted is null and stage is null and route='UNCLASSIFIED'",(b['nominate'],i))
                if cur.rowcount:changed=True
            for k in ('star','rating','flag'):
                if k in b:
                    c.execute('insert or ignore into personal(id) values(?)',(i,))
                    c.execute('update personal set '+k+'=? where id=?',(b[k],i))
                    changed=True
            if changed:updated+=1
            else:skipped+=1
        event(c,'批量个人标记',str(updated),{k:v for k,v in b.items() if k!='ids'},'本人')
    return {'updated':updated,'skipped':skipped,'message':f'已批量更新 {updated} 条'+(f'（跳过 {skipped} 条）' if skipped else '')}

def sc_pool(c,region):
    # Sort the small submitted subset instead of scanning all Alpha IDs in order.
    return sorted(r[0] for r in c.execute("""select id from alpha where region=? and submitted is not null
        and json_extract(asset,'$.status')='ACTIVE'""",(region,)))


def sc_version(c,region,pool):
    return sha(js([region,pool,get(c,'poolChange','')]).encode())


def basket_sc(c,rows):
    result={}
    for region in {a['region'] for a in rows if a['region'] and a['route']!='PPA'}:
        left={a['id']:returns(c,a['id']) for a in rows if a['region']==region and a['route']!='PPA'}
        pool=sc_pool(c,region)
        version=sc_version(c,region,pool)
        missing=[]
        for i in left:result[i]=dict(total=len(pool),matched=0,at=now(),version=version)
        for start in range(0,len(pool),100):
            right={j:returns(c,j) for j in pool[start:start+100]}
            missing.extend(j for j,v in right.items() if not v)
            for i,j,value,days in analytics.vectorized_corrs(left,right,digits=None):
                r=result[i]
                r['matched']+=1
                if value>r.get('value',-2):r.update(value=value,other=j,days=days)
        for i,v in left.items():
            result[i]['missing']=missing+([] if v else [i])
            result[i]['sufficient']=len(v)>=30 and result[i]['matched']==len(pool)
    return result


def save_sc(c,a,r,retry=False):
    i=a['id']
    missing=r.pop('missing',[])
    r['missingCount']=len(missing)
    put(c,'basketSC:'+i,r)
    if r.get('value',-1)>=.7:
        reason=f"本地 SC {r['value']:.6f} ≥ 0.7 · {r['other']} · {r['days']} 个共同区间"
        put(c,'rejectedSC:'+i,dict(r,route=a['route'],source='pool',reason=reason))
        route_pc(c,i)
        return 'discard'
    if missing:
        previous=set(get(c,'scWait:'+i,[]))
        for aid in missing:
            job=c.execute("select state from jobs where id=? and kind='pnl'",(aid,)).fetchone()
            if not job or (job[0]!='QUEUED' and (retry or (job[0]=='DONE' and aid not in previous))):
                enqueue(c,aid,priority=5,kinds=['pnl'],force=True)
        put(c,'scWait:'+i,missing)
        return 'waiting'
    c.execute('delete from kv where k=?',('scWait:'+i,))
    return 'pass' if r['sufficient'] else 'short'


def local_sc_gate(c,a):
    i,region=a['id'],a['region']
    if not region:return '缺少地区，待补资料'
    pool=sc_pool(c,region)
    cached=get(c,'basketSC:'+i,{})
    if cached.get('version')==sc_version(c,region,pool):
        if cached.get('sufficient') and cached.get('value',-1)<.7:return ''
        waiting=get(c,'scWait:'+i,[])
        if waiting:
            states=[r[0] for r in c.execute("""select state from jobs where kind='pnl'
                and id in (select value from json_each(?))""",(js(waiting),))]
            if 'QUEUED' in states:return f"自动补取 PnL · 剩余 {states.count('QUEUED')} 条"
            if any(s!='DONE' for s in states):return 'PnL 补取失败，请重验'
            if cached.get('checkedPnl'):return 'PnL 回执缺少可用数据，请重验'
    estimate=basket_sc(c,[a])[i]
    if cached.get('version')==estimate['version'] and cached.get('missingCount') and estimate['missing']:
        estimate['checkedPnl']=True
    status=save_sc(c,a,estimate)
    return {'pass':'','discard':'已废弃','short':'本地 SC 可比区间不足或收益无波动',
            'waiting':'自动补取 PnL，等待本地 SC'}[status]


def recheck_basket(c,ids):
    rows=c.execute("""select a.id,a.region,a.route from basket b join alpha a using(id)
        where a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','PARKED','SUBMITTED')
        and not exists(select 1 from pc_outcome o where o.id=a.id and o.route=a.route and o.discarded)""").fetchall()
    wanted=set(ids)
    rows=[a for a in rows if a['id'] in wanted and a['route'] in ROUTES]
    if len(rows)!=len(ids):raise HTTPException(409,'篮子已更新，请刷新后重验')
    return queue_rechecks(c,rows,'basket')


def recheck_candidates(c):
    ids=set(platform_candidates(c)) | pc_candidates(c)
    rows=c.execute('''select id,region,route from alpha
        where id in (select value from json_each(?)) order by id''',(js(sorted(ids)),)).fetchall()
    return queue_rechecks(c,rows,'pool')


def queue_rechecks(c,rows,scope):
    estimates=basket_sc(c,rows)
    c.execute('begin immediate')
    sent=dispatched_ids(c)
    active=(set(platform_candidates(c)) | pc_candidates(c) if scope=='pool'
            else {r[0] for r in c.execute('select id from basket')})
    queued=0
    for a in rows:
        i=a['id']
        if i in sent or i not in active:continue
        if i in estimates:
            if save_sc(c,a,estimates[i],retry=True)=='discard':continue
            if finish_local_review(c,i):continue
        if c.execute("select 1 from jobs where id=? and kind='check' and state='QUEUED'",(i,)).fetchone():continue
        if enqueue(c,i,kinds=['details','check'],force=True):
            queued+=1
            put(c,'basketRecheckAt:'+i,now())
            if a['route']=='RA':put(c,'basketReview:'+i,scope)
            elif a['route'] in SA_ROUTES:put(c,'saPending:'+i,dict(full=True,basket=True))
    high=sum(r.get('value',-1)>=.7 for r in estimates.values())
    matched=sum(bool(r['matched']) for r in estimates.values())
    return dict(message=f'共 {len(rows)} 条，本地 SC 可比 {matched} 条，超限废弃 {high} 条；新增重验 {queued} 条，已排队或跳过 {len(rows)-queued} 条',
                total=len(rows),queued=queued,matched=matched,high=high)


@app.post('/api/checks')
def checks(b:dict,req:Request):
    if b.get('mode')=='pool':
        if req.state.agent:raise HTTPException(403,'请在候选池中发起重验')
        with connect() as c:return recheck_candidates(c)
    ids=list(dict.fromkeys(b['ids']))
    if len(ids)>50:raise HTTPException(400,'最多 50 条')
    mode=b.get('mode') or 'check'
    if mode=='basket':
        if req.state.agent:raise HTTPException(403,'请在提交篮子中发起重验')
        with connect() as c:return recheck_basket(c,ids)
    if mode not in ('check','pc','pnl','yearly'):raise HTTPException(400,'未知查询类型')
    with connect() as c:
        kinds=None if mode=='check' else [mode]
        n=blocked=0
        for i in ids:
            if mode in ('pc','check') and c.execute("""select 1 from alpha a join task_result r using(id)
                    where a.id=? and a.route='RA'""",(i,)).fetchone():
                if i in research_status.coarse_ids(c,cfg,[i]) and c.execute(
                        "select 1 from screen_audit where id=? and reason='passed'",(i,)).fetchone():
                    n+=enqueue(c,i,kinds=['pc'])
                    continue
                if not c.execute("""select 1 from pc_outcome where id=? and route='RA'
                        and not discarded and pc<0.7""",(i,)).fetchone():
                    blocked+=1
                    continue
                if req.state.agent and mode=='check':
                    blocked+=1
                    continue
            n+=enqueue(c,i,kinds=kinds,force=b.get('force') is True)
        event(c,'只读查询',str(n),b)
    return {'message':f'{n} 条进入查询或命中缓存，{blocked} 条暂缓（任务 RA 先粗筛、查 PC，终验由本人发起），{len(ids)-n-blocked} 条路线待核或已提交'}

@app.post('/api/lookup')
def lookup(b:dict):
    with connect() as c:return many(c,"select id,sh,fit,route from tracked_alpha where fp=?",(fingerprint(b['expression'],b['settings']),))

@app.post('/api/report')
def report(b:dict):
    i=b.get('alpha_id')
    if not valid(i) or b.get('route') not in ('RA','PPA','SA_OWN','SA_NOT_OWN'):raise HTTPException(422)
    with connect() as c:
        c.execute('begin immediate')
        tracked=c.execute("select 1 from task where id=? and mirror=0 and json_type(body,'$.acceptance')='object'",(b.get('task_id'),)).fetchone()
        if tracked:
            t,r=acceptance.owner(c,dict(task_id=b['task_id'],actor=b['session']))
            if r['route']!=b['route']:raise HTTPException(409,'路线与验收条件不一致')
            if not acceptance.link(c,t,i,b.get('batch'),b.get('family')):
                return dict(id=i,progress=acceptance.evaluate(c,t['id']))
            existing=c.execute('select fp,submitted from alpha where id=?',(i,)).fetchone()
            if existing and (existing['submitted'] or existing['fp'] and existing['fp']!=fingerprint(b['expression'],b['settings'])):
                raise HTTPException(409,'Alpha 已提交或目标不符')
        src='Agent:'+str(b['session'])[:120]
        payload={k:b[k] for k in ('alpha_id','route','expression','settings','metrics','recommendation','reason','session','tool','model','project','task_id') if k in b}
        if not payload.get('expression') or not isinstance(payload.get('settings'),dict):raise HTTPException(422)
        ingest(c,payload,src,stash(js(payload).encode()))
        c.execute("insert or replace into opinions values(?,?,?)",(i,src,js(payload)))
        if b.get('recommendation'):c.execute("update alpha set stage='SHORTLIST',route=? where id=? and stage is null and submitted is null",(b['route'],i))
        multcalc.refresh_one(c,i,payload)
        event(c,'Agent 上报',i,payload,src)
        if tracked:
            route,gate=c.execute('select route,gate_pass from alpha where id=?',(i,)).fetchone()
            if route!='RA' and (b.get('recommendation') or gate):
                enqueue(c,i)
            return dict(id=i,progress=acceptance.evaluate(c,t['id']))
    return {'id':i}

@app.get('/api/task/{i}/acceptance')
def task_acceptance_status(i:str,details:bool=False):
    with connect() as c:
        c.execute('begin immediate')
        return acceptance.evaluate(c,i,details)

@app.get('/api/ra-pool')
def ra_status():
    from backend.tasks import mining_watch,ra_pool
    with connect() as c:
        data=ra_pool.board(c)
        live={r['id']:r for r in mining_watch.status()}
        for t in data['items']:
            row=live.get(t['id'],{})
            label=row.get('label','等待心跳')
            if not t['enabled']:label='未加入'
            elif not mining_watch.eligible(c,t['id']):label='暂停派发 · 查看验收'
            t.update(label=label,running=row.get('running',0),queued=row.get('queued',0))
    return data


@app.post('/api/ra-pool')
def ra_change(req:Request,b:dict):
    from backend.tasks import ra_pool
    if getattr(req.state,'agent',False):raise HTTPException(403,'仅本人可调整并发')
    with connect() as c:
        c.execute('begin immediate')
        ra_pool.change(c,b)
    return ra_status()


@app.post('/api/task-dispatch')
def task_dispatch(b:dict):
    with connect() as c:
        c.execute('begin immediate')
        if b.get('action')=='results':return acceptance.collect(c,b)
        if b.get('action')=='reserve':return acceptance.reserve(c,b)
        raise HTTPException(422,'未知批次操作')

@app.get('/api/task/{i}')
def task(i:str):
    with connect() as c:
        r=c.execute('select * from task where id=?',(i,)).fetchone()
        if not r:raise HTTPException(404)
        body=json.loads(r['body'])
        progress=None
        if not r['mirror'] and body.get('acceptance'):
            c.execute('begin immediate')
            progress=acceptance.evaluate(c,i,True)
            from backend.tasks import mining_watch
            progress['runner']=next((x for x in mining_watch.status() if x['id']==i),None)
            r=c.execute('select * from task where id=?',(i,)).fetchone()
        return dict(dict(r),body=body,progress=progress,events=many(c,'select * from events where target=? order by seq desc',(i,)))

@app.post('/api/task')
def change(req:Request,b:dict):
    action=b['action']
    if action in ('delete','restore_mirrors'):
        if getattr(req.state,'agent',False):raise HTTPException(403,'仅本人可在界面执行此操作')
        with connect() as c:
            c.execute('begin immediate')
            if action=='restore_mirrors':
                put(c,'hiddenTasks',[])
                event(c,'restore_mirrors','task',actor='本人')
            else:
                i=b.get('id')
                r=c.execute('select * from task where id=?',(i,)).fetchone()
                if not r:raise HTTPException(404,'任务不存在')
                if r['mirror']:
                    hidden=set(get(c,'hiddenTasks',[]))
                    hidden.add(i)
                    put(c,'hiddenTasks',sorted(hidden))
                    c.execute('delete from task where id=?',(i,))
                    event(c,'hide_mirror',i,{'title':r['title']},'本人')
                    return {'deleted':i,'mirror':1,'message':'已从 Hub 列表移除镜像（不影响源项目文件）'}
                if b.get('rev') is not None and r['rev']!=b['rev']:raise HTTPException(409,'任务版本已更新，请刷新')
                c.execute('delete from task where id=?',(i,))
                event(c,'delete',i,{'title':r['title'],'state':r['state'],'owner':r['owner']},b.get('actor') or '本人')
                return {'deleted':i,'mirror':0,'message':'任务已删除'}
        if action=='restore_mirrors':
            local()
            return {'message':'已恢复全部隐藏的项目镜像'}
    who=b.get('actor','').strip()
    if not who:raise HTTPException(422,'请填写会话身份')
    with connect() as c:
        c.execute('begin immediate')
        if action=='create':
            i='T-'+secrets.token_hex(4)
            title=b['title'].strip()
            if not title:raise HTTPException(422,'标题不能为空')
            if 'acceptance' in b.get('body',{}):
                b['body']['acceptance']=acceptance.rules(b['body']['acceptance'])
            c.execute("insert into task values(?,?,'READY','',1,?,?,0)",(i,title,now(),js(b.get('body',{}))))
        else:
            i=b['id']
            r=c.execute('select * from task where id=?',(i,)).fetchone()
            if not r or r['mirror'] or r['rev']!=b['rev']:raise HTTPException(409,'只读镜像或版本已更新')
            owner=r['owner']
            if action=='claim':
                if r['state'] not in ('READY','HANDOFF'):raise HTTPException(409,'任务已被认领')
                owner=who
            elif owner!=who or r['state']!='ACTIVE':raise HTTPException(409,'仅进行中的任务所有者可更新')
            state={'claim':'ACTIVE','progress':'ACTIVE','handoff':'HANDOFF','finish':'DONE'}.get(action)
            if not state:raise HTTPException(422)
            data=json.loads(r['body'])
            if 'acceptance' in b.get('body',{}):raise HTTPException(409,'任务验收条件已锁定')
            if data.get('acceptance') and action=='finish':
                raise HTTPException(409,'自动验收任务由 Hub 核验，请查看任务进度')
            if action=='handoff':
                fields='request progress attempts findings failures next_steps artifacts budget unresolved user_amendments'.split()
                if not all(str(b.get('body',{}).get(k,'')).strip() for k in fields) or not b.get('released'):raise HTTPException(422,'请补齐交接十项，确认执行器已停止并释放锁')
            if 'mining_review' in b.get('body',{}):
                if action!='progress' or not (data.get('acceptance') or {}).get('dispatch_until'):
                    raise HTTPException(422,'复盘仅用于限时 RA 进度更新')
                acceptance.feedback.review(c,i,who,b['body']['mining_review'])
            data.update(b.get('body',{}))
            c.execute('update task set state=?,owner=?,updated=?,rev=rev+1,body=? where id=?',(state,owner,now(),js(data),i))
        event(c,action,i,b,who)
    return task(i)

@app.post('/api/task/batch')
def task_batch(req:Request,b:dict):
    action=b.get('action')
    if action not in ('delete','claim','finish'):raise HTTPException(422,'不支持的批量任务操作')
    if action=='delete' and getattr(req.state,'agent',False):raise HTTPException(403,'仅本人可在界面执行批量删除')
    ids=list(dict.fromkeys(b.get('ids') or []))[:500]
    if not ids:raise HTTPException(422,'请至少选择一条任务')
    who=(b.get('actor') or '本人').strip() or '本人'
    ok=0;mirrors=0;skipped=0
    with connect() as c:
        c.execute('begin immediate')
        hidden=set(get(c,'hiddenTasks',[]))
        for i in ids:
            r=c.execute('select * from task where id=?',(i,)).fetchone()
            if not r:
                skipped+=1;continue
            if action=='delete':
                if r['mirror']:
                    hidden.add(i)
                    c.execute('delete from task where id=?',(i,))
                    mirrors+=1;ok+=1
                else:
                    c.execute('delete from task where id=?',(i,))
                    ok+=1
            elif action=='claim':
                if r['mirror'] or r['state'] not in ('READY','HANDOFF'):
                    skipped+=1;continue
                c.execute("update task set state='ACTIVE',owner=?,updated=?,rev=rev+1 where id=?",(who,now(),i))
                ok+=1
            elif action=='finish':
                if json.loads(r['body']).get('acceptance'):
                    skipped+=1;continue
                if r['mirror'] or r['state'] not in ('ACTIVE','READY','HANDOFF'):
                    skipped+=1;continue
                c.execute("update task set state='DONE',owner=case when owner='' then ? else owner end,updated=?,rev=rev+1 where id=?",(who,now(),i))
                ok+=1
        if mirrors:put(c,'hiddenTasks',sorted(hidden))
        event(c,'batch_'+action,str(ok),{'ids':ids,'ok':ok,'mirrors':mirrors,'skipped':skipped},who)
    verb={'delete':'删除/隐藏','claim':'认领','finish':'标记完成'}[action]
    hint='（项目镜像为只读，仅 Hub 任务可认领/完成）' if action in ('claim','finish') and ok==0 and skipped else ''
    msg=f'已批量{verb} {ok} 条任务'+(f'（含 {mirrors} 条镜像隐藏）' if mirrors else '')+(f'，跳过 {skipped} 条' if skipped else '')+hint
    return {'ok':ok,'mirrors':mirrors,'skipped':skipped,'message':msg}

@app.post('/api/operator/batch/preview')
def operator_batch_preview(req:Request,b:dict):
    if req.state.agent:raise HTTPException(403)
    try:return operator_ui.batch_preview(b.get('basket'),b.get('ids'))
    except ValueError as e:raise HTTPException(409,str(e))

@app.post('/api/operator/batch')
def operator_batch(req:Request,b:dict):
    if req.state.agent:raise HTTPException(403)
    try:return operator_ui.start_batch(b.get('ids'),b.get('confirmation'))
    except ValueError as e:raise HTTPException(409,str(e))

@app.get('/api/operator/batch/{batch}')
def operator_batch_status(req:Request,batch:str):
    if req.state.agent:raise HTTPException(403)
    try:return operator_ui.batch_status(batch)
    except ValueError as e:raise HTTPException(404,str(e))

@app.post('/api/operator/preview')
def operator_preview(req:Request,b:dict):
    if req.state.agent:raise HTTPException(403)
    try:return operator_ui.prepare_preview(b.get('id',''),b.get('action',''))
    except ValueError as e:raise HTTPException(409,str(e))

@app.post('/api/operator')
def operator(req:Request,b:dict):
    if req.state.agent:raise HTTPException(403)
    try:
        if b.get('action')=='verify':
            ok=operator_ui.verify(b['ref'])
            if not ok:
                with connect() as c:
                    failed=c.execute("select reason from intents where ref=? and state='REJECTED'",(b['ref'],)).fetchone()
                if failed:return {'message':'平台拒绝：'+failed[0]}
            return {'message':'平台已确认，已更新操作记录' if ok else '平台状态尚未更新，请稍后再核对'}
        if b.get('action')=='submit':
            ref=operator_ui.request_prompt(b.get('id',''),'submit',b.get('confirmation'))
            return {'message':'已收到确认，正在核对提交目标。请在任务队列查看回执进度和结果。','ref':ref}
        ref=operator_ui.request_prompt(b['id'],b['action'])
        return {'message':'请在 Windows 确认窗口核对操作','ref':ref}
    except ValueError as e:raise HTTPException(409,str(e))
    except Exception as e:raise HTTPException(503,'操作未确认 · '+type(e).__name__)

@app.get('/api/operator')
def pending():
    with connect() as c:
        rows=many(c,'select ref,id,action,at,state,reason from intents order by at desc limit 30')
        for r in rows:
            if r['state'] in ('VERIFIED','UNCERTAIN','REJECTED'):
                r['reason']=operator_ui.receipt_message(c,r)
        return rows

def returns(c,i):
    s=analytics.slice_pnl_window(series(c,i),4)
    return {(q[0],r[0]):(r[1]-q[1])/20000000 for q,r in zip(s,s[1:])} if len(s)>1 else {}

def _returns_for(c,i,window_years=4):
    if window_years==4:return returns(c,i)
    s=analytics.slice_pnl_window(series(c,i),window_years)
    return {(q[0],r[0]):(r[1]-q[1])/20000000 for q,r in zip(s,s[1:])} if len(s)>1 else {}

def paired(x,y):
    dates=sorted(x.keys() & y.keys())
    if len(dates)<30:return None
    a,b=[np.array([z[d] for d in dates]) for z in (x,y)]
    if a.std() and b.std():return [round(float(np.corrcoef(a,b)[0,1]),4),len(dates)]

@app.post('/api/compare')
def compare(b:dict):
    ids=list(dict.fromkeys(b['ids']))[:50]
    window_years=int(b.get('window_years',4)) if b.get('window_years') is not None else 4
    same_region=bool(b.get('same_region',True))
    threshold=float(b.get('threshold',0.7)) if b.get('threshold') is not None else 0.7
    out=[];external=[];missing_pool=[]
    with connect() as c:
        items=[view(c,single(c,i)) for i in ids]
        regions={it['id']:it.get('region') for it in items}
        seq={i:_returns_for(c,i,window_years) for i in ids}
        out=analytics.vectorized_corrs(seq,seq,same_ids=True)
        gaps=None
        if b.get('pool') and any(seq.values()):
            gaps=0
            versions={}
            def version(i):
                r=c.execute("select at from evidence where id=? and kind='pnl' and state='COMPLETE'",(i,)).fetchone()
                if r:return r[0]
                path=STATE/'pnl_cache'/(i+'.json')
                return path.stat().st_mtime_ns if path.exists() else None
            for i in ids:versions[i]=version(i)
            cache_key_prefix=f'corr.v2.{window_years}:'
            cache={i:get(c,cache_key_prefix+i,{}) for i in ids}
            for i in ids:
                if versions[i] is None or cache[i].get('version')!=versions[i]:
                    cache[i]=dict(version=versions[i],values={})
            pool_rows=c.execute("select id,region from alpha where submitted is not null and json_extract(asset,'$.status')='ACTIVE'").fetchall()
            # Group needed uncached pairs by region bucket for vectorized batching
            uncached_pool_ids=[]
            pool_regions={}
            pool_vers={}
            needed_pairs=set()
            for row in pool_rows:
                j,jreg=row[0],row[1]
                if j in ids:continue
                pool_regions[j]=jreg
                ver=version(j)
                pool_vers[j]=ver
                need_load=False
                for i,x in seq.items():
                    if not x:continue
                    if same_region and regions.get(i) and jreg and regions[i]!=jreg:continue
                    memo=cache[i]['values'].get(j)
                    if ver is not None and memo and memo[0]==ver:
                        if memo[1]:external.append([i,j,*memo[1]])
                    else:
                        needed_pairs.add((i,j))
                        need_load=True
                if need_load:uncached_pool_ids.append(j)
            if uncached_pool_ids:
                pool_seq={}
                for j in uncached_pool_ids:
                    y=_returns_for(c,j,window_years)
                    if y:pool_seq[j]=y
                    else:
                        gaps+=1
                        missing_pool.append(j)
                if pool_seq:
                    # Batch vectorized correlation for all uncached (candidate, pool) pairs
                    batch_corrs=analytics.vectorized_corrs({i:x for i,x in seq.items() if x},pool_seq,same_ids=False)
                    batch_map={(row[0],row[1]):[row[2],row[3]] for row in batch_corrs}
                    for i,j in needed_pairs:
                        if j not in pool_seq:continue
                        r=batch_map.get((i,j))
                        cache[i]['values'][j]=[pool_vers[j],r]
                        if r:external.append([i,j,*r])
            for i in ids:put(c,cache_key_prefix+i,cache[i])
        rank=lambda rows:sorted(rows,key=lambda x:-abs(x[2]))
        pairs_ranked=rank(out)
        ext_ranked=rank(external)
        mis=analytics.solve_mis(items,pairs_ranked,ext_ranked,threshold=threshold)
        return dict(contribution=coverage.delta(c,ids),items=items,pairs=pairs_ranked,external=ext_ranked[:30],
                    mis=mis,window_years=window_years,same_region=same_region,threshold=threshold,
                    gaps=gaps,missing_pool=missing_pool,missing=[i for i in ids if not seq[i]],poolAt=get(c,'poolAt'))

@app.get('/api/draft-description/{i}')
def draft_desc(i:str,reset:bool=False):
    if not valid(i):raise HTTPException(400,'ID 格式不正确')
    with connect() as c:
        a=single(c,i)
        fields_meta=coverage.field_lookup_map(c)
        if a.get('code') and a['route'] in ('RA','PPA'):
            fields_meta.update(ba_catalog.lookup(c,coverage.features(a['code'])[0],json.loads(a['settings'] or '{}')))
        ops_meta=get(c,'operatorsCatalog',{}) or {}
        snap=None
        if str(a.get('route') or '').startswith('SA'):
            row=c.execute("select body from evidence where id=? and kind='details'",(i,)).fetchone()
            if row:snap=operator_ui.super_snapshot(json.loads(row[0]).get('body') or {})
        draft=analytics.draft_description(a,fields_meta,ops_meta,snap)
        cfg_ai=descriptions.config()
        draft.update(model=cfg_ai.get('model'),version=sha(js([a['route'],a['code'],a['settings']]).encode()))
        saved=get(c,'descriptionDraft:'+i,{})
        if not reset and saved.get('version')==draft['version']:
            draft.update(saved['content'],savedAt=saved['at'])
        draft['valid']=not descriptions.clean(draft,draft['mode']=='SA')[1]
        return draft

@app.post('/api/personal/description/{i}')
def edit_description(i:str,b:dict,req:Request):
    if req.state.agent:raise HTTPException(403)
    if not valid(i):raise HTTPException(422)
    if b.get('action') in ('preview','confirm'):
        with connect() as c:
            if cooldown_until(c,'details')>time.time():raise HTTPException(429,'Alpha 详情接口冷却中，请稍后再试')
        try:
            if b['action']=='preview':
                p=operator_ui.description_preview(i,b)
                ref=secrets.token_hex(16)
                with connect() as c:
                    c.execute("delete from intents where id=? and action='description' and state='DRAFT'",(i,))
                    c.execute("insert into intents values(?,?,?,?,?,?,?)",(ref,i,'description',now(),'DRAFT',js(p),'等待本人确认'))
                return dict(p,ref=ref)
            with connect() as c:
                if not c.execute('select 1 from intents where ref=? and id=?',(b.get('ref'),i)).fetchone():raise ValueError('预览不匹配')
            with operator_ui.gate:ok=operator_ui.confirm_description(b['ref'])
            return dict(ok=ok,message='描述已回读一致，可继续提交' if ok else '请在操作记录中核对写入结果')
        except ValueError as e:raise HTTPException(409,str(e))
        except Exception:raise HTTPException(503,'操作未确认，请核对操作记录和 BRAIN 原文')
    with connect() as c:
        a=single(c,i)
        version=sha(js([a['route'],a['code'],a['settings']]).encode())
        if version!=b.get('version'):raise HTTPException(409,'Alpha 已变化，请重新打开草稿')
        sa=a['route'].startswith('SA')
        if b.get('action')=='save':
            c.execute('begin immediate')
            if b.get('onlyNew') and get(c,'descriptionDraft:'+i,{}).get('version')==version:
                return dict(issues=[],preserved=True)
            content,issues=descriptions.clean(b,sa)
            at=now()
            put(c,'descriptionDraft:'+i,dict(at=at,content=content,version=version))
            return dict(at=at,issues=issues)
        if b.get('action')!='generate':raise HTTPException(422)
        if not a['code']:raise HTTPException(409,'请先补齐 Alpha 表达式')
        context=descriptions.generation_context(c,a,sa)
    return descriptions.generate(context,sa)

@app.post('/api/sa-selection-check')
def sa_selection_check(b:dict):
    from urllib.parse import urlencode
    selection=str(b.get('selection') or '').strip()
    if not selection:raise HTTPException(422,'请输入 Selection 表达式')
    region=str(b.get('region') or 'USA').upper()
    delay=int(b.get('delay',1))
    sel_limit=max(1,min(5000,int(b.get('selection_limit',1000))))
    min_count=max(1,int(b.get('min_count',20)))
    params={
        'selection':selection,
        'settings.instrumentType':'EQUITY',
        'settings.region':region,
        'settings.delay':delay,
        'selectionLimit':sel_limit,
    }
    try:
        r=remote('/simulations/super-selection?'+urlencode(params))
        if r.status_code!=200:
            raise HTTPException(502,f'平台返回 HTTP {r.status_code}')
        data=r.json() if r.content else {}
    except HTTPException:raise
    except Exception as ex:
        raise HTTPException(503,'SA Selection 预检失败 · '+type(ex).__name__)
    cnt=data.get('count')
    results=data.get('results') or []
    if cnt is None and isinstance(results,list):cnt=len(results)
    return dict(
        count=int(cnt or 0),
        min_count=min_count,
        ok=int(cnt or 0)>=min_count,
        sample=results[:10] if isinstance(results,list) else [],
        selection=selection,region=region,delay=delay,at=now(),
    )

@app.post('/api/export')
def export(b:dict):
    heads='ID 评级 Pyramids 类型 Self_Correlation Power_Pool_Correlation Prod_Correlation Sharpe Turnover(%) Fitness Returns(%) Drawdown(%) Margin(%ooo) Long_Count Short_Count 操作符数量 Neutralization 详情网址'.replace('_','~').split()
    rows=[[x.replace('~',' ') for x in heads]]
    with connect() as c:
        for i in b['ids'][:1000]:
            a=single(c,i);v=view(c,a);m=json.loads(a['meta'] or '{}').get('metrics',{}) or {}
            asset=json.loads(a['asset'] or '{}')
            latest=c.execute("select body from evidence where id=? and kind='details' and state='COMPLETE'",(i,)).fetchone()
            metric=(json.loads(latest[0])['body'] if latest else asset).get('is') or {}
            pct=lambda n:round(n*100,4) if n is not None else None
            values=[i,v['grade'],v['pyramid'],v['route'],v['sc'],v['ppc'],v['pc'],a['sh'],pct(a['turn']),a['fit'],pct(a['ret']),pct(a['dd']),m.get('margin_bp',metric.get('margin')*10000 if metric.get('margin')!=None else None),m.get('long_count',metric.get('longCount')),m.get('short_count',metric.get('shortCount')),v['ops'] if v['ops'] is not None else m.get('operator_count'),v['settings'].get('neutralization'),'https://platform.worldquantbrain.com/alpha/'+i]
            rows.append(['-' if x is None else "'"+x if isinstance(x,str) and x.startswith(('=','+','-','@')) else x for x in values])
    f=io.BytesIO()
    if b['format']=='xlsx':
        wb=Workbook()
        for r in rows:wb.active.append(r)
        wb.save(f)
    elif b['format']=='md':
        rows.insert(1,['---']*18)
        f.write(('\n'.join('| '+' | '.join(map(str,r))+' |' for r in rows)).encode())
    else:
        s=io.StringIO();csv.writer(s).writerows(rows);f.write(s.getvalue().encode('utf-8-sig'))
    f.seek(0)
    return StreamingResponse(f,media_type='application/octet-stream')
