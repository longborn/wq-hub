"""Pre-correlation research: mechanism representatives and native history."""
import gzip
import json
import re
from functools import lru_cache
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import fmean, pstdev
from math import sqrt

from backend.storage import storehub as store
from backend.research import analytics
from lib.diversity import daily_series
from lib.gates import number
from lib.period_profile import profile_years
from lib.superalpha import effective_history, record_rows


def batch_context(metadata):
    return {k:metadata.get(k) for k in ('family','mechanism_key','selection_set_hash','source')}


def mechanism(row, settings, context):
    """Apply optional local grouping overrides before generic normalization."""
    route, region = row['route'],row['region']
    code = row['code'].lower()
    family = (context.get('family') or '').lower()
    override=local_rule(row,context).get('group')
    if override:return override
    if route.startswith('SA'):
        selection = json.loads(row['code'])[0]
        code = selection.get('code') if isinstance(selection,dict) else selection
        return context.get('selection_set_hash') or re.sub(r'\s+','',code)
    if context.get('mechanism_key') or family:
        return context.get('mechanism_key') or family
    # Legacy exports without a batch key: normalize lookbacks, preserve transforms.
    return re.sub(r'\b\d+(?:\.\d+)?\b','#',re.sub(r'\s+','',code))


def exclusions(row, settings, context):
    if row['route']!='RA':return
    if row['region']=='EUR' and settings.get('delay')==1 and (
            str(settings.get('startDate',''))[:4]=='2014' and str(settings.get('endDate',''))[:4]=='2023'
            and row['ret']<=.037):
        return 'eur_bank_rate'
    return local_rule(row,context).get('exclude')


def local_rule(row,context):
    rules=campaign_rules()
    return rules.get('ids',{}).get(row['id'],rules.get('families',{}).get(context.get('family'),{}))


@lru_cache(maxsize=1)
def campaign_rules():
    return store.read(store.DATA/'campaign-rules.json',{})


def group_contexts(c):
    return {k[12:]:json.loads(v) for k,v in c.execute("select k,v from kv where k glob 'screen_meta:*'")}


@lru_cache(maxsize=12000)
def archive_context(archive):
    raw=json.loads(gzip.decompress(archive.read_bytes()))
    return batch_context((raw.get('metadata') or {}) if isinstance(raw,dict) else {})


def group_key(row, contexts, excluded=None):
    settings = json.loads(row['settings'])
    digest=row['digest']
    if digest not in contexts and re.fullmatch('[0-9a-f]{64}',digest or ''):
        try:
            archive=store.DATA/'objects'/digest[:2]/(digest+'.gz')
            contexts[digest]=archive_context(archive)
        except (ValueError,OSError,EOFError):
            contexts[digest]={}
    if digest and not contexts.get(digest):
        if excluded is not None:excluded['missing_context']+=1
        return None
    context = contexts.get(row['digest'],{})
    if excluded is not None:
        issue=exclusions(row,settings,context)
        if issue:
            excluded[issue]+=1
            return None
    return (row['route'],row['region'],settings['delay'],settings.get('neutralization'),
            mechanism(row,settings,context))


def representatives(c, rows, reasons=None, keys=None):
    from backend.research import ra_score
    cfg=store.policy()
    execution=cfg['execution']
    scores=ra_score.index(c,cfg,(row['id'] for row in rows if row['route']=='RA'))
    def priority(row):
        penalty=0
        if row['route'] in ('RA','PPA'):
            penalty=store.complexity(row.get('code'),execution)['operatorPenalty']
        score=scores.get(row['id'])
        if score is not None:
            return (0 if score>=ra_score.minimum(cfg) else 2,-score,-row['fit'],row['id'])
        return (1,-row['sh']+penalty/100,-row['fit'],row['id'])
    groups,excluded=defaultdict(list),Counter()
    contexts=group_contexts(c)
    blocked={r[0] for r in c.execute('select group_key from retired_groups')}
    previous={} if keys is None else dict(c.execute("""select group_key,id from screen_current
        where group_key is not null and id not in (select id from work)"""))
    timed={r[0] for r in c.execute("""select tr.id from task_result tr join task t on t.id=tr.task_id
        where json_extract(t.body,'$.acceptance.dispatch_until') is not null""")}
    leaders=[]
    for row in rows:
        key=group_key(row,contexts,excluded)
        if key is None:
            if reasons is not None:
                reasons[row['id']]=exclusions(row,json.loads(row['settings']),contexts.get(row['digest'],{})) or 'missing_context'
            continue
        deferred=row['route']=='RA' and row['id'] in timed
        if not deferred and store.js(key) in previous:
            if reasons is not None:reasons[row['id']]='same_group'
            continue
        if blocked and store.js(key) in blocked:
            if reasons is not None:reasons[row['id']]='retired_group'
            excluded['retired_group']+=1
            continue
        if deferred:
            if keys is not None:keys[row['id']]=store.js(key)
            leaders.append(dict(row,mechanism=key[-1],peers=1,defer_pairs=True))
        else:groups[key].append(row)
    for key,members in groups.items():
        top=min(members,key=priority)
        if keys is not None:
            keys[top['id']]=store.js(key)
            for member in members:
                if member!=top:reasons[member['id']]='same_group'
        leaders.append(dict(top,mechanism=key[-1],peers=len(members)))
    return sorted(leaders,key=priority),dict(excluded)


