"""RA task score, computed from local IS evidence only."""
import json
import math
import statistics
from datetime import date, timedelta
from collections import defaultdict
from functools import lru_cache
from backend.storage import storehub as store


def minimum(cfg):
    return cfg['project_gates']['RA'].get('task_score_min', 65)


def clip(x):
    return min(1, max(0, x))


@lru_cache(maxsize=1024)
def annual(raw, cutoff):
    env = json.loads(raw)
    years = defaultdict(list)
    prev = 0
    for point in (env.get('body') or env).get('records', []):
        dt, value = (point["date"], point["pnl"]) if isinstance(point, dict) else point[:2]
        if cutoff and dt[:10] >= cutoff:
            break
        if value is None:
            continue
        # A fixed positive book cancels in mean / sample deviation.
        years[dt[:4]].append(value - prev)
        prev = value
    result = []
    for values in years.values():
        if len(values) >= 180:
            sd = statistics.stdev(values)
            result.append(math.sqrt(252)*statistics.mean(values)/sd if sd else 0)
    return result


def parts(a, pc, years, theme, tower, gate):
    sh, fit, turn, dd, ret = (a[k] for k in ('sh','fit','turn','dd','ret'))
    stable = 10*sum(y > 0 for y in years)/len(years)
    stable += 5*clip(sum(years[-2:])/(2*sh)) if sh > 0 else 0
    risk = 5*clip(1-turn/gate['turnover_max']) + 5*(clip(ret/(2*dd)) if dd > 0 else int(ret > 0))
    return dict(sharpe=25*clip(sh/2.5), fitness=25*clip(fit/1.8),
                pc=20*clip((.75-abs(pc))/.55), stability=stable, risk=risk,
                bonus=3*int(theme)+2*int(tower))


def bonuses(asset, checks):
    theme, tower = bool(asset.get('themes')), bool(asset.get('pyramids'))
    for x in checks:
        if x.get('name') == 'MATCHES_THEMES':
            theme = theme or x.get('result') == 'PASS' and any(
                'pyramid' not in str(t.get('name','')).lower() for t in x.get('themes') or [])
        if x.get('name') == 'MATCHES_PYRAMID':
            tower = tower or x.get('result') == 'PASS' and (x.get('effective') or 0) > 0 and bool(x.get('pyramids'))
    return theme, tower


def for_row(c, row, cfg):
    a = dict(row)
    if a['route'] != 'RA':
        return {}
    i = a['id']
    profile = store.complexity(a.get('code'), cfg['execution'])
    result = dict(raScore=None, raScorePass=None, raMin=minimum(cfg),
                  operatorPenalty=profile['operatorPenalty'])
    def pending(reason):
        return dict(result, raScoreReason=reason)
    if profile['operatorBlocked']:
        return pending('Genius 算子超限或待核')
    if any(a.get(k) is None for k in ('sh','fit','turn','dd','ret')):
        return pending('待补样本内指标')
    asset = json.loads(a.get('asset') or '{}') or {}
    pc = (asset.get('is') or {}).get('prodCorrelation') if a.get('submitted') else None
    if pc is None:
        rec = c.execute("""select coalesce(
            (select val from evidence where id=? and kind='pc' and state='COMPLETE'),
            (select pc from pc_outcome where id=? and route='RA'))""", (i,i)).fetchone()
        pc = rec[0]
    if pc is None:
        return pending('待补 PC')
    ev = dict(c.execute("select kind,body from evidence where id=? and state='COMPLETE' and kind in ('details','check','pnl')", (i,)))
    def body(k):
        return json.loads(ev.get(k) or '{}').get('body') or {}
    details = body('details')
    cutoff = ((asset.get('os') or details.get('os') or {}).get('startDate') or '')[:10]
    settings = json.loads(a.get('settings') or '{}') or {}
    end = (settings.get('endDate') or (details.get('settings') or {}).get('endDate') or '')[:10]
    if end:
        try:
            after_is = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
        except ValueError:
            return pending('样本内截止日待核')
        cutoff = min(cutoff, after_is) if cutoff else after_is
    raw = ev.get('pnl')
    if not raw and store.valid(i):
        path = store.STATE/'pnl_cache'/(i+'.json')
        if path.is_file():
            cached = store.read(path)
            if cached and cached.get('state') == 'COMPLETE':
                raw = json.dumps(cached)
    try:
        years = annual(raw, cutoff) if raw else []
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        return pending('PnL 格式待核')
    if len(years) < 3:
        return pending('待补至少三年样本内 PnL')
    check = body('check')
    checks = (check.get('is') or {}).get('checks') or check.get('checks') or (details.get('is') or {}).get('checks') or []
    if not checks and not a.get('submitted'):
        snap = c.execute('select body from screen_snapshot where id=?', (i,)).fetchone()
        if snap:
            checks = (json.loads(snap[0]).get('is') or {}).get('checks') or []
    theme, tower = bonuses(asset, [] if a.get('submitted') and asset.get('is') else checks)
    breakdown = parts(a, pc, years, theme, tower, cfg['project_gates']['RA'])
    score = sum(breakdown.values()) - result['operatorPenalty']
    if not math.isfinite(score):
        return pending('指标待核')
    return dict(result, raScore=score, raScorePass=score >= result['raMin'], raScoreParts=breakdown, raPC=pc)


def index(c, cfg, ids=None):
    scope = '' if ids is None else ' and a.id in (select value from json_each(?))'
    args = () if ids is None else (store.js(list(ids)),)
    rows = c.execute("""select a.* from alpha a where a.route='RA' and
        a.id in (select id from pc_outcome where route='RA'
                 union select id from evidence where kind='pc'
                 union select id from alpha where submitted is not null and route='RA')""" + scope, args)
    return {a['id']: for_row(c,a,cfg)['raScore'] for a in rows}
