"""Local daily shortlist. Nothing here prepares, confirms or submits an Alpha."""
import json
import logging
import math
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.platform import account_sync as account
from backend.research import ra_score
from backend.research import analytics
from backend.research import coverage_hub as coverage
from backend.storage.storehub import complexity
from backend.platform import operator_ui
from backend.platform import verification as verify
from backend.storage.storehub import STATE, connect, get, ingest, now, put, read, valid

BEIJING = ZoneInfo('Asia/Shanghai')
REG, SUPER, NON_SELF = 'REGULAR_SUBMISSION', 'SUPER_SUBMISSION', 'NON_SELF_SUPER_ALPHA'
REFRESH = threading.Lock()
_plan_lock = threading.Lock()
_cached = None


def cached_plan(returns,yearly):
    """Serialize misses and read the key and plan from the same SQLite snapshot."""
    from backend.storage import storehub as store
    from backend.tasks import work_queue
    global _cached
    with _plan_lock, connect() as c:
        c.execute('begin')
        day=account.platform_day()
        review=set(verify.platform_candidates(c,review=True))
        basket={x[0] for x in c.execute('select id from basket')}
        ids=review | set(verify.platform_candidates(c)) | basket
        encoded=store.js(sorted(ids))
        estimates=[]
        inputs=[str(store.DB),day,sorted(review),sorted(basket),quotas(c,day,estimates),estimates,
                read(STATE/'genius/strategy.json').get('priorities'),
                [get(c,k) for k in ('inventory','geniusLive','poolAt','poolChange','syncError',
                                   'recommendSync','recommendSkip:'+day,'limits')]]
        for sql in (
            """select a.id,a.fp,a.sh,a.fit,a.turn,a.dd,a.ret,a.grade,a.mult,a.mult_info,a.stage,a.route,a.region,
               p.flag,d.v,b.v from alpha a left join personal p using(id)
               left join kv d on d.k='decision:'||a.id left join kv b on b.k='passed:'||a.id
               where a.id in (select value from json_each(?)) order by a.id""",
            "select id,kind,state,at,val from evidence where id in (select value from json_each(?)) order by id,kind",
            "select * from pc_outcome where id in (select value from json_each(?)) order by id",
            "select id,kind from jobs where state='QUEUED' and id in (select value from json_each(?)) order by id,kind"):
            inputs.append([tuple(r) for r in c.execute(sql,(encoded,))])
        if operator_ui._has_intents(c):
            inputs.append([tuple(r) for r in c.execute("select id,state,reason from intents where state='UNCERTAIN' order by ref")])
        key=store.sha(store.js(inputs).encode())
        if not _cached or _cached[0]!=key or time.monotonic()-_cached[1]>=300:
            with work_queue.screening('今日推荐 · 候选评分与组合筛选'):
                plan=build(c,returns,yearly,(review,basket,ids))
            _cached=(key,time.monotonic(),plan)
        return dict(_cached[2],running=REFRESH.locked())
REFRESH_HOUR = 22
MIN_SCORE = 40
PAIR_LIMIT = .7


def due_day(instant):
    local = instant.astimezone(BEIJING)
    return local.date().isoformat() if local.hour >= REFRESH_HOUR else None


def reconcile_candidates():
    # Capture before syncing: the ACTIVE import can itself remove candidates.
    with connect() as c:
        ids = set(verify.platform_candidates(c)) | set(verify.platform_candidates(c, review=True))
        ids.update(r[0] for r in c.execute('select id from basket'))
    verify.refresh_pool()
    account.daily_account()
    with connect() as c:
        submitted = {r[0] for r in c.execute('select id from alpha where submitted is not null')}
        c.execute('delete from basket where id in (select id from alpha where submitted is not null)')
    pending = []
    for aid in sorted(ids - submitted):
        if not valid(aid):
            pending.append(aid)
            continue
        try:
            doc = operator_ui.current(aid)
        except Exception as exc:
            if getattr(getattr(exc, 'response', None), 'status_code', None) != 404:
                raise
            pending.append(aid)
            continue
        if doc.get('dateSubmitted'):
            with connect() as c:
                ingest(c, doc, 'BRAIN · 推荐提交状态核对', asset=doc.get('status') == 'ACTIVE')
                c.execute('delete from basket where id=?', (aid,))
                put(c, 'poolChange', now())
            submitted.add(aid)
        elif doc.get('status') != 'UNSUBMITTED':
            pending.append(aid)
    return dict(checked=len(ids), submitted=sorted(ids & submitted), pending=pending)


