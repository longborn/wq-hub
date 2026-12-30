"""Platform metric gate detection and BRAIN platform multiplier calculation."""
import gzip, json
from pathlib import Path
from backend.storage.storehub import connect, get, put, read, js, now, STATE, DATA
from lib.gates import extract_checks, number
from lib.runner import platform_day

IGNORED_CHECKS = {
    'CLUSTER_TEST', 'MATCHES_PYRAMID', 'MATCHES_THEMES', 'MATCHES_COMPETITION',
    'REGULAR_SUBMISSION', 'SUPER_SUBMISSION', 'NON_SELF_SUPER_ALPHA',
    'DATA_DIVERSITY', 'SELF_CORRELATION', 'PROD_CORRELATION',
    'POWER_POOL_CORRELATION', 'MATCHES_CLASSIFICATION', 'POOL_ORTHOGONAL',
    'DATA_USAGE',
}
RA_ONLY_CHECKS = {
    'LOW_SHARPE', 'LOW_FITNESS', 'LOW_RETURNS', 'LOW_2Y_SHARPE',
    'IS_LADDER_SHARPE', 'CONCENTRATED_WEIGHT',
    'LOW_GLB_AMER_SHARPE', 'LOW_GLB_APAC_SHARPE', 'LOW_GLB_EMEA_SHARPE',
}


def _check_failed(check):
    return check.get('result') == 'FAIL'


def evaluate_checks_gate(checks, route='', sharpe=None, eligible=False):
    """Determine if platform metric checks pass for the given route (1, 0, or None)."""
    valid = [x for x in (checks or []) if isinstance(x, dict) and x.get('name')]
    if not valid:
        return None
    is_sa = str(route or '').startswith('SA')

    def run_profile(profile):
        saw_pass = False
        for ck in valid:
            name = ck['name']
            if name in IGNORED_CHECKS or name.startswith(('HT_', 'POWER_POOL_DESCRIPTION_', 'SELECTION_DESCRIPTION_', 'COMBO_DESCRIPTION_')):
                continue
            if profile == 'RA' and name.startswith('POWER_POOL'):
                continue
            if profile == 'PPA' and name in RA_ONLY_CHECKS:
                continue
            if _check_failed(ck):
                return 0
            if ck.get('result') == 'PASS':
                saw_pass = True
        if profile == 'PPA' and number(sharpe) and sharpe < 1.0:
            return 0
        return 1 if saw_pass else None

    if is_sa:
        return run_profile('SA')
    if route == 'PPA':
        return run_profile('PPA')
    if route == 'RA':
        return run_profile('RA')
    # UNCLASSIFIED regular alpha: pass if RA gate passes, or if PPA-eligible and PPA gate passes
    ra_res = run_profile('RA')
    if ra_res == 1:
        return 1
    if eligible:
        ppa_res = run_profile('PPA')
        if ppa_res == 1:
            return 1
    return ra_res


def numeric_gate_pass(row, settings=None):
    """Fallback numeric platform metric threshold check when raw checks are unavailable."""
    if row.get('submitted'):
        return 1
    settings = settings if isinstance(settings, dict) else json.loads(row.get('settings') or '{}')
    route = row.get('route') or 'UNCLASSIFIED'
    sh, fit, turn = row.get('sh'), row.get('fit'), row.get('turn')
    turn_ok = (turn is None) or (number(turn) and 0.01 <= turn <= 0.7)
    if route.startswith('SA'):
        return 1 if (number(sh) and sh >= 1.5 and number(fit) and fit >= 1.0 and turn_ok) else 0
    if route == 'PPA':
        return 1 if (number(sh) and sh >= 1.0 and turn_ok) else 0
    delay = settings.get('delay', 1)
    sh_min = 2.0 if delay == 0 else 1.58
    if number(sh) and sh >= sh_min and number(fit) and fit >= 1.0 and turn_ok:
        return 1
    if row.get('eligible') and number(sh) and sh >= 1.0 and turn_ok:
        return 1
    return 0


