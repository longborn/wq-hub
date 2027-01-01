import os, sys, json, gzip, hashlib, sqlite3, re, csv, time, logging
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
if not os.getenv("WQ_SOURCE"):
    raise RuntimeError("Set WQ_SOURCE to the compatible research project root.")
SOURCE = Path(os.environ["WQ_SOURCE"]).expanduser().resolve()
if not (SOURCE/"tools/lib/common.py").is_file():
    raise RuntimeError("WQ_SOURCE must contain tools/lib/common.py.")
STATE = SOURCE / "tracking/state"
DATA = Path(os.environ.get("WQ_DATA", BASE/"data")).resolve()
DATA.mkdir(exist_ok=True,parents=True)
ACCOUNT = os.environ.get("WQ_ACCOUNT","").strip()
if not re.fullmatch(r"[A-Za-z0-9_-]{3,80}",ACCOUNT):
    raise RuntimeError("Set WQ_ACCOUNT to your platform account ID.")
DB = DATA / (ACCOUNT+".sqlite")
sys.path.insert(0,str(SOURCE/"tools"))
from lib.common import policy
from lib.coverage import build_quarter_inventory
from lib.gates import extract_checks, correlation_max, number
from lib.api import Client

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def js(x): return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def sha(x): return hashlib.sha256(x).hexdigest()
def read(p,default=None):
    if not p or not Path(p).is_file(): return default if default is not None else {}
    return json.loads(Path(p).read_bytes())

@contextmanager
def connect():
    c=sqlite3.connect(DB,timeout=25)
    c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()

def retry_local(operation):
    """Retry a complete local transaction, never a network operation."""
    for attempt in range(4):
        try:return operation(attempt)
        except sqlite3.OperationalError as exc:
            if attempt==3 or (getattr(exc,'sqlite_errorcode',0)&255) not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
            logging.warning('数据库写入冲突，重开事务 %s/3',attempt+1)
            time.sleep(.15*2**attempt)

def dispatched_ids(c):
    if not c.execute("select 1 from sqlite_master where type='table' and name='intents'").fetchone():
        return set()
    return {r[0] for r in c.execute("""select distinct id from intents where action='submit'
        and state in ('DISPATCHING','UNCERTAIN','VERIFIED')""")}