def refresh(build, manual=False):
    if os.getenv('WQ_OFFLINE') == '1' or not REFRESH.acquire(False):
        return False
    try:
        day = due_day(datetime.now(timezone.utc))
        with connect() as c:
            last = get(c, 'recommendSync', {})
            if not manual and (not day or (last.get('scheduled') == day and last.get('hour') == REFRESH_HOUR) or
                               verify.cooldown_until(c,'/users/self/alphas') > time.time() or
                               (last.get('error') and verify.fresh(last['at'], .25))):
                return False
        try:
            audit = reconcile_candidates()
            account.refresh_genius()
            coverage.rebuild()
            # Planning never probes candidate /check endpoints just to read limits.
            stamp = dict(at=now(), scheduled=day or last.get('scheduled'), day=account.platform_day(),
                         hour=REFRESH_HOUR if day else last.get('hour'), audit=audit)
            with connect() as c:
                put(c, 'recommendSync', stamp)
            plan = build()
            with connect() as c:
                put(c, 'recommendSnapshot:' + plan['day'], {k: plan[k] for k in ('at','day','strategy','weights','main','quotas')})
            return True
        except Exception as ex:
            logging.exception('daily recommendations')
            with connect() as c:
                put(c, 'recommendSync', dict(last, at=now(), error=type(ex).__name__))
            return False
    finally:
        REFRESH.release()


def worker(build):
    while os.getenv('WQ_OFFLINE') != '1':
        try:
            refresh(build)
        except Exception:
            logging.exception('recommendation scheduler')
        local = datetime.now(BEIJING)
        target = local.replace(hour=REFRESH_HOUR, minute=0, second=0, microsecond=0)
        time.sleep(min(60, (target-local).total_seconds()) if local < target else 60)


def number(v):
    return type(v) in (float, int) and math.isfinite(v)


def unit(v):
    return min(1, max(0, v))


def context(c, day):
    today = date.fromisoformat(day)
    end_month = (today.month-1)//3*3 + 3
    days = (date(today.year + (end_month == 12), end_month % 12 + 1, 1) - today).days
    live = get(c, 'geniusLive', {})
    current = bool(live.get('at') and verify.fresh(live['at'], 24) and
                   account.parse(live['at']).astimezone(account.NY).date() == today)
    strategy = read(STATE/'genius/strategy.json')
    # Don't substitute old strategy values for missing current metrics.
    data = analytics.genius_overview(live if current else {}, {'priorities':strategy.get('priorities', {})})
    metrics = {m['key']:m for m in data['cards']}
    count = metrics['alphaCount']['value']
    pace = round(max(0,120-count)/days, 2) if number(count) else None
    perf = data['extras'].get('combinedAlphaPerformance')
    gaps = []
    for key in ('fieldCount','operatorCount','fieldAvg','operatorAvg'):
        metric = metrics[key]
        if number(metric['gap']) and metric['gap'] > 0:
            gaps.append(metric['label'])
    inv = get(c, 'inventory', {})
    known = bool(inv.get('complete') and inv.get('quarter') == coverage._quarter_bounds()[0]
                 and inv.get('observed_at') == get(c, 'poolAt') and get(c,'poolAt')
                 and get(c,'poolAt') >= get(c, 'poolChange','') and verify.fresh(get(c,'poolAt'), 168))
    if number(perf) and perf < 1:
        mode, weights = '保护组合绩效', [49,36,8,7]
    elif gaps and known:
        mode, weights = '补充字段与算子', [36,25,29,10]
    elif pace and pace >= 1:
        mode, weights = '追赶季度进度', [43,27,15,15]
    else:
        mode, weights = '质量与独立性优先', [44,31,13,12]
    if not known:
        weights[0] += weights[2]
        weights[2] = 0
    return dict(strategy=mode, weights=weights, days=days, count=count, pace=pace, performance=perf,
                gaps=gaps, coverage=known, level=data['level'], current=current), inv, metrics


