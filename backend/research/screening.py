"""Local evidence for screening all backtests, independent of ledger membership."""
import gzip
import json
import logging
import re
from collections import Counter, defaultdict
from functools import lru_cache

from backend.storage import storehub as store
from backend.research import research_status
from backend.research import screen_history
from backend.research import screen_delta
from lib.candidates import load_active_ppa_themes, ppa_matches_active_theme
from lib.classification import classify_alpha, ra_period_test
from lib.gates import extract_checks, number
from lib.hygiene import inspect_hygiene
from lib.selection import research_tier
from lib.standards import ra_drawdown_item
from lib.superalpha import sa_route


def setup(c):
    c.execute("create table if not exists retired_groups(group_key text primary key,at text)")
    c.execute("""create table if not exists pc_outcome(
        id text primary key,route text,pc real,at text,grade text,vf text,discarded integer)""")
    c.execute("""create table if not exists screen_result(
        id text primary key, representative text, peers integer, phase text)""")
    c.execute("""create table if not exists screen_audit(
        id text primary key, reason text, body text)""")
    c.execute("""create table if not exists screen_snapshot(
        id text primary key, digest text, body text)""")


    screen_delta.setup(c)

def snapshot(doc, batch_route=None):
    """Retain pre-check evidence discarded by the general purpose alpha index."""
    if not isinstance(doc,dict) or doc.get('author') not in (None,store.ACCOUNT):
        return
    m=doc.get('is') or doc.get('metrics') or {}
    if not isinstance(m,dict) or not number(m.get('sharpe')) or m['sharpe']<1:
        return
    checks=extract_checks(doc) or m.get('checks') or []
    if not checks or not isinstance(checks,list):return
    facts={key:doc.get(key) for key in ('type','classifications','status','dateSubmitted')}
    facts.update(route=doc.get('route') or batch_route,
                 checks=[{k:t[k] for k in ('name','result','value','limit') if k in t}
                         for t in checks if isinstance(t,dict) and isinstance(t.get('name'),str)],
                 margin=m.get('margin'),margin_bp=m.get('margin_bp'),
                 sharpe=m.get('sharpe'),fitness=m.get('fitness'),turnover=m.get('turnover'))
    return facts


def backfill():
    """Read each archived batch once. Only the minimum common Sharpe floor
    is applied before reopening source objects. Never hold a write lock for IO.
    """
    with store.connect() as c:
        setup(c)
        targets=defaultdict(set)
        for i,h in c.execute("""select a.id,o.digest from alpha a join origins o using(id)
                where a.sh>=1 and a.submitted is null and o.digest!=''
                and not exists(select 1 from screen_snapshot x where x.id=a.id)"""):
            if re.fullmatch('[0-9a-f]{64}',h):targets[h].add(i)
    found={}
    for n,(h,wanted) in enumerate(targets.items(),1):
        path=store.DATA/'objects'/h[:2]/(h+'.gz')
        try:
            raw=json.loads(gzip.decompress(path.read_bytes()))
            meta=raw.get('metadata') or {} if isinstance(raw,dict) else {}
            items=raw if isinstance(raw,list) else raw.get('alpha_results',raw.get('results',[raw]))
            for item in items:
                if not isinstance(item,dict):continue
                doc=item.get('details',item)
                if not isinstance(doc,dict):continue
                i=doc.get('id') or doc.get('alpha_id') or item.get('alpha_id')
                if i not in wanted:continue
                data=snapshot(doc,meta.get('route'))
                if data and (i not in found or data.get('route') and not found[i][2]):
                    found[i]=(h,store.js(data),data.get('route'))
        except (OSError,ValueError,AttributeError,TypeError):
            logging.warning('无法读取回测快照 %s',h)
        if n%2000==0:logging.info('筛选快照 %d/%d',n,len(targets))
    with store.connect() as c:
        c.executemany('insert or ignore into screen_snapshot values(?,?,?)',
                      [(i,h,body) for i,(h,body,_) in found.items()])
    return len(found)


@lru_cache(maxsize=20000)
def fields(code):
    return tuple(inspect_hygiene(code)['data_fields'])