def extract_facts(doc, route=''):
    """Extract platform check gate result, pyramids, themes, and classifications from an alpha/check JSON."""
    if not isinstance(doc, dict):
        return {}
    body = doc.get('body') if isinstance(doc.get('body'), dict) and ('is' in doc['body'] or 'checks' in doc['body']) else doc
    checks = extract_checks(body)
    metrics = body.get('is') or body.get('metrics') or {}
    cls_str = str(body.get('classifications') or '')
    eligible = 'POWER_POOL_ELIGIBLE' in cls_str or 'PowerPoolSelected' in (body.get('tags') or [])
    effective_route = route or ('SA' if body.get('type') == 'SUPER' else body.get('route') or '')
    gate = evaluate_checks_gate(checks, effective_route, metrics.get('sharpe'), eligible)

    pyramids = []
    pyr_mult = None
    themes = []
    official_mult = None
    for ck in checks:
        if not isinstance(ck, dict):
            continue
        if ck.get('name') == 'MATCHES_PYRAMID':
            if ck.get('pyramids'):
                pyramids = [{'name': p['name'], 'multiplier': p.get('multiplier')}
                            for p in ck['pyramids'] if isinstance(p, dict) and p.get('name')]
            if number(ck.get('multiplier')):
                pyr_mult = float(ck['multiplier'])
        elif ck.get('name') == 'MATCHES_THEMES' and ck.get('result') == 'PASS':
            for t in ck.get('themes') or []:
                if isinstance(t, dict) and t.get('name'):
                    themes.append({'id': t.get('id'), 'name': t['name'], 'multiplier': t.get('multiplier')})
            if number(ck.get('multiplier')):
                official_mult = max(official_mult or 0.0, float(ck['multiplier']))

    if not pyramids and isinstance(body.get('pyramids'), list):
        pyramids = [{'name': p['name'], 'multiplier': p.get('multiplier')}
                    for p in body['pyramids'] if isinstance(p, dict) and p.get('name')]
    if pyr_mult is None and pyramids:
        vals = [float(p['multiplier']) for p in pyramids if number(p.get('multiplier'))]
        if vals:
            pyr_mult = min(vals)

    if not themes and isinstance(body.get('themes'), list):
        themes = [{'id': t.get('id'), 'name': t['name'], 'multiplier': t.get('multiplier')}
                  for t in body['themes'] if isinstance(t, dict) and t.get('name')]

    return {
        'gate_pass': gate,
        'pyramids': pyramids,
        'pyramid_mult': pyr_mult,
        'themes': themes,
        'official_mult': official_mult,
        'underutilized': 'UNDERUTILIZED' in cls_str,
        'single_dataset': 'SINGLE_DATA_SET' in cls_str,
        'eligible': eligible,
        'is_super': body.get('type') == 'SUPER',
    }


def load_pyramid_table(c):
    """Build latest observed pyramid -> multiplier mapping from assets, checks, and submitted_pool."""
    table = dict(get(c, 'pyramidMultipliers', {}) or {})
    pool = read(STATE / 'submitted_pool.json')
    for p in (pool.get('pyramids_body') or {}).get('pyramids') or []:
        if not isinstance(p, dict) or not number(p.get('multiplier')):
            continue
        cat = p.get('category')
        cname = (cat.get('id') if isinstance(cat, dict) else str(cat or '')).upper()
        if p.get('region') and p.get('delay') is not None and cname:
            table[f"{p['region']}/D{p['delay']}/{cname}"] = float(p['multiplier'])
    for (raw,) in c.execute('select asset from alpha where asset is not null order by coalesce(submitted, created) asc'):
        try:
            a = json.loads(raw)
        except Exception:
            continue
        for p in a.get('pyramids') or []:
            if isinstance(p, dict) and p.get('name') and number(p.get('multiplier')):
                table[p['name']] = float(p['multiplier'])
        for ck in extract_checks(a):
            if ck.get('name') == 'MATCHES_PYRAMID':
                for p in ck.get('pyramids') or []:
                    if isinstance(p, dict) and p.get('name') and number(p.get('multiplier')):
                        table[p['name']] = float(p['multiplier'])
    for (raw,) in c.execute("select body from evidence where kind='check' and state='COMPLETE' order by at asc"):
        try:
            b = json.loads(raw)
        except Exception:
            continue
        for ck in extract_checks(b.get('body') or b):
            if ck.get('name') == 'MATCHES_PYRAMID':
                for p in ck.get('pyramids') or []:
                    if isinstance(p, dict) and p.get('name') and number(p.get('multiplier')):
                        table[p['name']] = float(p['multiplier'])
    return table