def setup():
    with connect() as c:
        c.execute('pragma journal_mode=WAL')
        c.executescript("""
        create table if not exists kv(k text primary key,v text);
        create table if not exists files(path text primary key,stamp text,digest text,n int);
        create table if not exists sources(path text primary key);
        create table if not exists ledger_members(src text,id text,route text,status text,role text,primary key(src,id));
        create table if not exists alpha(id text primary key,route text,region text,code text,settings text,fp text,sh real,fit real,turn real,dd real,ret real,created text,submitted text,tags text,eligible int,atom int,stage text,grade text,meta text,asset text,gate_pass int,mult real,mult_info text);
        create index if not exists hist on alpha(created desc);
        create index if not exists dupe on alpha(fp);
        create index if not exists filt on alpha(stage,submitted);
        create index if not exists open_route on alpha(route,id) where submitted is null;
        create table if not exists origins(id text,src text,digest text,primary key(id,src));
        create table if not exists opinions(id text,src text,entry text,primary key(id,src));
        create table if not exists personal(id text primary key,star int default 0,note text default '',rating text default '',flag text default '');
        create table if not exists basket(id text primary key,pos int);
        create table if not exists task(id text primary key,title text,state text,owner text,rev int,updated text,body text,mirror int);
        create table if not exists ui_usage(at text,control text,context text,metric text,n integer);
        create index if not exists usage_time on ui_usage(at);
        create table if not exists events(seq integer primary key,at text,actor text,kind text,target text,body text);
        create table if not exists jobs(id text,kind text,state text,tries int,due real,priority int,reason text,primary key(id,kind));
        create table if not exists pc_request_log(
            seq integer primary key,id text not null,at text not null,elapsed_ms integer,
            http_status integer,retry_after text,content_type text,body_bytes integer,body text,error text);
        create index if not exists pc_request_alpha on pc_request_log(id,seq);
        create table if not exists pc_poll(id text primary key,started real,round_no integer not null,ended real);
        create table if not exists sa_poll(id text primary key,started real,round_no integer not null,ended real,attempt int default 0);
        create trigger if not exists clear_sa_poll after delete on jobs when old.kind='check'
        begin delete from sa_poll where id=old.id; end;
        create trigger if not exists clear_pc_poll after delete on jobs when old.kind='pc'
        begin delete from pc_poll where id=old.id; end;
        create table if not exists evidence(id text,kind text,at text,state text,val real,body text,primary key(id,kind));
        create table if not exists history(id text,kind text,at text,state text,val real,body text);
        create index if not exists he on history(id,kind);
        create table if not exists datasets(id text,region text,delay int,universe text,name text,category text,description text,field_count int,alpha_count int,updated text,primary key(id,region,delay,universe));
        create table if not exists data_fields(id text,region text,delay int,universe text,dataset_id text,category text,field_type text,description text,user_count int,alpha_count int,updated text,primary key(id,region,delay,universe));
        create index if not exists df_rdu on data_fields(region,delay,universe);
        create index if not exists df_ds on data_fields(dataset_id);
        """)
        existing_cols={r[1] for r in c.execute('pragma table_info(alpha)')}
        for col,typ in [('gate_pass','int'),('mult','real'),('mult_info','text'),('ops_count','int')]:
            if col not in existing_cols:c.execute(f'alter table alpha add column {col} {typ}')
        c.execute('create index if not exists mult_idx on alpha(mult desc)')
        # Keep the raw index for deduplication and re-evaluation. Discovery uses
        # only metric passes; a platform pass or submission takes precedence.
        c.execute("create index if not exists metric_pass on alpha(gate_pass) where gate_pass=1")
        c.execute("create index if not exists submitted_assets on alpha(submitted) where submitted is not null")
        c.execute("""create view if not exists hub_alpha as
            select a.* from alpha a
            where a.submitted is not null or a.id in (
                select substr(k,10) from kv where k glob 'decision:*'
                and json_extract(v,'$.verdicts.platform')='PASS'
            ) or (a.gate_pass=1
                and not exists (
                    select 1 from json_each(a.meta,'$.reasons') r
                    where r.value like 'Snapshot numeric gap:%' or r.value like 'Snapshot FAIL:%'
                       or (a.route='RA' and r.value like 'RA period evidence:%')
                ) and
                case when a.route='PPA' or (a.route='UNCLASSIFIED' and a.eligible=1)
                     then a.sh>=1 and a.turn between .01 and .7
                     else
                       case when a.route like 'SA%' then a.turn>=.02 and a.turn<.4
                            else a.turn between .01 and .7 end
                       and case when json_extract(a.settings,'$.delay')=0 then
                           a.fit>=1.5 and case when a.region='CHN' then a.sh>=3.5 and a.ret>=.12 else a.sh>=2.69 end
                         else a.fit>=1 and case when a.region='CHN' then a.sh>=2.08 and a.ret>=.08 else a.sh>=1.58 end
                       end
                end)""")
        from backend.research import screening
        screening.setup(c)
        from backend.storage import ba_catalog
        ba_catalog.setup(c)
        from backend.tasks import task_acceptance
        task_acceptance.setup(c)
        # Replace the former membership-based view in a single transaction.
        if not c.in_transaction:c.execute('begin')
        c.execute("create index if not exists events_kind_target on events(kind,target)")
        c.execute("drop view if exists tracked_alpha")
        c.execute("""create view tracked_alpha as
            select a.* from alpha a
            where a.submitted is null and coalesce(a.stage,'') not in ('PARKED','RETIRED','SUBMITTED')
              and not exists(select 1 from pc_outcome o where o.id=a.id and o.route=a.route and o.discarded)
              and a.id in (
                select id from screen_result
                union select substr(k,8) from kv where k glob 'passed:*'
                  and json_extract(v,'$.route')=(select route from alpha where id=substr(k,8))
                union select substr(k,10) from kv where k glob 'decision:*'
                  and json_extract(v,'$.verdicts.platform')='PASS'
                  and json_extract(v,'$.report.platform.state')='PASS'
                  and json_extract(v,'$.report.route')=(select route from alpha where id=substr(k,10))
              )""")
        c.execute("insert or ignore into sources values(?)",(str(SOURCE),))