def evidence(c, aid, kind):
    row=c.execute("select state,body from evidence where id=? and kind=?",(aid,kind)).fetchone()
    if row:
        return json.loads(row['body']) if row['state']=='COMPLETE' else None
    if kind=='pnl' and store.valid(aid):
        return store.read(store.STATE/'pnl_cache'/(aid+'.json'))


def daily(pnl, start, end, book):
    values=[(r['date'][:10],r['pnl']) for r in record_rows(pnl)
            if start<=r['date'][:10]<=end]
    if not values or date.fromisoformat(values[-1][0])<date.fromisoformat(end)-timedelta(days=10):
        raise ValueError('Incomplete daily recordset')
    if any(not number(v) for _,v in values):
        raise ValueError('Incomplete PnL')
    return daily_series(dict(values=values,book_size=book,scope='IS',
                             source='native',kind='cumulative_pnl'))


def history(row, pnl, yearly, policy, audit):
    """Return only verified daily differences; preserve missing vs failed evidence."""
    settings=json.loads(row['settings'])
    start,end=settings['startDate'][:10],settings['endDate'][:10]
    years=list(range(date.fromisoformat(start).year,date.fromisoformat(end).year+1))
    annual=[r for r in record_rows(yearly) if r.get('stage')=='IS' and int(r['year']) in years]
    annual.sort(key=lambda r:int(r['year']))
    if not years or [int(r['year']) for r in annual]!=years or any(
            not number(r.get(k)) for r in annual for k in ('longCount','shortCount','returns','sharpe')):
        raise ValueError('Incomplete IS history')
    book=next((r['bookSize'] for r in annual if number(r.get('bookSize')) and r['bookSize']>0),None)
    series=daily(pnl,start,end,book)
    cfg=policy['diversity']
    if len(series)<cfg['minimum_common_samples']:
        raise ValueError('Short daily recordset')
    active=Counter(int(b[:4]) for (_,b),v in series.items() if abs(v)>1e-12)
    held={int(r['year']) for r in annual if r['longCount']+r['shortCount']>0}
    audit.update(activeYears=len(held & set(active)),years=len(years),days=sum(active.values()))
    if row['route'].startswith('SA'):
        result=effective_history(pnl,yearly,policy['superalpha']['effective_history'],end)
        if result['state']!='PASS':
            audit.update(reason='sa_history' if result['state']=='FAIL' else 'history_unknown',
                         issues=result.get('failures',[]))
            return
    elif row['route']=='PPA':
        doc=dict(yearly,body={'records':annual})
        result=profile_years(doc,'PPA',row['region'],settings['delay'],policy,'yearly-stats',row['id'])
        if result['state']!='PASS':
            audit.update(reason='ppa_profile' if result['state']=='FAIL' else 'ppa_review',
                         issues=result['hard_failures']+result['review_required'])
            return
        if not held.issubset(active):
            raise ValueError('Missing active returns')
    else:
        if len(years)<10 or len(held)<len(years):
            audit['reason']='inactive_years'
            return
        if not held.issubset(active):
            raise ValueError('Missing daily activity')
        recent_start=years[-1]-policy['project_gates']['RA']['recent_years']+1
        recent=[v for (_,b),v in series.items() if int(b[:4])>=recent_start]
        prior=[v for (_,b),v in series.items() if int(b[:4])<recent_start]
        if len(recent)<cfg['minimum_common_samples'] or not prior or not pstdev(recent):
            raise ValueError('Unavailable recent returns')
        audit['recentSharpe']=round(fmean(recent)*sqrt(252)/pstdev(recent),4)
        if sum(prior)>0 and (sum(recent)<=0 or sum(abs(v)>1e-12 for v in recent)<60):
            audit['reason']='recent_weak'
            return
    return series