def active_themes(c, day=None):
    """Return currently active BRAIN themes applicable on `day`."""
    day = day or platform_day()
    today = day[:10]
    th = read(STATE / 'ppa_themes.json')
    raw = (th.get('active_ppa_themes') or []) + (th.get('other_active_themes_not_ppa_eligibility') or [])
    out = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        if (t.get('end_date_as_announced') or '') >= today and (t.get('start_date') or '') <= today:
            out.append(t)
    news = get(c, 'info', {}).get('news', [])
    if '2026-12-07' <= today <= '2027-01-03' and (any(m.get('id') == 'A6bGlLA' for m in news) or not news):
        if not any(t.get('announcement_id') == 'A6bGlLA' for t in out):
            out.append({
                'name': 'USA/D1 TOP1000 Theme',
                'announcement_id': 'A6bGlLA',
                'theme_id': 'AyE5VLy',
                'region': 'USA',
                'delay': 1,
                'universe': 'TOP1000',
                'start_date': '2026-12-07',
                'end_date_as_announced': '2027-01-03',
                'regular_multiplier': 2.0,
                'atom_underutilized_multiplier': 3.0,
            })
    return out


def match_active_themes(row, settings, facts, themes):
    """Match an alpha against currently active themes and return (best_mult, matched_list)."""
    route = row.get('route') or 'UNCLASSIFIED'
    if route.startswith('SA') or (facts and facts.get('is_super')):
        return 1.0, []
    region = row.get('region') or settings.get('region')
    delay = settings.get('delay')
    universe = settings.get('universe')
    atom = bool(row.get('atom') or (facts and facts.get('single_dataset')))
    underutilized = bool(facts and facts.get('underutilized'))
    eligible = bool(row.get('eligible') or route == 'PPA' or (facts and facts.get('eligible')))

    # Look up if raw simulation already had official theme multiplier for a still-active theme
    raw_by_id = {}
    for t in (facts or {}).get('themes') or []:
        if t.get('id') and number(t.get('multiplier')):
            raw_by_id[t['id']] = float(t['multiplier'])

    matched = []
    best = 1.0
    for t in themes or []:
        aid = t.get('announcement_id')
        tid = t.get('theme_id')
        name = t.get('name') or 'Theme'
        if aid == 'A6bGlLA' or tid == 'AyE5VLy':
            if region == 'USA' and delay == 1 and universe == 'TOP1000':
                m = float(t.get('regular_multiplier') or 2.0)
                if raw_by_id.get('AyE5VLy'):
                    m = max(m, raw_by_id['AyE5VLy'])
                elif atom and underutilized:
                    m = max(m, float(t.get('atom_underutilized_multiplier') or 3.0))
                matched.append({'id': tid or aid, 'name': name, 'multiplier': m})
                best = max(best, m)
            continue
        # Generic active theme match
        t_region = t.get('region') or (None if t.get('theme_region_scope') == 'ALL_REGIONS' else None)
        if t_region and region != t_region:
            continue
        if t.get('delay') is not None and delay != t.get('delay'):
            continue
        if t.get('universe') and universe != t.get('universe'):
            continue
        if t.get('underutilized_fields_required') and not underutilized:
            continue
        if 'regular_power_pool_multiplier' in t and not eligible:
            continue
        m = float(t.get('regular_multiplier') or t.get('regular_power_pool_multiplier') or 1.0)
        if tid and raw_by_id.get(tid):
            m = max(m, raw_by_id[tid])
        matched.append({'id': tid or aid, 'name': name, 'multiplier': m})
        best = max(best, m)
    return best, matched


def _infer_pyramid_names(row, settings, meta, facts):
    names = [p['name'] for p in (facts or {}).get('pyramids') or [] if p.get('name')]
    if names:
        return names
    pyr = (meta or {}).get('pyramid')
    if isinstance(pyr, str) and '/' in pyr:
        part = pyr.split('(')[0].strip()
        segs = part.split('/')
        if len(segs) == 3:
            reg, dly, cats = segs[0].upper(), segs[1].upper(), segs[2].upper()
            out = []
            for cat in cats.split('+'):
                cat = cat.strip()
                if cat and not cat.startswith('0D'):
                    out.append(f'{reg}/{dly}/{cat}')
            if out:
                return out
    return []


