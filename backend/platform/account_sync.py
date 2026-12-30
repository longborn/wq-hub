"""Bounded read-only import, checkpointed by creation time and ties."""
import threading
from datetime import timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from backend.platform.verification import remote, refresh_info, cooldown_until, failure_reason
from backend.storage.storehub import *
from lib.runner import platform_day

NY=ZoneInfo('America/New_York')
def parse(t):
    dt=datetime.fromisoformat(t.replace('Z','+00:00'))
    if dt.tzinfo is None:raise ValueError('missing timezone')
    return dt

def get_json(path):
    r=remote(path)
    r.raise_for_status()
    return r.json()

def by_user(opts):
    payload=get_json('/users/self/alphas?'+urlencode(opts))
    if any(x.get('author')!=ACCOUNT for x in payload['results']):
        raise ValueError('account mismatch')
    return payload

def import_page():
    with connect() as c:
        cursor=get(c,'history',{})
    if cursor.get('done'):return False
    before=cursor.get('before') or now()
    off=cursor.get('offset',0)
    params={'dateCreated<':before,'order':'-dateCreated','offset':off,'limit':100}
    data=by_user(params)
    rows=data['results']
    if not rows and data['count']>off:raise ValueError('empty intermediate page')
    cursor2=dict(cursor)
    if rows:
        stamps=[parse(x['dateCreated']) for x in rows]
        if stamps!=sorted(stamps,reverse=True) or max(stamps)>=parse(before):
            raise ValueError('unordered or out-of-bounds history')
        oldest=stamps[-1]
        boundary=(oldest+timedelta(seconds=1)).isoformat()
        # Include the entire final second; next request skips only ties already read.
        if parse(boundary)>=parse(before):
            cursor2.update(before=before,offset=off+len(rows))
        else:
            cursor2.update(before=boundary,offset=sum(t==oldest for t in stamps))
        cursor2['earliest']=rows[-1]['dateCreated']
        cursor2['latest']=cursor.get('latest',rows[0]['dateCreated'])
    cursor2.update(done=off+len(rows)>=data['count'] and data['count']<10000,at=now(),
                   pages=cursor.get('pages',0)+1,read=cursor.get('read',0)+len(rows),error='')
    if cursor2.get('offset',0)>=10000 and not cursor2['done']:raise ValueError('timestamp bucket exceeded server limit')
    h=stash(js(data).encode())
    with connect() as c:
        c.execute('begin immediate')
        if get(c,'history',{})!=cursor:return False
        for row in rows:
            if row.get('type') in ('REGULAR','SUPER') and row.get('is'):
                ingest(c,row,'BRAIN · 历史记录',h)
        put(c,'history',cursor2)
    return not cursor2['done']

def _classify_sa_row(route,asset_raw):
    """Classify a submitted Super Alpha into SA_OWN or SA_NOT_OWN using asset JSON first (like BrainAuto)."""
    asset={}
    if asset_raw:
        try:asset=json.loads(asset_raw) if isinstance(asset_raw,str) else asset_raw
        except Exception:asset={}
    is_super=(asset.get('type')=='SUPER') or str(route or '').startswith('SA')
    if not is_super:return None
    if asset:
        from lib.superalpha import sa_route
        detected=sa_route(asset)
        if detected in ('SA_OWN','SA_NOT_OWN'):return detected
        tags=asset.get('tags') or []
        if 'SA_NOT_OWN' in tags:return 'SA_NOT_OWN'
        if 'SA_OWN' in tags:return 'SA_OWN'
    if route in ('SA_OWN','SA_NOT_OWN'):return route
    return 'SA_UNKNOWN'

def quarter_sa_counts(c):
    """Read-only count of current-quarter submitted Own SA vs Not Own SA using EST bounds and sa_route(asset)."""
    from lib.coverage import _quarter_bounds
    _,start,end=_quarter_bounds()
    own=0;not_own=0;unknown=0
    for route,sub,asset_raw in c.execute("select route,submitted,asset from alpha where submitted is not null and submitted!='UNKNOWN'"):
        try:
            sub_day=parse(sub).astimezone(NY).date().isoformat()
        except Exception:
            sub_day=str(sub)[:10]
        if not (start<=sub_day<end):continue
        kind=_classify_sa_row(route,asset_raw)
        if not kind:continue
        if kind=='SA_NOT_OWN':not_own+=1
        elif kind=='SA_OWN':own+=1
        else:unknown+=1
    return dict(own=own,not_own=not_own,unknown=unknown,total=own+not_own+unknown)

POLL_SECONDS=10
_poll_lock=threading.Lock()
_wake=threading.Event()
_visible_until=0

def status_visible():
    # All open dashboards share one poller, never one BRAIN request per tab.
    global _visible_until
    if time.monotonic()>=_visible_until:_wake.set()
    _visible_until=time.monotonic()+35

def submission_changed():
    _wake.set()

def _submitted(start):
    resp=by_user({'dateSubmitted>':(start-timedelta(seconds=1)).isoformat(),'limit':100,'offset':0})
    if resp['count']!=len(resp['results']):raise ValueError('truncated daily response')
    return [a for a in resp['results'] if a.get('dateSubmitted') and parse(a['dateSubmitted'])>=start]