def route_for(row, raw, settings):
    route = row['route']
    if route in (None, 'UNCLASSIFIED', 'SA'):
        route = raw.get('route')
    if raw.get('type') == 'SUPER' or str(route).startswith('SA'):
        pair = research_status._json(row['code'], [])
        if len(pair) != 2:
            return
        resolved = sa_route(dict(selection=pair[0], settings=settings),
                            [t for t in raw['checks'] if t.get('result') != 'PENDING'])
        if resolved and route in (None, 'SA', resolved):
            return resolved
        return
    if route in ('RA','PPA'):
        return route
    classification = classify_alpha(raw)
    if classification['state'] == 'PASS':
        return 'RA'
    if classification['power_pool']:
        return 'PPA'


def precheck(row, raw, settings, cfg, themes, meta):
    """Apply the source project's VALIDATE rules plus the FULL batch gates."""
    route = row['route']
    if settings.get('simulationMode') != 'FULL' or settings.get('delay') not in (0,1) or not row['region']:
        return 'settings'
    if raw.get('dateSubmitted') or raw.get('status') not in (None,'UNSUBMITTED','COMPLETE'):
        return 'status'
    if not row['code'] or any(raw.get(k) != row[v] for k,v in
                              [('sharpe','sh'),('fitness','fit'),('turnover','turn')]):
        return 'inconsistent'
    if route in ('RA','PPA') and store.complexity(row['code'],cfg['execution'])['operatorBlocked']:
        return 'genius_operators'
    problems = research_status.metric_failures(row, cfg)
    if problems:
        return problems[0]
    checks = raw['checks']
    required = {'LOW_TURNOVER','HIGH_TURNOVER','LOW_SUB_UNIVERSE_SHARPE'}
    if route != 'PPA':
        required.update(('LOW_SHARPE','LOW_FITNESS','CONCENTRATED_WEIGHT'))
    if route.startswith('SA'):
        if not number(settings.get('selectionLimit')):
            return 'selectionLimit'
        required.add('IS_LADDER_SHARPE')
    if route == 'PPA':
        required.update(t['name'] for t in checks if t['name'].startswith('LOW_ROBUST_UNIVERSE'))
    if any([t.get('result') for t in checks if t['name']==name] != ['PASS'] for name in required):
        return 'native'
    if route == 'RA':
        if ra_period_test(classify_alpha(raw), checks)['state'] != 'PASS':
            return 'period'
        if ra_drawdown_item(dict(drawdown=row['dd'],returns=row['ret']),
                            meta.get('review') or {},row['id'],cfg)['state'] != 'PASS':
            return 'drawdown'
    if route == 'PPA':
        theme = ppa_matches_active_theme(settings, themes) if themes else None
        if not theme or theme.get('underutilized_fields_required') and (
                'DATA_USAGE:UNDERUTILIZED' not in classify_alpha(raw)['classification_ids']):
            return 'theme'
        code = row['code']
        # PPA platform eligibility has a separate occurrence limit.
        ops = len(store.operator_calls(code))
        if ops is None or ops > 8 or not 1 <= len(fields(code)) <= 3:
            return 'structure'
    metrics = dict(raw)
    if not number(metrics.get('margin')) and number(raw.get('margin_bp')):
        metrics['margin'] = raw['margin_bp'] / 10000
    # Delay/region and SA-specific floors are enforced by metric_failures above.
    tier, _ = research_tier(metrics, settings, route, cfg, 0, 0)
    if tier != 'VALIDATE':
        return tier