def storage_stats(c):
    db_bytes=DB.stat().st_size if DB.exists() else 0
    wal_path=Path(str(DB)+'-wal'); shm_path=Path(str(DB)+'-shm')
    wal_bytes=wal_path.stat().st_size if wal_path.exists() else 0
    shm_bytes=shm_path.stat().st_size if shm_path.exists() else 0
    alpha_count=c.execute('select count(*) from alpha').fetchone()[0]
    obj_dir=DATA/'objects'
    obj_bytes=0;obj_files=0
    if obj_dir.exists():
        for root_d,_,names in os.walk(obj_dir):
            for nm in names:
                p=Path(root_d)/nm
                try:
                    obj_bytes+=p.stat().st_size;obj_files+=1
                except OSError:pass
    backup_dir=DATA/'backups'
    backup_bytes=0;backup_files=0
    if backup_dir.exists():
        for root_b,_,names in os.walk(backup_dir):
            for nm in names:
                try:
                    backup_bytes+=(Path(root_b)/nm).stat().st_size;backup_files+=1
                except OSError:pass
    pnl_count=c.execute("select count(*) from evidence where kind='pnl'").fetchone()[0]
    stale_pnl=c.execute("""select count(*) from evidence e join alpha a using(id)
        left join personal p using(id)
        where e.kind='pnl' and a.submitted is null and coalesce(p.star,0)=0
        and a.id not in (select id from basket)
        and datetime(e.at)<datetime('now','-90 days')""").fetchone()[0]
    yearly_count=c.execute("select count(*) from evidence where kind='yearly'").fetchone()[0]
    ds_count=c.execute("select count(*) from datasets").fetchone()[0]
    df_count=c.execute("select count(*) from data_fields").fetchone()[0]
    return dict(
        db_path=str(DB),
        db_bytes=db_bytes,
        db_mb=round(db_bytes/1048576,2),
        wal_bytes=wal_bytes,
        shm_bytes=shm_bytes,
        total_db_bytes=db_bytes+wal_bytes+shm_bytes,
        total_db_mb=round((db_bytes+wal_bytes+shm_bytes)/1048576,2),
        alpha_count=alpha_count,
        objects_bytes=obj_bytes,
        objects_mb=round(obj_bytes/1048576,2),
        objects_files=obj_files,
        backups_bytes=backup_bytes,
        backups_mb=round(backup_bytes/1048576,2),
        backups_files=backup_files,
        data_total_mb=round((db_bytes+wal_bytes+shm_bytes+obj_bytes+backup_bytes)/1048576,2),
        pnl_count=pnl_count,
        stale_pnl_count=stale_pnl,
        yearly_count=yearly_count,
        datasets_count=ds_count,
        fields_count=df_count,
    )
def put(c,k,v): c.execute('insert or replace into kv values(?,?)',(k,js(v)))
def get(c,k,d=None):
    x=c.execute('select v from kv where k=?',(k,)).fetchone()
    return json.loads(x[0]) if x else d
def event(c,kind,target,body=None,actor='hub'):
    c.execute("insert into events(at,actor,kind,target,body) values(?,?,?,?,?)",(now(),actor,kind,target,js(body)))
def stash(raw):
    h=sha(raw)
    p=DATA/'objects'/h[:2]/(h+'.gz')
    if not p.exists():
        p.parent.mkdir(exist_ok=True,parents=True)
        temp=p.with_suffix('.'+str(time.time_ns()))
        temp.write_bytes(gzip.compress(raw,compresslevel=1))
        temp.replace(p)
    return h

