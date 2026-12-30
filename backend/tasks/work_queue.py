"""Read-only view of local execution, separate from research task ownership."""
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path

from backend.storage import storehub as store
from backend.platform import verification

_lock = threading.Lock()
_running = {}

BEIJING = timezone(timedelta(hours=8))


def queue_day(clock=None):
    return datetime.fromtimestamp(time.time() if clock is None else clock, BEIJING).date().isoformat()


@contextmanager
def screening(title):
    key = 'screen:' + str(time.monotonic_ns())
    row = dict(key=key, kind='screen', name=title, state='running', at=store.now(), note='Hub 本地筛选')
    with _lock:
        _running[key] = row
    end = 'attention'
    try:
        yield
        end = 'done'
    finally:
        with _lock:
            _running.pop(key)
        with store.connect() as c:
            store.event(c,'local_screen',key,dict(row,state=end,note='筛选完成' if end=='done' else '筛选异常'))


def week_start(day):
    return (datetime.fromisoformat(day).date()-timedelta(days=6)).isoformat()


def mining(db, clock):
    day=queue_day(clock)
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=.5)) as c:
        rows = c.execute("""select key,state,updated,next_at,
            case when json_valid(metadata) then json_extract(metadata,'$.family') end,
            case when json_valid(metadata) then json_extract(metadata,'$.route') end,
            case when json_valid(payload) then json_extract(payload,'$[0].settings.region') end,
            case when json_valid(payload) then json_array_length(payload) end
            from batches where state in ('RUNNING','QUEUED','FETCH_PENDING','UNCERTAIN','PAUSED_RESEARCH')
            and (date(updated,'+8 hours') between ? and ? or (state='RUNNING'
                and unixepoch(updated) between ? and ?))""",(week_start(day),day,int(clock-900),int(clock)))
        for key, raw, at, due, family, route, region, size in rows:
            if raw=='RUNNING':
                try:
                    age = clock - datetime.fromisoformat(at.replace('Z','+00:00')).timestamp()
                except (ValueError,TypeError,AttributeError,OverflowError):
                    age = None
                if age is not None and 0 <= age <= 900:
                    state,note = 'running','模拟中'
                else:
                    state,note = 'attention','超过 15 分钟未更新' if age and age>900 else '更新时间异常'
            elif raw=='QUEUED':
                state,note = ('waiting','等待调度') if (due or 0)>clock else ('queued','等待执行')
            elif raw=='FETCH_PENDING':
                state,note = 'waiting','等待取回结果'
            elif raw=='PAUSED_RESEARCH':
                state,note = 'paused','研究已暂停'
            else:
                state,note = 'attention','平台回执未确认'
            yield dict(key='batch:'+key, kind='mine', name=family or key[:12], state=state,
                       route=route, region=region, at=at, note=note, size=size, batch=key[:12])


def daily_jobs(c, day, start=None):
    # A queued job may still carry a receipt from an earlier attempt. Its
    # current request stays live until the worker records a terminal result.
    verification.pc_order(c)
    return c.execute("""select j.*,a.route,a.region,a.sh,a.fit,coalesce(strftime('%Y-%m-%dT%H:%M:%SZ',sa.ended,'unixepoch'),e.at) at,k.k is not null as automatic,
        case when j.kind='pc' or (j.kind='check' and (a.route like 'SA%' or a.route='PPA'))
            then pc_preferred(a.route,a.region,a.settings,a.sh,a.fit) end preferred,
        coalesce(p.started,sa.started) poll_start,coalesce(p.ended,sa.ended) poll_end,coalesce(p.round_no,sa.round_no) round_no
        from jobs j left join alpha a using(id)
        left join pc_poll p on p.id=j.id and j.kind='pc'
        left join sa_poll sa on sa.id=j.id and j.kind='check'
        left join evidence e on e.id=j.id and e.kind=j.kind
        left join kv k on k.k='auto_pc:'||j.id and json_extract(k.v,'$.kind')=j.kind
        where j.state='QUEUED' or (j.state in ('UNKNOWN','DONE','FAILED','MATERIALS') and date(coalesce(strftime('%Y-%m-%dT%H:%M:%SZ',sa.ended,'unixepoch'),e.at),'+8 hours') between ? and ?)
        order by j.state='QUEUED' desc,j.state='UNKNOWN' desc,p.started is not null desc,j.priority>=5 desc,preferred desc,j.priority desc,j.due,j.id""",(start or day,day))