def quotas(c, day, estimates=None):
    limits = get(c, 'limits', {})
    sync = get(c, 'recommendSync', {})
    result = {}
    for k in (REG, SUPER, NON_SELF):
        q = limits.get(k) or {}
        if (q.get('day') != day or not q.get('at') or not verify.fresh(q['at'], .5)
                or (k in sync.get('missing', []) and q['at'] <= sync['quotaAttempt'])
                or q['at'] <= get(c, 'poolChange','') or not number(q.get('remaining'))):
            result[k] = None
        else:
            result[k] = max(0,int(q['remaining'])) if q.get('result') == 'PASS' else 0
    # Planning only. Never write estimated availability to the submission ledger.
    daily=get(c,'daily',{})
    if (estimates is not None and daily.get('day')==day and verify.fresh(daily.get('at'),1/60)
            and not get(c,'statusPoll',{}).get('errors',{}).get('submitted')):
        for k,field in [(REG,'regular'),(SUPER,'super')]:
            q=limits.get(k) or {}
            if result[k] is not None or not number(q.get('limit')) or not number(daily.get(field)):continue
            if k in sync.get('missing',[]) or (q.get('day')==day and q.get('result')=='FAIL'):continue
            result[k]=max(0,int(q['limit']-daily[field]))
            estimates.append(k)
    return result


def score(c, row, rd, decision, info, metrics, yearly):
    route, aid = row['route'], row['id']
    sa = route in verify.SA_ROUTES
    sh, fit = row['sh'], row['fit']
    corr = decision.get('ppc' if route == 'PPA' else 'pc')
    if route=='PPA':corr=(rd.get('localSignal') or {}).get('ppc',corr)
    grade = rd['grade'] or decision.get('grade') or row['grade']
    verdicts = rd['verdicts']
    priority = all(verdicts.get(k) == 'PASS' for k in ('platform','project','robustness'))
    warnings = [f"{w['name']}：{w['message']}" for w in rd['warnings']]
    if not grade:
        warnings.append('暂无原始评级')
    quality = .28*unit((sh or 0)/2.5) + .22*unit((fit or 0)/1.8)
    quality += .16*(verdicts.get('robustness')=='PASS') + .12*(verdicts.get('project')=='PASS')
    quality += {'S':.08,'A':.06,'B':.04}.get(grade,0)
    years = [r['sharpe'] for r in (yearly(c,aid) or {}).get('rows',[]) if number(r.get('sharpe'))]
    if years:
        quality += .07*sum(s>0 for s in years)/len(years)
    unhealthy = next((w for w in rd['alerts'] if w['code']=='PNL_HEALTH'), None)
    if unhealthy:
        warnings.append(unhealthy['message'])
    elif c.execute("select 1 from evidence where id=? and kind='pnl' and state='COMPLETE'",(aid,)).fetchone():
        quality += .07
    independence = unit((.75-abs(corr))/.55) if number(corr) else 0
    if not number(corr):
        warnings.append('无相关性数值，不计独立性分')
    fields, ops = set(), set()
    if info['coverage'] and not sa:
        fields, ops = coverage.features(row['code'])
    # Reward lower per-alpha complexity, independently of new coverage.
    simpler = sum(number(metrics[k]['value']) and 0 < n < metrics[k]['value'] for k,n in
                  [('fieldAvg',len(fields)), ('operatorAvg',len(ops))])
    # Use the same total as Alpha Center. Never add a second bonus for tower progress.
    mult = row['mult'] if not sa and number(row['mult']) and row['mult'] > 0 else None
    source = (json.loads(row['mult_info'] or '{}') or {}).get('source') if mult else None
    weights = [60,40,0,0] if sa else info['weights']
    bonus = unit(((mult or 1)-1)/2)
    parts = [round(quality*weights[0],1),round(independence*weights[1],1),0,round(bonus*weights[3],1)]
    if route == 'SA_NOT_OWN':
        remaining = info['quotas'][NON_SELF]
        if remaining is not None and remaining < info['days']:
            parts[0] = max(0,parts[0]-4)
            warnings.append('非自有季度额度稀缺，保留 4 分机会成本')
    if route=='PPA':
        profile = complexity(row['code'],verify.cfg['execution'])
        penalty = profile['operatorPenalty']
        if penalty:
            parts[0] = round(parts[0]-penalty,1)
            warnings.append(f"Genius {profile['ops']} 种算子，复杂度扣 {penalty} 分")
    if rd['pure_ppa']:
        warnings.append('纯 PPA 放在最后，请另核当月余额及活动资格')
    return dict(id=aid,route=route,region=row['region'],grade=grade,sh=sh,fit=fit,corr=corr,
                parts=parts,priority=priority,verdicts=verdicts,warnings=warnings,pure=rd['pure_ppa'],
                mult=mult,multSource=source,fields=fields,ops=ops,simpler=simpler,fp=row['fp'],sa=sa)