_OP_TOKEN=re.compile(
    r"(?P<comment>/\*[\s\S]*?\*/|//[^\n]*|#[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
    r"|(?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>\*\*|<=|>=|==|!=|&&|\|\||[+\-*/^<>!?~])"
    r"|(?P<punct>[()\[\]{},;:=.])"
    r"|(?P<space>\s+)"
)

def count_operators(code, exclude_backfill=False):
    """Count operators using WorldQuant BRAIN platform standard (regular.operatorCount):
    every function call occurrence + every arithmetic/comparison/logical/unary operator,
    excluding comments, strings, and unary +/- signs on numeric literals (e.g. -1).
    """
    if not code or not isinstance(code,str): return None
    tokens=[]
    for m in _OP_TOKEN.finditer(code):
        k,v=m.lastgroup,m.group()
        if k not in ('space','comment'):
            tokens.append((k,v))
    if not tokens: return 0
    total=0
    for i,(k,v) in enumerate(tokens):
        if k=='name' and i+1<len(tokens) and tokens[i+1][1]=='(':
            if not (exclude_backfill and v in ('ts_backfill','group_backfill')):
                total+=1
        elif k=='op':
            prev=tokens[i-1] if i>0 else None
            unary=prev is None or prev[0]=='op' or prev[1] in ('(',',',';','=','?',':')
            if v in ('-','+') and unary and i+1<len(tokens) and tokens[i+1][0]=='number':
                continue
            total+=1
    return total

def fingerprint(code,s): return sha(js([code.strip(),s]).encode()) if code and s else None
def valid(x): return isinstance(x,str) and re.fullmatch('[A-Za-z0-9_-]{3,80}',x)
def ingest(c,x,src,h='',asset=False,batch_route=None):
    if not isinstance(x,dict): return 0
    aid=x.get('id') or x.get('alpha_id')
    if not valid(aid) or x.get('author') not in (None,ACCOUNT): return 0
    if not asset and not any(k in x for k in ('metrics','is','expression','regular','combo','alpha_id')):return 0
    s=x.get('settings') or {}
    reg=x.get('regular') if isinstance(x.get('regular'),dict) else None
    code=reg.get('code') if reg else x.get('regular') or x.get('expression')
    if x.get('type')=='SUPER':
        code=js([x.get('selection'),x.get('combo')])
    m=x.get('is') or x.get('metrics') or {}
    tags=x.get('tags') or []
    cl=str(x.get('classifications'))
    atom='SINGLE_DATA_SET' in cl
    route=x.get('route') or 'UNCLASSIFIED'
    if x.get('type')=='SUPER':
        from lib.superalpha import sa_route
        route=sa_route(x) or (route if route in ('SA_OWN','SA_NOT_OWN') else 'SA')
    created=x.get('dateCreated') or x.get('created_at') or x.get('created')
    official_ops=reg.get('operatorCount') if reg and isinstance(reg.get('operatorCount'),int) else None
    ops_n=None if str(route).startswith('SA') or x.get('type')=='SUPER' else (official_ops if official_ops is not None else count_operators(code))
    vals=(aid,route,s.get('region') or x.get('region'),code,js(s),fingerprint(code,s),m.get('sharpe'),m.get('fitness'),m.get('turnover'),m.get('drawdown'),m.get('returns'),created,x.get('dateSubmitted'),js(tags),int('POWER_POOL_ELIGIBLE' in cl or 'PowerPoolSelected' in tags),int(atom),js(x) if asset else None,ops_n)
    c.execute("""insert into alpha(id,route,region,code,settings,fp,sh,fit,turn,dd,ret,created,submitted,tags,eligible,atom,asset,ops_count)
    values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(id) do update set
    route=case when route in ('UNCLASSIFIED','SA') and excluded.route not in ('UNCLASSIFIED','SA') then excluded.route else route end,
    code=coalesce(excluded.code,code),settings=case when excluded.fp is null then settings else excluded.settings end,
    fp=coalesce(excluded.fp,fp),region=coalesce(excluded.region,region),created=coalesce(excluded.created,created),
    sh=coalesce(sh,excluded.sh),fit=coalesce(fit,excluded.fit),turn=coalesce(turn,excluded.turn),dd=coalesce(dd,excluded.dd),ret=coalesce(ret,excluded.ret),
    eligible=max(coalesce(eligible,0),excluded.eligible),atom=max(coalesce(atom,0),excluded.atom),
    submitted=coalesce(excluded.submitted,submitted),asset=coalesce(excluded.asset,asset),
    ops_count=coalesce(excluded.ops_count,ops_count),
    tags=case when asset is null or excluded.asset is not null then excluded.tags else tags end""",vals)
    c.execute('insert or replace into origins values(?,?,?)',(aid,src,h))
    # Raw imports and agent reports may carry correlation results without a
    # candidate snapshot. Keep the observation separate from official evidence.
    if not asset:
        from backend.research.screening import snapshot
        data=snapshot(x,batch_route)
        if data:
            c.execute("""insert into screen_snapshot values(?,?,?)
                         on conflict(id) do update set digest=excluded.digest,body=excluded.body
                         where excluded.digest!='' or screen_snapshot.digest=''""",(aid,h,js(data)))
        checks=extract_checks(x) or m.get('checks') or []
        for kind,field,name in [('pc','prod_corr','PROD_CORRELATION'),('ppc','ppc','POWER_POOL_CORRELATION')]:
            if m.get(field) is not None or x.get(field) is not None or any(
                isinstance(t,dict) and t.get('name')==name and
                (t.get('value') is not None or t.get('result') in ('PASS','FAIL','WARNING')) for t in checks):
                c.execute('insert or ignore into kv values(?,?)',(f'correlation_seen:{kind}:{aid}','true'))
    return 1