def compute_multiplier(row, facts=None, pyr_table=None, themes=None, check_facts=None, asset_facts=None, decision_pass=False):
    """Compute (gate_pass, mult, mult_info) for an alpha row.

    Only alphas passing platform metric thresholds (gate_pass == 1) receive a multiplier.
    """
    facts = facts or {}
    settings = row['settings'] if isinstance(row.get('settings'), dict) else json.loads(row.get('settings') or '{}')
    meta = row['meta'] if isinstance(row.get('meta'), dict) else json.loads(row.get('meta') or '{}')
    route = row.get('route') or 'UNCLASSIFIED'
    is_sa = route.startswith('SA') or facts.get('is_super')

    # 1. Determine platform metric gate pass
    gate = None
    if decision_pass or row.get('submitted'):
        gate = 1
    else:
        for src in (check_facts, asset_facts, facts):
            if src and src.get('gate_pass') is not None:
                gate = src['gate_pass']
                break
        if gate is None:
            gate = numeric_gate_pass(row, settings)

    if gate != 1 or is_sa:
        return gate, None, None

    # 2. Priority 1: fresh/complete official /check evidence
    if check_facts and (check_facts.get('official_mult') is not None or check_facts.get('pyramid_mult') is not None):
        val = check_facts['official_mult'] if check_facts.get('official_mult') is not None else check_facts['pyramid_mult']
        val = round(float(val or 1.0), 2)
        info = {
            'value': val,
            'source': 'check',
            'pyramid_mult': check_facts.get('pyramid_mult') or 1.0,
            'pyramids': check_facts.get('pyramids') or [],
            'themes': check_facts.get('themes') or [],
        }
        return 1, val, info

    # 3. Priority 2: submitted platform asset snapshot
    if asset_facts and (asset_facts.get('official_mult') is not None or asset_facts.get('pyramid_mult') is not None):
        val = asset_facts['official_mult'] if asset_facts.get('official_mult') is not None else asset_facts['pyramid_mult']
        val = round(float(val or 1.0), 2)
        info = {
            'value': val,
            'source': 'asset',
            'pyramid_mult': asset_facts.get('pyramid_mult') or 1.0,
            'pyramids': asset_facts.get('pyramids') or [],
            'themes': asset_facts.get('themes') or [],
        }
        return 1, val, info

    # 4. Priority 3: local calculation for platform-gate-passing alphas
    pyr_table = pyr_table or {}
    pyr_mult = 1.0
    pyr_list = []
    if not is_sa:
        raw_pyrs = {p['name']: p.get('multiplier') for p in (facts.get('pyramids') or []) if p.get('name')}
        names = _infer_pyramid_names(row, settings, meta, facts)
        vals = []
        for n in names:
            m = pyr_table.get(n)
            if m is None and number(raw_pyrs.get(n)):
                m = float(raw_pyrs[n])
            pyr_list.append({'name': n, 'multiplier': m})
            if number(m):
                vals.append(float(m))
        if vals:
            pyr_mult = min(vals)
        elif number(facts.get('pyramid_mult')):
            pyr_mult = float(facts['pyramid_mult'])

    theme_mult, matched_themes = match_active_themes(row, settings, facts, themes)
    # BRAIN additive excess formula: 1 + (theme - 1) + (pyramid - 1)
    combined = round(1.0 + max(0.0, theme_mult - 1.0) + max(0.0, pyr_mult - 1.0), 2)
    info = {
        'value': combined,
        'source': 'calc',
        'pyramid_mult': round(pyr_mult, 2),
        'pyramids': pyr_list,
        'theme_mult': round(theme_mult, 2),
        'themes': matched_themes,
        'underutilized': bool(facts.get('underutilized')),
        'single_dataset': bool(facts.get('single_dataset') or row.get('atom')),
    }
    if number(facts.get('official_mult')):
        info['sim_mult'] = round(float(facts['official_mult']), 2)
    return 1, combined, info


def _facts_from_cached(mult_info):
    if not mult_info:
        return {}
    try:
        old = json.loads(mult_info) if isinstance(mult_info, str) else mult_info
    except Exception:
        return {}
    if not isinstance(old, dict):
        return {}
    return {
        'pyramids': old.get('pyramids') or [],
        'pyramid_mult': old.get('pyramid_mult'),
        'themes': old.get('themes') or [],
        'official_mult': old.get('sim_mult'),
        'underutilized': bool(old.get('underutilized')),
        'single_dataset': bool(old.get('single_dataset')),
    }


def refresh_one(c, aid, raw_doc=None, pyr_table=None, themes=None):
    """Recompute and persist gate_pass, mult, mult_info for a single alpha."""
    r = c.execute('select * from alpha where id=?', (aid,)).fetchone()
    if not r:
        return None
    row = dict(r)
    pyr_table = pyr_table if pyr_table is not None else load_pyramid_table(c)
    themes = themes if themes is not None else active_themes(c)

    ev = c.execute("select body from evidence where id=? and kind='check' and state='COMPLETE'", (aid,)).fetchone()
    check_facts = extract_facts(json.loads(ev[0]), row.get('route') or '') if ev else None
    asset_facts = extract_facts(json.loads(row['asset']), row.get('route') or '') if row.get('asset') else None
    facts = extract_facts(raw_doc, row.get('route') or '') if isinstance(raw_doc, dict) else _facts_from_cached(row.get('mult_info'))
    dec = get(c, 'decision:' + aid, {}) or {}
    decision_pass = (dec.get('verdicts') or {}).get('platform') == 'PASS'
    gate, mult, info = compute_multiplier(row, facts, pyr_table, themes, check_facts, asset_facts, decision_pass)
    c.execute('update alpha set gate_pass=?, mult=?, mult_info=? where id=?',
              (gate, mult, js(info) if info else None, aid))
    return mult