def marginal(item, used, weight):
    fs, ops = item['fields']-used[0], item['ops']-used[1]
    parts = item['parts'].copy()
    if item.get('raScore') is not None:
        return dict(item, score=item['raScore'], newFields=len(fs), newOps=len(ops))
    if not item['sa']:
        parts[2] = round(weight*(.5*unit(len(fs)/3)+.3*unit(len(ops)/2)+.1*item['simpler']),1)
    return dict(item, parts=parts, score=round(sum(parts),1), newFields=len(fs), newOps=len(ops))


def rank(item):
    return (-item['priority'], -item['score'], item['id'])


def allocate(items, quotas, used, weight, pairs, basket):
    """Bounded beam search: a high solo score can lose to two compatible signals."""
    limits = {k:v or 0 for k,v in quotas.items()}
    for b in basket:
        for key in b['cost']:
            limits[key] -= 1
    def reason(x, chosen, left):
        if any(left[k] <= 0 for k in x['cost']):return '额度已分配'
        if x['score'] < MIN_SCORE:return '未达主推荐参考分'
        for y in basket + chosen:
            if x['pure'] and y['pure']:return '已有纯 PPA'
            if x['fp'] and x['fp'] == y['fp']:return '与 '+y['id']+' 表达式及设置重复'
            if x.get('family') and x['family']==y.get('family'):return '与 '+y['id']+' 同族，择优推荐'
            pair = pairs.get(frozenset((x['id'],y['id'])))
            if pair is None:return '与 '+y['id']+' 缺少可比 PnL'
            if pair >= PAIR_LIMIT:return f"与 {y['id']} 互相关 |ρ|={pair:.2f}"
        return ''
    beam = [(0, [], limits, used)]
    for _ in range(min(50-len(basket), max(0,limits[REG])+max(0,limits[SUPER]),len(items))):
        paths = {}
        for total, chosen, left, seen in beam:
            ids = {x['id'] for x in chosen}
            paths[frozenset(ids)] = (total,chosen,left,seen)
            for x in items:
                if x['id'] in ids:continue
                m = marginal(x,seen,weight)
                if reason(m,chosen,left):continue
                key = frozenset(ids | {x['id']})
                value = total+m['score']+60*m['priority']
                if key in paths and paths[key][0]>=value:continue
                remain = left.copy()
                for k in x['cost']:remain[k] -= 1
                paths[key] = (value,chosen+[m],remain,(seen[0]|m['fields'],seen[1]|m['ops']))
        next_beam = sorted(paths.values(),key=lambda p:-p[0])[:8]
        if next_beam[0][0] == beam[0][0] and len(next_beam[0][1]) == len(beam[0][1]):break
        beam = next_beam
    _, chosen, left, _ = beam[0]
    main, alternatives = [], []
    for x in sorted(chosen, key=lambda x:(x['pure'],rank(x))):
        final = marginal(x,used,weight)
        if final['score'] < MIN_SCORE:
            for k in x['cost']:left[k] += 1
            continue
        main.append(final)
        used = used[0]|x['fields'], used[1]|x['ops']
    selected = {x['id'] for x in main}
    for x in items:
        if x['id'] not in selected:
            alternatives.append(dict(x,reason=reason(x,main,left) or '组合备选'))
    return main, alternatives