def _simulations(start):
    totals=get_json('/users/self/activities/simulations?'+urlencode({'date>':(start-timedelta(days=8)).date().isoformat()}))
    records=totals.get('records',{}).get('records',[])
    if not records:raise ValueError('empty simulation history')
    count=next((r[1] for r in records if r[0]==start.date().isoformat()),0)
    if type(count) not in (int,float) or count<0:raise ValueError('invalid simulation count')
    return dict(simulations=count,last=totals.get('yesterday'))

def daily_account():
    """Keep independent last-good timestamps. Never promote statistics to check evidence."""
    with _poll_lock:
        day=platform_day()
        start=datetime.fromisoformat(day).replace(tzinfo=NY)
        with connect() as c:
            daily=get(c,'daily',{})
            if daily.get('day')!=day:daily={'day':day}
            if daily.get('simulations') is not None:daily.setdefault('simAt',daily.get('at'))
        errors={}
        for key,read_status in [('submitted',_submitted),('simulations',_simulations)]:
            try:
                data=read_status(start)
                if platform_day()!=day:return False
                with connect() as c:
                    if key=='submitted':
                        for a in data:
                            known=c.execute('select 1 from alpha where id=? and submitted is not null',(a['id'],)).fetchone()
                            if not known and ingest(c,a,'BRAIN · 今日提交',asset=True):
                                put(c,'poolChange',now())
                        daily.update(at=now(),submitted=len(data),regular=sum(a['type']=='REGULAR' for a in data),
                                     super=sum(a['type']=='SUPER' for a in data))
                    else:
                        daily.update(data,simAt=now())
                    put(c,'daily',daily)
            except Exception as exc:
                errors[key]=failure_reason(exc)
        with connect() as c:
            put(c,'statusPoll',dict(at=now(),errors=errors))
        return not errors

def counters():
    db=STATE/'queue.sqlite3'
    if not db.exists():return {}
    q=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=3)
    try:
        live=q.execute("select payload,updated from batches where state='RUNNING'").fetchall()
        totals={'REGULAR':0,'SUPER':0,'old':0}
        for raw,stamp in live:
            if not stamp or (datetime.now(timezone.utc)-parse(stamp)).total_seconds()>900:
                totals['old']+=1
                continue
            types=[a.get('type','REGULAR') for a in json.loads(raw)]
            totals['REGULAR']+=int('REGULAR' in types)
            totals['SUPER']+=types.count('SUPER')
        return totals
    finally:q.close()

def latest_capacity():
    # Only runner snapshots carry the simulation service's limit. A list GET
    # returns a different, per-minute quota.
    day=platform_day()
    best={}
    for folder in [SOURCE/'runs',SOURCE/'runs/agent_jobs']:
        for f in [folder/'summary.json',*folder.glob('*/run_summary.json'),*folder.glob('*/summary.json')]:
            if not f.is_file() or f.stat().st_size>2000000 or time.time()-f.stat().st_mtime>172800:continue
            try:
                raw=read(f)
                if raw.get('platform_day')==day and raw.get('quota_limit') is not None and raw.get('observed_at','')>best.get('observed_at',''):
                    best={k:raw.get(k) for k in ('observed_at','quota_limit','quota_remaining_lower_estimate','quota_reset_at','platform_day')}
            except Exception:continue
    with connect() as c:put(c,'capacity',best)

def submission_limits(target):
    """Read final quota items independently of pending signal checks."""
    if not valid(target):raise ValueError('invalid target')
    r=remote('/alphas/'+target+'/check')
    if r.status_code!=200 or not r.content.strip():return {}
    checks=extract_checks(r.json()) or []
    from backend.platform.verification import record_limits
    with connect() as c:
        return record_limits(c,target,now(),checks)

def not_own_quota(limits,day):
    rows=[limits.get(k,{}) for k in ('SUPER_SUBMISSION','NON_SELF_SUPER_ALPHA')]
    if any(q.get('day')!=day or not q.get('at') or q.get('result') not in ('PASS','FAIL')
           or q.get('remaining') is None for q in rows):return None
    return dict(day=day,at=min(q['at'] for q in rows),
                remaining=min(q['remaining'] if q['result']=='PASS' else 0 for q in rows))

def daily_not_own():
    day=platform_day()
    with connect() as c:
        if not_own_quota(get(c,'limits',{}),day):return
        if cooldown_until(c,'check')>time.time() or os.getenv('WQ_OFFLINE')=='1':return
        attempt=get(c,'notOwnAttempt',{})
        if attempt.get('day')==day and time.time()<attempt['retry']:return
        row=c.execute("""select id from alpha where route='SA_NOT_OWN' and submitted is null
            and coalesce(stage,'') not in ('SUBMITTED','RETIRED','PARKED')
            order by created desc limit 1""").fetchone()
        put(c,'notOwnAttempt',dict(day=day,retry=time.time()+1800))
    if row:
        try:
            if not submission_limits(row[0]):raise ValueError('empty quota')
        except Exception as exc:
            reason=failure_reason(exc)
            with connect() as c:
                put(c,'notOwnAttempt',dict(day=day,retry=max(time.time()+300,cooldown_until(c,'check')),reason=reason))
            logging.warning('额度查询失败：%s',reason)