def prune(series, ordered, audits, limits, cfg, basket):
    """Same-region, matched return intervals. Unknown pairs never count as independent."""
    pairs={}
    for i,j,r,n in analytics.vectorized_corrs({i:series[i] for i in ordered},series,
                                               min_days=cfg['minimum_common_samples'],digits=None):
        if 1-n/(len(series[i])+len(series[j])-n) <= cfg['maximum_missing_rate']:
            pairs[i,j]=pairs[j,i]=abs(r)
    kept=[]
    for aid in ordered:
        audit=audits[aid]
        maximum=0
        unknown=False
        for other in basket+kept:
            if other==aid:continue
            value=pairs.get((aid,other))
            if value is None:
                unknown=True
                continue
            maximum=max(maximum,value)
            threshold=min(limits[aid],limits.get(other,1))
            if value>=threshold:
                audit.update(reason='correlated',against=other,correlation=value,limit=threshold)
                break
        else:
            if unknown:
                audit['reason']='overlap_unknown'
            else:
                audit.update(reason='passed',compared=len(set(basket+kept)-{aid}),maxAbs=maximum)
                kept.append(aid)
    return kept


def select(c, rows, policy, reasons=None, keys=None):
    discarded={i for i, in c.execute("""select o.id from pc_outcome o join alpha a using(id)
                                        where o.discarded and o.route=a.route""")}
    rows=[row for row in rows if row['id'] not in discarded]
    leaders,excluded=representatives(c,rows,reasons,keys)
    audits,by_region,limits={},defaultdict(list),{}
    for row in leaders:
        i,route=row['id'],row['route']
        by_region[row['region']].append(row)
        limits[i]=policy['project_gates']['PPA' if route=='PPA' else 'RA']['mutual_abs_correlation_lt']
        audits[i]=dict(route=route,region=row['region'],mechanism=row['mechanism'],peers=row['peers'])
    selected=[]
    for region,group in by_region.items():
        series,order={},[]
        for row in group:
            i=row['id']
            audit=audits[i]
            try:
                pnl,yearly=evidence(c,i,'pnl'),evidence(c,i,'yearly')
                missing=[k for k,v in [('pnl',pnl),('yearly',yearly)] if not v]
                if missing:
                    audit.update(reason='missing_records',missing=missing)
                    continue
                daily_returns=history(row,pnl,yearly,policy,audit)
                if daily_returns and row.get('defer_pairs'):
                    audit.update(reason='passed',pairs='recommendations')
                    selected.append((i,i,1,'SCREEN'))
                elif daily_returns:
                    series[i]=daily_returns
                    order.append(i)
            except (TypeError,KeyError,IndexError,ValueError,AttributeError,OSError) as exc:
                audit.update(reason='history_unknown',error=str(exc)[:120])
        basket=[]
        references=set(i for i, in c.execute('select id from basket'))
        if keys is not None:
            references.update(i for i, in c.execute("""select id from screen_audit
                where reason='passed' and id not in (select id from work)"""))
        references.difference_update(discarded)
        missing_refs=[]
        for i,settings,route in c.execute("""select id,settings,route from alpha
                where id in (select value from json_each(?)) and region=? and submitted is null
                and coalesce(stage,'') not in ('PARKED','RETIRED') order by id""",(store.js(sorted(references)),region)):
            if i not in limits:
                limits[i]=policy['project_gates']['PPA' if route=='PPA' else 'RA']['mutual_abs_correlation_lt']
            basket.append(i)
            if i not in series:
                try:
                    st=json.loads(settings)
                    pnl=evidence(c,i,'pnl')
                    if not pnl:missing_refs.append(i)
                    series[i]=daily(pnl,st['startDate'],st['endDate'],20000000)
                except (TypeError,KeyError,IndexError,ValueError,AttributeError,OSError):
                    pass  # Missing basket overlaps are explicitly held for review by prune().
        for i in prune(series,order,audits,limits,policy['diversity'],basket):
            selected.append((i,i,audits[i]['peers'],'SCREEN'))
        if missing_refs:
            for i in order:
                if audits[i]['reason']=='overlap_unknown':
                    audits[i]['missingRefs']=missing_refs
    counts=Counter(x['reason'] for x in audits.values())
    pending=sum(counts[k] for k in ('missing_records','history_unknown','ppa_review','overlap_unknown'))
    stats=dict(metrics=len(rows),risk=excluded,families=len(leaders),screened=len(selected),
               pending=pending,reasons=dict(counts),routes=dict(Counter(audits[i]['route'] for i,_,_,_ in selected)))
    return selected,audits,stats