def build(c, returns, yearly, pools=None):
    day = account.platform_day()
    info, inv, metrics = context(c,day)
    estimates=[]
    info.update(day=day, at=now(), quotas=quotas(c,day,estimates), estimates=estimates, sync=get(c,'recommendSync',{}), running=REFRESH.locked())
    skipped = set(get(c, 'recommendSkip:'+day, []))
    pending = set(info['sync'].get('audit', {}).get('pending', []))
    basket, ready = [], []
    groups = {k:[] for k in ('review','materials','blocked','skipped')}
    used = (set(inv.get('used_fields',[])),set(inv.get('used_operators',[])))
    basket_ids = pools[1] if pools else {r[0] for r in c.execute('select id from basket')}
    pause = ''
    if info['sync'].get('error') or get(c,'syncError'):
        pause = '账户同步异常，请重新同步后再选单。'
    elif not get(c,'poolAt') or not verify.fresh(get(c,'poolAt'),24):
        pause = '提交池未同步或超过 24 小时，请刷新账户。'
    review_ids = pools[0] if pools else set(verify.platform_candidates(c,review=True))
    ids = pools[2] if pools else review_ids | set(verify.platform_candidates(c)) | basket_ids
    rows = c.execute("""select a.*,p.flag from alpha a left join personal p using(id)
        where a.id in (select value from json_each(?)) and a.submitted is null
        and a.route in ('RA','PPA','SA_OWN','SA_NOT_OWN')
        and coalesce(a.stage,'') not in ('RETIRED','PARKED','SUBMITTED')
        order by a.grade desc,a.sh desc,a.id""",(verify.js(sorted(ids)),))
    for row in rows:
        r = dict(row)
        aid = r['id']
        if not valid(aid):continue
        d = get(c,'decision:'+aid,{}) or verify.prior_pass(c,r)
        basic = dict(id=aid, route=r['route'],region=r['region'],sh=r['sh'],fit=r['fit'],grade=d.get('grade') or r['grade'],verdicts=d.get('verdicts',{}))
        basic.update(ra_score.for_row(c,r,verify.cfg))
        if aid in pending and aid not in basket_ids:
            groups['review'].append(dict(basic,reason='BRAIN 提交状态待核，请刷新账户'))
            continue
        if aid in skipped and aid not in basket_ids:
            groups['skipped'].append(basic)
            continue
        if aid in review_ids and aid not in basket_ids:
            reason = '已手动标记待复查' if r['flag']=='待复查' else '待补官方通过记录'
            groups['review'].append(dict(basic,reason=reason))
            continue
        rd = operator_ui.basket_readiness(c,r,check_quota=True)
        cost = list(rd['quotas'])
        if aid in basket_ids:
            basket.append(dict(id=aid,fp=r['fp'],cost=cost,pure=rd['pure_ppa']))
            if info['coverage'] and r['route'] not in verify.SA_ROUTES:
                fs,ops = coverage.features(r['code'])
                used[0].update(fs); used[1].update(ops)
            continue
        blockers = rd['blockers']
        eligible=rd['ok'] or (r['route']=='PPA' and not blockers)
        if eligible and any(info['quotas'][key] is None for key in cost):
            groups['blocked'].append(dict(basic,reason='推荐额度待更新，仍可在提交篮子手动审核。'))
            continue
        if not eligible or pause:
            bucket = 'blocked'
            if rd['materials']:bucket = 'materials'
            reasons = rd['materials']+[b['message'] for b in blockers]
            groups[bucket].append(dict(basic,reason='；'.join(reasons) or pause or '已标记待复查'))
            continue
        if r['route'] in ('RA','PPA') and complexity(r['code'],verify.cfg['execution'])['operatorBlocked']:
            groups['blocked'].append(dict(basic,reason='Genius 算子种类超限或待核'))
            continue
        if r['route']=='RA' and basic['raScore'] is None:
            groups['review'].append(dict(basic,reason='RA 评分待核 · '+basic['raScoreReason']))
            continue
        x = score(c,r,rd,d,info,metrics,yearly)
        if r['route']=='RA':
            x.update({k:v for k,v in basic.items() if k.startswith('ra') or k=='operatorPenalty'})
            p=x['raScoreParts']
            x['corr']=x['raPC']
            x['parts']=[p['sharpe']+p['fitness']+p['stability']+p['risk']-x['operatorPenalty'],p['pc'],0,p['bonus']]
        ready.append(dict(x,cost=cost))
    for item in ready+basket:
        row=c.execute('select family from task_family where id=? order by task_id limit 1',(item['id'],)).fetchone()
        if row:item['family']=row[0]
    # All reserved coverage must be known before the shortlist is truncated.
    ready = sorted((marginal(x,used,info['weights'][2]) for x in ready),key=rank)
    # Bound the PnL matrix while preserving a shortlist for both daily limits.
    low = [dict(x,reason='低于 RA 验收线，保留人工审核') for x in ready if x.get('raScorePass') is False]
    ready = [x for x in ready if x.get('raScorePass',True)]
    shortlist = [x for sa in (False,True) for x in [y for y in ready if y['sa']==sa][:50]]
    seq = {x['id']:returns(c,x['id']) for x in basket+shortlist} if len(basket+shortlist)>1 else {}
    pairs = {frozenset((a,b)):abs(v) for a,b,v,_ in analytics.vectorized_corrs(seq,seq,same_ids=True)} if seq else {}
    main, alt = allocate(shortlist,info['quotas'],used,info['weights'][2],pairs,basket)
    alt.extend(low)
    for x in main+alt:
        for key in ('ops','fields','simpler','fp','cost'):x.pop(key)
    groups.update(main=main,alternatives=sorted(alt,key=rank))
    return dict(info, pause=pause, basket=len(basket), screened=len(ready)+len(low),
                counts={k:len(v) for k,v in groups.items()}, **{k:v[:50] for k,v in groups.items()})