def evaluate(c,reasons,keys):
    cfg = store.policy()
    themes = load_active_ppa_themes(store.SOURCE)
    counts = Counter()
    pending = []
    auto_ids = {k[8:] for k, in c.execute("select k from kv where k glob 'auto_pc:*'")}
    updates, results = [], []
    total, submitted = c.execute("select count(*),count(submitted) from alpha").fetchone()
    seen = {r[0] for r in c.execute("select k from kv where k glob 'correlation_seen:*'")}
    studies = {k:json.loads(v) for k,v in c.execute("select k,v from kv where k glob 'study*'")}
    passed = {k[7:]:json.loads(v)['route'] for k,v in c.execute(
        "select k,v from kv where k glob 'passed:*' and json_extract(v,'$.route') is not null")}
    queried = {(i,k) for i,k in c.execute("""select id,kind from evidence where kind in ('check','pc')
        union select id,kind from history where kind in ('check','pc')
        union select id,kind from jobs where kind in ('check','pc')""")}
    flagged = {i for i, in c.execute("select id from personal where flag in ('待优化','暂搁','待复查')")}
    for r in c.execute("""select a.id,a.code,a.route,a.settings,a.region,a.sh,a.fit,a.turn,
               a.dd,a.ret,a.stage,a.meta,x.body,x.digest,d.v,pc.val
        from alpha a left join screen_snapshot x using(id)
        left join kv d on d.k='decision:'||a.id
        left join evidence pc on pc.id=a.id and pc.kind='pc' and pc.state='COMPLETE'
        where a.submitted is null and coalesce(a.stage,'') not in ('SUBMITTED','PARKED','RETIRED')
        and a.id in (select id from work) and (a.sh>=1 or a.meta is not null)"""):
        row = dict(r)
        aid = row['id']
        # A queried leader still participates in its original mechanism and
        # correlation comparisons. Don't automatically promote its runner-up.
        if aid in auto_ids and row['body'] and row['code']:
            pending.append(row)
        meta = json.loads(row['meta'] or '{}')
        decision = json.loads(row['v'] or '{}')
        study = studies.get('study:'+aid,{})
        if study.get('route') != row['route'] and row['route'] not in ('UNCLASSIFIED','SA'):
            study = {}
        # A shortlist may contain an asserted status without an actual decision.
        prior = study
        if meta.get('evidence_path') and (meta.get('observed_at') or '') > (study.get('at') or ''):
            prior = meta
        verdict = (decision.get('verdicts') or prior.get('verdicts') or {}).get('platform')
        if study and row['route'] in ('UNCLASSIFIED','SA'):
            row['route'] = study['route']
            updates.append((row['route'],aid))
        if (verdict == 'PASS' or passed.get(aid)==row['route']) and row['route'] in ('RA','PPA','SA_OWN','SA_NOT_OWN'):
            results.append((aid,aid,1,'PLATFORM'))
            continue
        if not row['body']:
            reasons[aid]='failed_or_incomplete'; counts['failed_or_incomplete'] += 1
            continue
        raw = json.loads(row['body'])
        settings = json.loads(row['settings'] or '{}')
        route = route_for(row,raw,settings)
        if not route:
            reasons[aid]='route'; counts['route'] += 1
            continue
        if route != row['route']:
            updates.append((route,aid))
            row['route'] = route
        reason = precheck(row,raw,settings,cfg,themes,meta)
        if reason:
            reasons[aid]=reason; counts[reason] += 1
            continue
        kind = 'ppc' if route == 'PPA' else 'pc'
        if route.startswith('SA') and study.get('history') == 'FAIL':
            reasons[aid]='history'; counts['history'] += 1
            continue
        receipt = studies.get('study_'+kind+':'+aid,{})
        value = store.get(c,'ppaPPC:'+aid,{}).get('value',decision.get(kind)) if route=='PPA' else decision.get(kind)
        if value is None and kind == 'pc':
            value = row['val']
        if value is None:
            value = (meta.get('metrics') or {}).get('ppc' if kind == 'ppc' else 'prod_corr')
        if value is None:
            if receipt.get('result') == 'FAIL':
                reasons[aid]='correlation'; counts['correlation'] += 1
                continue
            value = receipt.get('value')
        if number(value):
            if route.startswith('SA'):
                limit = cfg['superalpha'][route[3:].lower()]['prod_correlation_lt']
            elif route == 'PPA':
                limit = cfg['project_gates']['PPA']['power_pool_correlation_lt']
            else:
                limit = cfg['project_gates']['RA']['prod_correlation_lt']
            if value < limit:
                results.append((aid,aid,1,'CORRELATED'))
            else:
                reasons[aid]='correlation'; counts['correlation'] += 1
            continue
        if ((aid,'check') in queried or (kind=='pc' and (aid,'pc') in queried)
                or f'correlation_seen:{kind}:{aid}' in seen or meta.get('evidence_path') or study):
            reasons[aid]='queried_unresolved'; counts['queried_unresolved'] += 1
            continue
        if aid in flagged or row['stage'] not in ('',None,'ACTIVE','ALTERNATIVE','SHORTLIST','COARSE_SCREEN'):
            reasons[aid]='deferred'; counts['deferred'] += 1
            continue
        if aid not in auto_ids:
            pending.append({k:row[k] for k in ('id','route','region','code','settings','digest','sh','fit','ret')})
    selected,audits,stats = screen_history.select(c,pending,cfg,reasons,keys)
    # Keep an eligible PPA representative while its independent PPC is in flight.
    waiting_ppc={r[0] for r in c.execute("select id from jobs join alpha using(id) where route='PPA' and kind='check' and state='QUEUED'")}
    evaluated={entry[0] for entry in results}
    for entry in selected:
        if entry[0] not in auto_ids or (entry[0] in waiting_ppc and entry[0] not in evaluated):
            results.append(entry)
    stats['queried']=sum(entry[0] in auto_ids for entry in selected)
    stats.update(total=total,submitted=submitted,included=len(results),excluded=dict(counts))
    return stats,updates,results,audits