def candidate(c,a,src):
    i=a.get('alpha_id')
    if not valid(i):return
    c.execute("insert or replace into opinions values(?,?,?)",(i,src,js(a)))
    old=c.execute("select meta from alpha where id=?",(i,)).fetchone()
    if old and old[0]:
        o=json.loads(old[0])
        if o.get('status') and not a.get('status') or (o.get('observed_at') or '')>(a.get('observed_at') or ''):return
    ingest(c,a,src)
    submitted_at=a.get('submitted_at') or ('UNKNOWN' if a.get('status')=='SUBMITTED' else None)
    c.execute("""update alpha set stage=case
        when submitted is null and exists(select 1 from events where kind='Alpha淘汰' and target=alpha.id)
        and ? is null then 'RETIRED' else ? end,
        route=?,grade=?,meta=?,submitted=coalesce(submitted,?),atom=max(atom,?),eligible=max(eligible,?) where id=?""",
        (submitted_at,a.get('status') or 'SHORTLIST',a.get('route') or 'UNCLASSIFIED',a.get('grade') or a.get('ra_grade') or a.get('ppa_grade'),js(a),submitted_at,int(a.get('subtype')=='ATOM'),int(a.get('route')=='PPA'),i))

def sync_ledger(c,root):
    """Replace membership atomically while retaining prior research and opinions."""
    path=root/'tracking/state/candidates.json'
    if not path.is_file():return
    entries=read(path)['candidates']
    src=str(root)
    c.execute('delete from ledger_members where src=?',(src,))
    for aid,entry in entries.items():
        if not valid(aid) or entry.get('alpha_id')!=aid:continue
        candidate(c,entry,src)
        c.execute('insert into ledger_members values(?,?,?,?,?)',
                  (src,aid,entry.get('route'),entry.get('status'),entry.get('role','PRIMARY')))