def recompute_all(c=None, force=False):
    """Backfill and refresh platform gate and multiplier across candidate/passing alphas."""
    def _run(conn):
        pyr_table = load_pyramid_table(conn)
        put(conn, 'pyramidMultipliers', pyr_table)
        themes = active_themes(conn)

        cond = """
            submitted is not null
            or stage in ('ACTIVE','ALTERNATIVE','STALE_POOL','SHORTLIST','PARKED','RETIRED')
            or gate_pass = 1
            or (coalesce(route,'') like 'SA%' and sh >= 1.5 and fit >= 1.0)
            or (coalesce(route,'') not like 'SA%' and sh >= 1.0 and (turn is null or (turn >= 0.01 and turn <= 0.7)))
        """
        if not force:
            cond = f"({cond}) and (gate_pass is null or (gate_pass=1 and mult is null) or submitted is not null or stage in ('ACTIVE','ALTERNATIVE','STALE_POOL','SHORTLIST'))"
        rows = [dict(r) for r in conn.execute(f"select id,route,region,stage,submitted,sh,fit,turn,dd,atom,eligible,settings,meta,asset,gate_pass,mult_info from alpha where {cond}").fetchall()]
        if not rows:
            return 0
        row_map = {r['id']: r for r in rows}

        check_map = {}
        for aid, body in conn.execute("select id, body from evidence where kind='check' and state='COMPLETE'"):
            if aid in row_map:
                try:
                    check_map[aid] = extract_facts(json.loads(body), row_map[aid].get('route') or '')
                except Exception:
                    pass
        dec_pass = set()
        for k, v in conn.execute("select k, v from kv where k like 'decision:%'"):
            aid = k.split(':', 1)[1]
            if aid in row_map:
                try:
                    if (json.loads(v).get('verdicts') or {}).get('platform') == 'PASS':
                        dec_pass.add(aid)
                except Exception:
                    pass

        # Only decompress raw objects for rows whose gate_pass/pyramids haven't been extracted yet (or force=True)
        need_raw = {
            aid for aid, r in row_map.items()
            if aid not in check_map and not r.get('asset') and (force or r.get('gate_pass') is None)
        }
        facts_map = {}
        if need_raw:
            digests = {}
            for aid, h in conn.execute("select id, digest from origins where digest != ''"):
                if aid in need_raw:
                    digests.setdefault(h, set()).add(aid)
            for h, target_ids in digests.items():
                if target_ids.issubset(facts_map.keys()):
                    continue
                p = DATA / 'objects' / h[:2] / (h + '.gz')
                if not p.exists():
                    continue
                try:
                    raw = json.loads(gzip.decompress(p.read_bytes()))
                except Exception:
                    continue
                items = raw if isinstance(raw, list) else (raw.get('alpha_results', raw.get('results', [raw])) if isinstance(raw, dict) else [])
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    d = item.get('details', item)
                    if not isinstance(d, dict):
                        continue
                    aid = d.get('id') or d.get('alpha_id')
                    if aid in target_ids and aid not in facts_map:
                        f = extract_facts(d, row_map[aid].get('route') or '')
                        if f.get('gate_pass') is not None or f.get('pyramids') or f.get('themes'):
                            facts_map[aid] = f

        updates = []
        for aid, r in row_map.items():
            asset_f = extract_facts(json.loads(r['asset']), r.get('route') or '') if r.get('asset') else None
            raw_f = facts_map.get(aid) or _facts_from_cached(r.get('mult_info'))
            if not raw_f.get('gate_pass') and r.get('gate_pass') is not None and not force:
                raw_f['gate_pass'] = r['gate_pass']
            gate, mult, info = compute_multiplier(
                r, raw_f, pyr_table, themes, check_map.get(aid), asset_f, aid in dec_pass
            )
            updates.append((gate, mult, js(info) if info else None, aid))
        conn.executemany('update alpha set gate_pass=?, mult=?, mult_info=? where id=?', updates)
        put(conn, 'multAt', now())
        return len(updates)

    if c is not None:
        return _run(c)
    with connect() as conn:
        return _run(conn)