def rebuild(*, fetch=False, full=True, ids=None):
    targets=None if ids is None else tuple(ids)
    return store.retry_local(lambda attempt:_rebuild(fetch,full,targets,attempt))


def _rebuild(fetch,full,ids,attempt):
    with store.connect() as c:
        migrate = not store.get(c,'screenBackfillV1')
    if migrate:
        backfill()
    with store.connect() as c:
        # Keep the first evaluation optimistic; a stale WAL snapshot must be
        # recomputed from a new transaction, not retried at the DELETE.
        if attempt:c.execute('begin immediate')
        if ids is not None:
            c.execute('create temp table work(id text primary key)')
            c.execute("""insert into work select id from alpha where id in (select value from json_each(?))
                and submitted is null and coalesce(stage,'') not in ('RETIRED','SUBMITTED','PARKED')""",(store.js(list(ids)),))
            n=c.execute('select count(*) from work').fetchone()[0]
            full=False
            mode='targeted'
        else:
            cursor,n=screen_delta.prepare(c,full)
            mode='manual' if full else 'incremental'
        if n or full:
            reasons,keys={},{}
            stats,updates,results,audits=evaluate(c,reasons,keys)
            at=store.now()
            c.executemany("""update alpha set route=? where id=?
                and (route is null or route in ('UNCLASSIFIED','SA'))""",updates)
            c.execute('delete from screen_result where id in (select id from work)')
            c.executemany('insert into screen_result values(?,?,?,?)',results)
            c.execute('delete from screen_audit where id in (select id from work)')
            c.executemany('insert into screen_audit values(?,?,?)',
                          [(i,a['reason'],store.js(a)) for i,a in audits.items()])
            from backend.platform.verification import route_pc
            for i, in c.execute("""select id from work where id in (select id from screen_result
                    union select id from pc_outcome union select id from evidence where kind in ('pc','check')
                    union select substr(k,10) from kv where k glob 'study_pc:*'
                    union select substr(k,8) from kv where k glob 'passed:*')"""):
                route_pc(c,i)
            screen_delta.save(c,mode,at,reasons,results,audits,keys)
            screen_delta.totals(c,stats)
            stats.update(lastAt=at,mode=mode,processed=n)
            store.put(c,'screenStats',stats)
            if ids is None:store.put(c,'screenCursor',cursor)
            store.event(c,'粗筛',mode,dict(processed=n,cursor=store.get(c,'screenCursor','')))
        else:
            stats=store.get(c,'screenStats',{})
        if fetch and store.os.environ.get('WQ_OFFLINE')!='1':
            from backend.platform.verification import enqueue
            for ref, in c.execute("""select distinct m.value from screen_audit s,
                    json_each(s.body,'$.missingRefs') m join alpha a on a.id=m.value
                    where s.reason='overlap_unknown' and a.submitted is null
                    and coalesce(a.stage,'') not in ('RETIRED','SUBMITTED','PARKED')
                    and not exists(select 1 from jobs j where j.id=m.value and j.kind='pnl')
                    and not exists(select 1 from evidence e where e.id=m.value and e.kind='pnl' and e.state='COMPLETE')"""):
                enqueue(c,ref,priority=1,kinds=['pnl'])
            for aid,body in c.execute("""select s.id,s.body from screen_audit s join alpha a using(id)
                    where reason='missing_records' and a.submitted is null
                    and coalesce(a.stage,'') not in ('PARKED','RETIRED','SUBMITTED')"""):
                audit=json.loads(body)
                needed=[k for k in audit.get('missing',[]) if not c.execute(
                    'select 1 from jobs where id=? and kind=?',(aid,k)).fetchone()]
                if needed:
                    enqueue(c,aid,priority=1,kinds=needed)
        if migrate:store.put(c,'screenBackfillV1',True)
    return stats