def local():
    p=read(STATE/'submitted_pool.json')
    path=Path(p.get('source',''))
    pool=read(path) if path.resolve().is_relative_to(SOURCE) else {}
    with connect() as c:
        if not get(c,'livePool') and pool:
            for a in pool['regular_rows']+pool['super_rows']:ingest(c,a,'BRAIN · 本地快照',asset=True)
            put(c,'poolAt',pool['observed_at'])
        hidden=set(get(c,'hiddenTasks',[]))
        for r in c.execute('select path from sources').fetchall():
            root=Path(r[0]);state=root/'tracking/state'
            sync_ledger(c,root)
            for f in (state/'tasks').glob('*.json'):
                try:
                    tid=root.name+':'+f.stem
                    if tid in hidden:continue
                    t=read(f)
                    c.execute('insert or replace into task values(?,?,?,?,?,?,?,1)',(tid,t.get('title') or t.get('task_id') or f.stem,t.get('status') or '?',t.get('owner_agent'),t.get('revision'),t.get('updated_at') or '',js(t)))
                except Exception:logging.exception('task %s',f.name)
        for row in c.execute("select id,meta from alpha where code is null and meta is not null").fetchall():
            ref=json.loads(row['meta']).get('evidence_path')
            if not ref:continue
            ref=(SOURCE/ref).resolve()
            p=((ref if ref.is_dir() else ref.parent)/'platform.json').resolve()
            if not p.is_relative_to(SOURCE/'tracking/evidence') or not p.exists():continue
            d=(read(p).get('details') or {}).get('body') or {}
            if d.get('id')==row['id']:ingest(c,d,str(p),stash(js(d).encode()))
        put(c,'localAt',now())

def import_file(p):
    stat=p.stat()
    stamp=str((stat.st_size,stat.st_mtime_ns))
    src=str(p)
    with connect() as c:
        if c.execute('select 1 from files where path=? and stamp=?',(src,stamp)).fetchone():return
    raw=p.read_bytes()
    d=list(csv.DictReader(raw.decode('utf-8-sig').splitlines())) if p.suffix=='.csv' else json.loads(raw)
    h=stash(raw)
    n=0
    with connect() as c:
        if p.name.startswith('shortlist_'):
            rows=d if isinstance(d,list) else next((d[k] for k in ('candidates','shortlist','items','rows') if isinstance(d.get(k),list)),[])
            for a in rows:
                a.setdefault('route','PPA' if 'ppa' in p.name else 'RA')
                candidate(c,a,src)
                n+=1
        else:
            from backend.research.screen_history import batch_context
            metadata=(d.get('metadata') or {}) if isinstance(d,dict) else {}
            put(c,'screen_meta:'+h,batch_context(metadata))
            rows=d if isinstance(d,list) else d.get('alpha_results',d.get('results',[d]))
            for a in rows:
                if isinstance(a,dict) and a.get('status') not in ('ERROR','FAILED','PENDING'):
                    x=a.get('details',a)
                    if isinstance(x,dict):
                        for field in ['metrics','settings','is','tags']:
                            if isinstance(x.get(field),str):x[field]=json.loads(x[field]) if x[field] else None
                    n+=ingest(c,x,src,h,batch_route=metadata.get('route'))
        c.execute("insert or replace into files values(?,?,?,?)",(src,stamp,h,n))

RECEIPTS={'platform.json','correlation.json','prod_corr.json','prod_corr_re.json',
          'first_response.json','check.json','check_re.json'}

def correlation_queries(doc):
    """Identify attempted PC/PPC requests, independently of final verification."""
    if not isinstance(doc,dict):return set()
    if 'details' in doc:
        body=(doc.get('details') or {}).get('body') or {}
        aid=body.get('id')
        if not valid(aid) or body.get('author')!=ACCOUNT:return set()
        pc,check=doc.get('correlation') or {},doc.get('check') or {}
    else:
        match=re.fullmatch(r'/alphas/([A-Za-z0-9_-]{3,80})/(correlations/prod|check)',str(doc.get('endpoint')))
        if not match:return set()
        aid,endpoint=match.groups()
        pc,check=(doc,{}) if endpoint=='correlations/prod' else ({},doc)
    kinds=set()
    if pc.get('http_status') is not None:kinds.add('pc')
    if check.get('http_status') is not None:
        for test in extract_checks(check.get('body')):
            if test.get('name')=='PROD_CORRELATION':kinds.add('pc')
            if test.get('name')=='POWER_POOL_CORRELATION':kinds.add('ppc')
    return {f'correlation_seen:{kind}:{aid}' for kind in kinds}

