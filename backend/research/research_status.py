"""Route-specific metric eligibility and coarse-screening display state.

The source SHORTLIST stage records membership in a research shortlist.  It does
not establish that a row passed the Hub's route metrics or that correlation
has not been queried.  Keep the source stage, evidence and gate_pass values;
derive the displayed state from the saved facts.
"""
import json

from backend.storage.storehub import js
from lib.gates import number as _number
from lib.superalpha import sa_route


STAGE = 'COARSE_SCREEN'


def display_stage(alpha_id, source, coarse):
    if source in ('RETIRED','PARKED','SUBMITTED'):
        return source
    if alpha_id in coarse:
        return STAGE
    return 'SHORTLIST' if source == STAGE else source


def _json(raw, default):
    if isinstance(raw, type(default)):
        return raw
    try:
        value = json.loads(raw) if raw else default
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def ra_floors(policy,region=None,delay=1):
    d0=delay==0
    sh=(3.5 if d0 else 2.08) if region=='CHN' else (2.69 if d0 else policy['project_gates']['RA']['sharpe_min'])
    return sh,1.5 if d0 else 1.0


def metric_failures(row, policy):
    """Return concrete unmet route metrics; [] means every metric is known and met.

    These are research metrics, not a final `/check` verdict.  In particular an
    incomplete snapshot never passes and a known shortfall never passes.
    """
    route = row.get('route')
    settings = _json(row.get('settings'), {})
    sh, fit, turn = row.get('sh'), row.get('fit'), row.get('turn')
    missing, failed = [], []

    def check(value, ok, name):
        if not _number(value):
            missing.append(name)
        elif not ok(value):
            failed.append(name)

    if route == 'RA':
        ra = policy['project_gates']['RA']
        d0 = settings.get('delay') == 0
        chn = (row.get('region') or settings.get('region')) == 'CHN'
        floor,fit_floor=ra_floors(policy,'CHN' if chn else None,settings.get('delay'))
        check(sh, lambda v: v >= floor, 'Sharpe')
        check(fit, lambda v: v >= fit_floor, 'Fitness')
        check(turn, lambda v: ra['turnover_min'] <= v <= ra['turnover_max'], '换手率')
        if chn:
            check(row.get('ret'), lambda v: v >= (.12 if d0 else .08), '收益率')
        if settings.get('maxTrade') not in (None, ra['max_trade']):
            failed.append('maxTrade')
        if row.get('margin_bp') is not None:
            check(row['margin_bp'], lambda v: v > ra['margin_bp_gt'], 'Margin')
    elif route == 'PPA':
        ppa = policy['project_gates']['PPA']
        check(sh, lambda v: v >= ppa['sharpe_min'], 'Sharpe')
        check(fit, lambda v: v >= ppa['fitness_min'], 'Fitness')
        check(turn, lambda v: .01 <= v <= .7, '换手率')
    elif route in ('SA', 'SA_OWN', 'SA_NOT_OWN'):
        sa = policy['superalpha']
        if route == 'SA':
            code = _json(row.get('code'), [])
            route = sa_route(dict(type='SUPER', settings=settings, selection=code[0] if code else None))
            if not route:
                return ['SA 路线待核']
        tier = sa[route[3:].lower()]
        if settings.get('selectionLimit') is not None:
            check(settings['selectionLimit'], lambda v: v >= sa['minimum_selection_limit'], 'selectionLimit')
        check(sh, lambda v: v > tier['sharpe_gt'], 'Sharpe')
        check(fit, lambda v: v > tier['fitness_gt'], 'Fitness')
        check(turn, lambda v: sa['turnover_min_inclusive'] <= v < sa['turnover_max_exclusive'], '换手率')
    else:
        missing.append('路线')
    return [f'{name}未达标' for name in failed] + [f'{name}待核' for name in missing]


def coarse_ids(c, policy, ids=None, *, variants=False):
    """Select open studies awaiting their first route correlation query.

    Pending and unsuccessful queries count too. Query history survives
    evidence expiry and changes to the submitted pool.
    """
    where, params = '', ()
    if ids is not None:
        where, params = ' and sr.id in (select value from json_each(?))', (js(list(ids)),)
    if not variants:
        where += ' and sr.representative=sr.id'
    rows = c.execute("""
        select a.id,a.route,a.region,a.settings,a.sh,a.fit,a.turn,a.ret,
               case when a.route='SA' then a.code end code,
               coalesce(json_extract(a.meta,'$.margin_bp'),json_extract(a.meta,'$.metrics.margin_bp')) margin_bp
        from screen_result sr cross join alpha a on a.id=sr.id
        left join personal p using(id)
        left join kv d on d.k='decision:'||a.id
        where sr.phase='SCREEN' and a.submitted is null and a.route in ('RA','PPA','SA','SA_OWN','SA_NOT_OWN')
          and coalesce(a.stage,'') in ('','SHORTLIST','COARSE_SCREEN','ACTIVE','ALTERNATIVE')
          and coalesce(p.flag,'') not in ('暂搁','待优化','待复查')
          and nullif(json_extract(a.meta,'$.evidence_path'),'') is null
          and coalesce(json_extract(a.meta,'$.verdicts.platform'),'') not in ('PASS','FAIL')
          and not exists(select 1 from kv where k in ('passed:'||a.id,
               'correlation_seen:'||(case when a.route='PPA' then 'ppc:' else 'pc:' end)||a.id))
          and coalesce(json_extract(d.v,'$.verdicts.platform'),'') not in ('PASS','FAIL')
          and case when a.route='PPA' then
                coalesce(json_extract(d.v,'$.ppc'),json_extract(a.meta,'$.metrics.ppc'),json_extract(a.meta,'$.ppc'))
              else
                coalesce(json_extract(d.v,'$.pc'),json_extract(a.meta,'$.metrics.prod_corr'),json_extract(a.meta,'$.prod_corr'))
              end is null
          and not exists(select 1 from jobs j where j.id=a.id and
                (j.kind='check' or (j.kind='pc' and a.route!='PPA')))
          and not exists(select 1 from evidence v where v.id=a.id and
                (v.kind='check' or (v.kind='pc' and a.route!='PPA')))
          and not exists(select 1 from history h where h.id=a.id and
                (h.kind='check' or (h.kind='pc' and a.route!='PPA')))
    """ + where, params)
    return {r['id'] for r in rows if not metric_failures(dict(r), policy)}