def history_worker():
    while True:
        try:
            with connect() as c:
                running=get(c,'historyEnabled',False)
                cooling=cooldown_until(c,'/users/self/alphas')>time.time()
                waiting=c.execute("select 1 from jobs where state='QUEUED' limit 1").fetchone()
            if running and not cooling and not waiting:
                more=import_page()
                if not more:
                    with connect() as c:put(c,'historyEnabled',False)
        except Exception as e:
            logging.exception('history')
            with connect() as c:
                put(c,'history',{**get(c,'history',{}),'error':type(e).__name__})
                if isinstance(e,ValueError):put(c,'historyEnabled',False)
            time.sleep(45)
        time.sleep(8)

def account_cooldown(c):
    # Daily reads are independent; keep polling while either endpoint is available.
    return min(cooldown_until(c,'/users/self/alphas'),cooldown_until(c,'/users/self/activities/simulations'))


def resources(c):
    day=platform_day()
    daily=get(c,'daily',{})
    limits=get(c,'limits',{})
    cap=get(c,'capacity',{})
    if cap.get('platform_day')!=day:cap={}
    if daily.get('day')!=day:daily={}
    pool_chg=get(c,'poolChange','')
    # Display only: show today's counts even without a known cap. Keep official
    # checks untouched in kv.limits for basket_readiness and final confirmation.
    for k,field in [('REGULAR_SUBMISSION','regular'),('SUPER_SUBMISSION','super'),('NON_SELF_SUPER_ALPHA',None)]:
        item=limits.setdefault(k,{})
        at=item.get('at')
        item['stale']=not at or item.get('day')!=day or time.time()-parse(at).timestamp()>1800 or at<=pool_chg
        lim=item.get('limit')
        if field and daily.get(field) is not None:
            used=daily[field]
            item.update(live_used=used,live_at=daily.get('at'),live_source='live',
                        live_remaining=max(0,lim-used) if lim is not None else None)
        elif item.get('used') is not None:
            item.update(live_used=item['used'],live_at=at,live_remaining=item.get('remaining'),
                        live_source='cached' if item['stale'] else 'check')
    estimate=None
    prior=limits.get('REGULAR_SUBMISSION',{})
    if prior.get('stale') and daily.get('regular') is not None and prior.get('limit') is not None:
        estimate=max(0,prior['limit']-daily['regular'])
    sa_q=quarter_sa_counts(c)
    sim_limit=cap.get('quota_limit') or 5000
    poll=get(c,'statusPoll',{})
    return dict(daily=daily,not_own_quota=not_own_quota(limits,day),estimate=estimate,capacity=cap,limits=limits,history=get(c,'history',{}),
                offline=os.getenv('WQ_OFFLINE')=='1',poll=poll,cooldown=account_cooldown(c),
                running=get(c,'historyEnabled',False),concurrent=counters(),sa_quarter=sa_q,sim_limit=sim_limit,
                syncing=get(c,'reading',{}),lastBackup=get(c,'lastBackup'),limitAttempt=get(c,'limitAttempt',{}))

def refresh_genius():
    """Read-only live refresh of Genius summary, consultant leaderboard, and quarter pyramid-alphas."""
    summary=get_json('/users/self/consultant/summary')
    leader={}
    try:
        leader=get_json('/consultant/boards/leader?'+urlencode({'user':ACCOUNT}))
    except Exception:
        logging.warning('consultant leaderboard unavailable')
    pyramids={}
    try:
        pyramids=get_json('/users/self/activities/pyramid-alphas')
    except Exception:
        logging.warning('pyramid-alphas unavailable')
    at=now()
    with connect() as c:
        put(c,'geniusLive',dict(at=at,summary=summary,leader=leader))
        if isinstance(pyramids,dict) and isinstance(pyramids.get('pyramids'),list):
            put(c,'pyramidAlphas',dict(at=at,pyramids=pyramids['pyramids']))
        event(c,'同步 Genius','genius',{'level':(summary.get('performance') or {}).get('currentLevel'),'pyramids':len(pyramids.get('pyramids') or [])})
    return dict(at=at,summary=summary,leader=leader,pyramids=pyramids.get('pyramids') or [])

def refresh_resources():
    if os.getenv('WQ_OFFLINE')=='1':return False
    with connect() as c:
        if account_cooldown(c)>time.time():return False
    return daily_account()

def status_worker():
    if os.getenv('WQ_OFFLINE')=='1':return
    next_capacity=0
    failures=0
    while True:
        started=time.monotonic()
        try:
            ok=refresh_resources()
            daily_not_own()
            failures=0 if ok else min(failures+1,4)
            if started>=next_capacity:
                next_capacity=started+300
                latest_capacity()
        except Exception:
            logging.exception('live status poll')
            failures=min(failures+1,4)
        delay=POLL_SECONDS*2**failures if time.monotonic()<_visible_until else 180
        _wake.wait(max(1,started+delay-time.monotonic()))
        _wake.clear()