def check_pass(aid,route,body,check,report):
    """Capture the successful official check separately from the most recent attempt."""
    if (route not in ('RA','PPA','SA_OWN','SA_NOT_OWN') or report.get('route')!=route
            or report.get('alpha_id',aid)!=aid or body.get('id')!=aid or body.get('author')!=ACCOUNT
            or body.get('status')!='UNSUBMITTED' or body.get('dateSubmitted')
            or body.get('type')!=('SUPER' if route.startswith('SA') else 'REGULAR')
            or check.get('state')!='COMPLETE' or check.get('http_status')!=200
            or not check.get('observed_at') or not extract_checks(check.get('body'))
            or (report.get('platform') or {}).get('state')!='PASS'):
        return
    verdicts={k:(report.get(k) or {}).get('state','UNKNOWN') for k in ('platform','project','robustness')}
    grade=report.get('ra_grade') if route=='RA' else report.get('ppa_grade')
    result=dict(at=check['observed_at'],account=ACCOUNT,route=route,verdicts=verdicts,grade=grade,
                report={k:report[k] for k in ('route','alpha_id','ra_grade','ppa_grade','descriptions',
                        'platform','project','robustness') if k in report})
    if route.startswith('SA'):
        result['super_snapshot']={k:body.get(k) for k in ('id','type','author','name','selection','combo','settings')}
    else:
        code=(body.get('regular') or {}).get('code') if isinstance(body.get('regular'),dict) else body.get('regular')
        result['fp']=fingerprint(code,body.get('settings'))
    return result


def save_pass(c,i,record):
    if record:
        c.execute("""insert into kv values(?,?) on conflict(k) do update set v=excluded.v
                     where json_extract(excluded.v,'$.at')>=json_extract(kv.v,'$.at')""",
                  ('passed:'+i,js(record)))


def research_receipts(doc,path):
    """Index correlation attempts, latest findings and completed official passes separately."""
    if not isinstance(doc,dict):return
    if 'details' in doc:
        body=(doc.get('details') or {}).get('body') or {}
        i=body.get('id')
        if not valid(i) or body.get('author')!=ACCOUNT:return
        pc,check=doc.get('correlation') or {},doc.get('check') or {}
        report=read(path.with_name('decision.json'))
        route=report.get('route')
        if (report.get('alpha_id')==i and route in ('RA','PPA','SA_OWN','SA_NOT_OWN')
                and check.get('http_status')==200 and check.get('state')=='COMPLETE'
                and body.get('status')=='UNSUBMITTED' and not body.get('dateSubmitted')):
            verdicts={k:(report.get(k) or {}).get('state') for k in ('platform','project','robustness')}
            yield 'study:'+i,dict(at=check.get('observed_at'),route=route,verdicts=verdicts,
                                   path=str(path.with_name('decision.json')))
            passed=check_pass(i,route,body,check,report)
            if passed:yield 'passed:'+i,passed
    else:
        match=re.fullmatch(r'/alphas/([A-Za-z0-9_-]{3,80})/(correlations/prod|check)',str(doc.get('endpoint')))
        if not match:return
        i,endpoint=match.groups()
        pc,check=(doc,{}) if endpoint=='correlations/prod' else ({},doc)
        if path.name in ('correlation.json','check.json') and path.with_name('decision.json').is_file():
            report=read(path.with_name('decision.json'))
            if report.get('alpha_id')==i and report.get('route') in ('SA_OWN','SA_NOT_OWN'):
                body=read(path.with_name('details.json')).get('body') or {}
                if body.get('id')!=i or body.get('author')!=ACCOUNT:return
                verdicts={k:(report.get(k) or {}).get('state') for k in ('platform','project','robustness')}
                yield 'study:'+i,dict(at=report.get('observed_at'),route=report['route'],verdicts=verdicts,
                                       history=(report.get('history') or {}).get('state'))
                passed=check_pass(i,report['route'],body,check,report)
                if passed:yield 'passed:'+i,passed
    val=correlation_max(pc)
    if number(val):
        yield 'study_pc:'+i,dict(at=pc.get('observed_at'),value=val)
    if check.get('http_status')==200 and check.get('state')=='COMPLETE':
        for item in extract_checks(check.get('body')):
            kind={'PROD_CORRELATION':'pc','POWER_POOL_CORRELATION':'ppc'}.get(item.get('name'))
            if kind and item.get('result') in ('PASS','FAIL'):
                yield f'study_{kind}:'+i,dict(at=check.get('observed_at'),value=item.get('value'),result=item['result'])