def queries(clock):
    with verification.claim_lock:
        active = set(verification._inflight)
    with store.connect() as c:
        cooldowns={k:verification.cooldown_until(c,k) for k in verification.ALL_KINDS}
        day=queue_day(clock)
        rows = daily_jobs(c,day,week_start(day))
        names = {'pc':'ProdCorr','check':'官方终验','details':'基础资料','pnl':'PnL','yearly':'年度统计'}
        for j in rows:
            aid,kind = j['id'],j['kind']
            sa=kind=='check' and j['route'] in verification.SA_ROUTES
            ppa=kind=='check' and j['route']=='PPA'
            cooldown=0 if (sa or ppa) and not store.get(c,'saPending:'+aid,{}).get('full') else cooldowns.get(kind,0)
            at = j['at']
            if j['state']=='DONE':
                state,note = 'done',j['reason'] or '查询完成'
            elif j['state'] in ('FAILED','MATERIALS'):
                state,note = j['state'].lower(),j['reason']
            elif j['state']=='UNKNOWN':
                state,note = 'attention',j['reason'] or '未取得有效回执'
            else:
                at = None  # Evidence from a previous run is not this request's start time.
                if (aid,kind) in active:
                    state,note = 'running','正在查询'
                elif max(cooldown,j['due'])>clock:
                    state,note = 'waiting', '该接口冷却' if cooldown>clock else '等待重试'
                    note += f" · {int(max(cooldown,j['due'])-clock)+1} 秒"
                else:
                    state,note = 'queued','等待执行'
            progress={}
            if j['preferred'] is not None and j['state']=='QUEUED':
                progress.update(sh=j['sh'],fit=j['fit'],preferred=bool(j['preferred']),manual=j['priority']>=5)
            if (kind=='pc' or sa or ppa) and j['round_no']:
                start=j['poll_start']
                if start is None:note=j['reason'] or '本轮超时 · 延迟重试'
                elif state=='waiting' and cooldown>clock:note='官方限流 · 等待接口恢复'
                elif state=='waiting' and cooldown<=clock:note=j['reason'] or '等待平台计算'
                elapsed=max(0,int((j['poll_end'] or clock)-start)) if start is not None else verification.PC_WINDOW
                progress.update(round=j['round_no'],elapsed=elapsed,window=verification.PC_WINDOW,
                              nextPoll=max(cooldown,j['due'])*1000 if state=='waiting' else None)
            yield dict(key=f'job:{aid}:{kind}',kind='pc' if sa or ppa else kind if kind in ('pc','check') else 'data',**progress,
                       name=aid, alpha=aid, route=j['route'],region=j['region'],state=state,at=at,
                       note=f"{'PPA · PPC' if ppa else 'SA PC / SC' if sa else names.get(kind,kind)} · {note}", tries=j['tries'])


def workflows():
    # Only report known commands from the configured source, never return argv or paths.
    import psutil
    commands = {'screen':('screen','候选粗筛'),'diversify':('screen','组合去重筛选'),
                'sa-correlate':('pc','SA 相关性核查'),'check':('check','来源终验')}
    script = store.SOURCE/'tools/workflow.py'
    for proc in psutil.process_iter(['name']):
        if not (proc.info['name'] or '').lower().startswith('python'):continue
        try:
            args = proc.cmdline()
            for i,arg in enumerate(args[:-1]):
                if not arg.endswith('workflow.py') or args[i+1] not in commands:continue
                if (Path(proc.cwd())/arg).resolve()!=script:continue
                kind,title = commands[args[i+1]]
                route = args[args.index('--route')+1] if '--route' in args else None
                if route not in verification.ROUTES:route=None
                yield dict(key=f'workflow:{proc.pid}',kind=kind,name=title,state='running',route=route,
                           at=datetime.fromtimestamp(proc.create_time(),timezone.utc).isoformat(),
                           note=f'来源进程 · PID {proc.pid}',started=True)
                break
        except (psutil.Error,OSError,IndexError,ValueError):continue