def index_receipts(receipts):
    # Keep snapshots out of the submission evidence cache. Batch writes so
    # reading large historical /check files never holds the database lock.
    keys,stamps,studies=set(),[],[]
    for path,stamp in receipts:
        try:
            doc=read(path)
            keys.update(correlation_queries(doc))
            studies.extend((k,js(v)) for k,v in research_receipts(doc,path) if v.get('at'))
        except (OSError,ValueError,AttributeError,TypeError):
            logging.warning('无法读取相关性回执 %s',path)
            continue
        stamps.append((str(path),stamp))
    if stamps:
        with connect() as c:
            c.executemany("insert or ignore into kv values(?,'true')",[(key,) for key in keys])
            c.executemany("""insert into kv values(?,?) on conflict(k) do update set v=excluded.v
                          where json_extract(excluded.v,'$.at')>=json_extract(kv.v,'$.at')""",studies)
            c.executemany("insert or replace into files values(?,?,'',0)",stamps)

def scan():
    local()
    with connect() as c:
        roots=[Path(r[0]) for r in c.execute('select path from sources')]
        seen=dict(c.execute('select path,stamp from files'))
    files=set()
    receipts=[]
    for root in roots:
        db=root/'tracking/state/queue.sqlite3'
        if db.is_file():
            q=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)
            try:
                for path, in q.execute("select distinct result_path from batches where result_path is not null"):
                    f=root/path
                    if str(f) in seen or f.suffix!='.json' or '_archive' in f.parts or not f.is_file():continue
                    f=f.resolve()
                    if f.is_relative_to(root/'runs') and f.name!='summary.json': files.add(f)
            finally:q.close()
        for base in (root/'runs',root/'inbox',root/'tracking/evidence'):
            for directory,dirs,names in os.walk(base):
                dirs[:]=[n for n in dirs if n not in ('_archive','.git','node_modules','__pycache__') and not os.path.islink(os.path.join(directory,n))]
                folder=Path(directory)
                for name in names:
                    if name in RECEIPTS and base.name!='inbox':
                        f=folder/name
                        if not f.resolve().is_relative_to(base.resolve()):continue
                        st=f.stat()
                        report=f.with_name('decision.json')
                        stamp='receipt4:'+str((st.st_size,st.st_mtime_ns,
                            report.stat().st_mtime_ns if report.is_file() else None))
                        if seen.get(str(f))!=stamp:receipts.append((f,stamp))
                    elif base.name!='evidence' and (name in ('shortlist_ra.json','shortlist_ppa.json') or (folder.name.startswith('results') and name.endswith('.json')) or (base.name=='inbox' and name.endswith(('.csv','.json')))):
                        f=folder/name
                        if not f.resolve().is_relative_to(base.resolve()):continue
                        st=f.stat()
                        if seen.get(str(f))!=str((st.st_size,st.st_mtime_ns)):files.add(f)
    index_receipts(receipts)
    if not files:return
    errors=0
    for j,f in enumerate(sorted(files,key=lambda p:(p.name.startswith('shortlist'),str(p)),reverse=True)):
        if j%100==0:
            with connect() as c:put(c,'scan',[j,len(files),errors])
        try:import_file(f)
        except Exception:
            errors+=1
            logging.exception('File %s',f)
    with connect() as c:put(c,'scan',[len(files),len(files),errors])
if __name__=='__main__':
    setup()
    scan()