def submissions(day):
    from backend.platform import operator_ui
    start=week_start(day) if day else ''
    states={'PREVIEW':'queued','DISPATCHING':'running','UNCERTAIN':'attention','VERIFIED':'accepted',
            'REJECTED':'rejected','NOT_SENT':'unsent','EXPIRED':'unsent','CANCELLED':'unsent'}
    with store.connect() as c:
        verified=set()
        if operator_ui._has_intents(c):
            for row in c.execute("""select i.*,a.route,a.region,
                    coalesce((select e.at from events e where e.target=i.ref order by seq desc limit 1),i.at) updated
                    from intents i left join alpha a using(id) where i.action='submit'"""):
                state=states.get(row['state'])
                if not state:continue
                i=row['id']
                if state=='accepted':verified.add(i)
                at=row['updated']
                if state not in ('queued','running','attention') and not start<=datetime.fromisoformat(at.replace('Z','+00:00')).astimezone(BEIJING).date().isoformat()<=day:continue
                if state=='unsent':
                    note={'EXPIRED':'预览已过期','CANCELLED':'已取消','NOT_SENT':'发送前停止'}[row['state']]
                    if row['reason']:note+=' · '+row['reason']
                elif state in ('queued','running'):note=row['reason'] or '正在提交，等待平台回执'
                else:note=operator_ui.receipt_message(c,row)
                progress=store.get(c,'receiptProgress:'+row['ref'],{})
                extra=dict(tries=progress.get('tries',0))
                if state=='running' and progress:
                    extra.update(nextPoll=progress.get('nextPoll'),window=operator_ui.RECEIPT_WINDOW,
                                 elapsed=max(0,int(time.time()-progress['started'])))
                yield dict(key='submit:'+row['ref'],kind='submit',name=i,alpha=i,route=row['route'],
                           region=row['region'],state=state,at=at,note=note,**extra)
        for i,route,region,at in c.execute("""select id,route,region,submitted from alpha
                where submitted is not null and date(submitted,'+8 hours') between ? and ?
                and json_extract(asset,'$.status')='ACTIVE'""",(start,day)):
            if i not in verified:
                yield dict(key='synced:'+i,kind='submit',name=i,alpha=i,route=route,region=region,
                           state='accepted',at=at,note='BRAIN 账户同步 · 已记录提交时间')


def snapshot(compact=False):
    clock=time.time()
    day=queue_day(clock)
    warnings=[]
    with _lock:
        items=list(_running.values())
    with store.connect() as c:
        for at,body in c.execute("select at,body from events where kind='local_screen' and date(at,'+8 hours') between ? and ?",(week_start(day),day)):
            items.append(dict(store.json.loads(body),at=at))
    items.extend(queries(clock))
    items.extend(submissions(day))
    try:
        items.extend(mining(store.STATE/'queue.sqlite3',clock))
    except (sqlite3.Error,OSError):warnings.append('未能读取挖掘队列')
    try:
        items.extend(workflows())
    except (ImportError,OSError):warnings.append('来源进程状态不可用')
    counts=Counter(x['state'] for x in items)
    live=Counter(x['kind'] for x in items if x['state']=='running')
    data=dict(at=store.now(),day=day,counts=counts,live=live,warnings=warnings)
    if not compact:
        from backend.tasks import mining_watch
        data['runners']=mining_watch.status()
        order=['running','queued','waiting','attention','failed','materials','rejected','unsent','paused','accepted','done']
        items.sort(key=lambda x:x['at'] or '',reverse=True)
        items.sort(key=lambda x:order.index(x['state']))
        data['items']=items
    return data
