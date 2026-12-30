"""Analytics helpers inspired by BrainAuto:
- Vectorized 4-year region-aligned correlation
- Weighted Maximum Independent Set (MIS) conflict-free subset solver
- Official yearly-stats recordset parser
- 2D Pyramid matrix with Quarter / Month / VF sliding windows
- Live Genius overview and tier-gap evaluation
"""
import calendar
import json
from collections import Counter
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

NY = ZoneInfo('America/New_York')
REGION_PRIORITY = ['USA', 'EUR', 'ASI', 'GLB', 'CHN', 'IND', 'KOR', 'HKG', 'TWN', 'JPN', 'AMR']
PINNED_PYRAMID_ROWS = ['Super', 'Regular', '超过2塔Regular', '无塔Regular']
GRADE_SCORE = {'S': 4.0, 'A': 3.0, 'B': 2.0, 'C': 1.0}


def parse_yearly_stats(raw, observed_at=None):
    """Parse BRAIN /recordsets/yearly-stats response into structured table rows."""
    if not isinstance(raw, dict):
        return None
    body = raw.get('body') if isinstance(raw.get('body'), dict) and ('records' in raw['body'] or 'schema' in raw['body']) else raw
    records = body.get('records')
    if not isinstance(records, list) or not records:
        return None
    props = ((body.get('schema') or {}).get('properties')) or []
    names = [p.get('name') for p in props if isinstance(p, dict) and p.get('name')]
    if not names:
        names = ['year', 'pnl', 'bookSize', 'longCount', 'shortCount', 'turnover', 'sharpe', 'returns', 'drawdown', 'margin', 'fitness', 'stage']
    rows = []
    for rec in records:
        if not isinstance(rec, list):
            continue
        row = {names[i]: rec[i] for i in range(min(len(names), len(rec)))}
        if 'year' in row:
            rows.append(row)
    rows.sort(key=lambda r: str(r.get('year', '')), reverse=True)
    return {
        'at': observed_at or raw.get('observed_at'),
        'rows': rows,
    }


def slice_pnl_window(points, window_years=4):
    """Slice [[date_str, pnl], ...] to the trailing `window_years` calendar years (keeping 1 prior anchor)."""
    if not points or not window_years or window_years <= 0:
        return points
    last = points[-1][0]
    if not isinstance(last, str) or len(last) < 10 or not last[:4].isdigit():
        return points
    cutoff = f'{int(last[:4]) - int(window_years):04d}{last[4:10]}'
    start_idx = 0
    for idx, pt in enumerate(points):
        if isinstance(pt[0], str) and pt[0][:10] >= cutoff:
            start_idx = max(0, idx - 1)
            break
    else:
        return points
    return points[start_idx:]


def vectorized_corrs(left_map, right_map, min_days=30, same_ids=False, *, digits=4):
    """Compute pairwise Pearson correlations between dicts {id: {date_key: ret}}.

    Uses dense NumPy matrix math when series are loaded, matching `paired()` to 4 decimals.
    Returns list of [id_a, id_b, corr, overlap_days].
    """
    left_ids = [i for i, d in left_map.items() if len(d) >= min_days]
    right_ids = left_ids if same_ids else [i for i, d in right_map.items() if len(d) >= min_days]
    if not left_ids or not right_ids:
        return []
    if same_ids and len(left_ids) < 2:
        return []

    key_set = set()
    for i in left_ids:
        key_set.update(left_map[i].keys())
    if not same_ids:
        right_keys = set()
        for j in right_ids:
            right_keys.update(right_map[j].keys())
        key_set &= right_keys
    if len(key_set) < min_days:
        return []

    keys = sorted(key_set)
    idx_map = {k: pos for pos, k in enumerate(keys)}
    T = len(keys)

    def build_matrix(ids, src):
        mat = np.full((len(ids), T), np.nan, dtype=np.float64)
        for r, aid in enumerate(ids):
            for k, v in src[aid].items():
                pos = idx_map.get(k)
                if pos is not None:
                    mat[r, pos] = v
        return mat

    A = build_matrix(left_ids, left_map)
    B = A if same_ids else build_matrix(right_ids, right_map)

    # Fast exact vectorized path when no NaNs exist on either side
    if not np.isnan(A).any() and (same_ids or not np.isnan(B).any()):
        Ac = A - A.mean(axis=1, keepdims=True)
        An = np.linalg.norm(Ac, axis=1)
        if same_ids:
            Bc, Bn = Ac, An
        else:
            Bc = B - B.mean(axis=1, keepdims=True)
            Bn = np.linalg.norm(Bc, axis=1)
        denom = np.outer(An, Bn)
        with np.errstate(divide='ignore', invalid='ignore'):
            corr_mat = (Ac @ Bc.T) / denom
        out = []
        for r, id_a in enumerate(left_ids):
            start_c = r + 1 if same_ids else 0
            for c in range(start_c, len(right_ids)):
                val = corr_mat[r, c]
                if np.isfinite(val):
                    out.append([id_a, right_ids[c], round(float(val), digits) if digits is not None else float(val), T])
        return out

    # General NaN-aware vectorized path: compute exact overlap per row against all targets
    A_valid = np.isfinite(A)
    B_valid = A_valid if same_ids else np.isfinite(B)
    A0 = np.where(A_valid, A, 0.0)
    B0 = A0 if same_ids else np.where(B_valid, B, 0.0)
    Av = A_valid.astype(np.float64)
    Bv = B_valid.astype(np.float64)

    # Counts of shared valid days: (M, N)
    n_mat = Av @ Bv.T
    # Sum of x, y, x^2, y^2, x*y over shared valid days via BLAS matmul!
    sum_xy = A0 @ B0.T
    sum_x = A0 @ Bv.T
    sum_y = Av @ B0.T
    sum_x2 = (A0 * A0) @ Bv.T
    sum_y2 = Av @ (B0 * B0).T

    out = []
    for r, id_a in enumerate(left_ids):
        start_c = r + 1 if same_ids else 0
        for c in range(start_c, len(right_ids)):
            n = int(n_mat[r, c])
            if n < min_days:
                continue
            sx = sum_x[r, c]
            sy = sum_y[r, c]
            vx = n * sum_x2[r, c] - sx * sx
            vy = n * sum_y2[r, c] - sy * sy
            if vx <= 1e-18 or vy <= 1e-18:
                continue
            num = n * sum_xy[r, c] - sx * sy
            val = num / np.sqrt(vx * vy)
            if np.isfinite(val):
                val = max(-1.0, min(1.0, float(val)))
                out.append([id_a, right_ids[c], round(val, digits) if digits is not None else val, n])
    return out


def _item_priority(item):
    """Numeric priority tie-breaker for weighted MIS: favors higher multiplier, grade, Sharpe, ready."""
    mult = float(item.get('mult') or 1.0)
    grade = GRADE_SCORE.get(str(item.get('grade') or ''), 0.0)
    sh = float(item.get('sh') or 0.0)
    ready = 1.0 if item.get('ready') else 0.0
    # Weight per selected alpha: primary = 1000 (maximize count first!), secondary = mult/grade/sharpe
    return 1000.0 + mult * 25.0 + grade * 4.0 + min(max(sh, -5.0), 10.0) * 1.5 + ready * 2.0


def solve_mis(items, pairs, external=None, threshold=0.7):
    """Solve Maximum Independent Set (MIS) for conflict-free submission recommendation.

    - Excludes candidates already conflicted with the submitted pool (`|corr| >= threshold`),
      reporting them in `pool_conflicted`.
    - Decomposes the remaining conflict graph into connected components:
      * Exact branch-and-bound weighted MIS for components <= 45 nodes (and total <= 120).
      * Greedy minimum-conflict-degree fallback (matching BrainAuto) for huge dense components.
    """
    thr = float(threshold or 0.7)
    by_id = {it['id']: it for it in items}
    order = [it['id'] for it in items]

    # 1. Identify pool conflicts
    pool_best = {}
    for row in external or []:
        if len(row) < 3:
            continue
        cid, pid, corr = row[0], row[1], float(row[2])
        if cid not in by_id or abs(corr) < thr:
            continue
        prev = pool_best.get(cid)
        if not prev or abs(corr) > abs(prev['corr']):
            pool_best[cid] = {'id': cid, 'with': pid, 'corr': round(corr, 4), 'days': row[3] if len(row) > 3 else None}

    pool_conflicted = [pool_best[i] for i in order if i in pool_best]
    eligible = [i for i in order if i not in pool_best]

    # 2. Build undirected conflict graph among eligible items
    adj = {i: set() for i in eligible}
    pair_corr = {}
    for row in pairs or []:
        if len(row) < 3:
            continue
        u, v, corr = row[0], row[1], float(row[2])
        if u in adj and v in adj and u != v and abs(corr) >= thr:
            adj[u].add(v)
            adj[v].add(u)
            pair_corr[(u, v)] = round(corr, 4)
            pair_corr[(v, u)] = round(corr, 4)

    weights = {i: _item_priority(by_id[i]) for i in eligible}

    # 3. Connected components
    visited = set()
    components = []
    for node in eligible:
        if node in visited:
            continue
        comp = []
        stack = [node]
        visited.add(node)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
        components.append(comp)

    selected_set = set()
    used_greedy = False

    for comp in components:
        if len(comp) == 1:
            selected_set.add(comp[0])
            continue
        if len(comp) <= 45 and len(eligible) <= 120:
            # Exact branch-and-bound weighted MIS using bitmasks
            comp.sort(key=lambda x: (-weights[x], len(adj[x]), order.index(x)))
            m = len(comp)
            pos = {nid: idx for idx, nid in enumerate(comp)}
            w = [weights[nid] for nid in comp]
            nb_mask = [0] * m
            for idx, nid in enumerate(comp):
                mask = 0
                for nb in adj[nid]:
                    mask |= (1 << pos[nb])
                nb_mask[idx] = mask
            # Suffix sum upper bound for pruning
            best_w = [-1.0]
            best_mask = [0]

            def dfs(rem_mask, cur_w, cur_mask):
                if not rem_mask:
                    if cur_w > best_w[0]:
                        best_w[0] = cur_w
                        best_mask[0] = cur_mask
                    return
                # Upper bound: sum of weights of all remaining nodes
                ub = cur_w
                tmp = rem_mask
                while tmp:
                    lsb = tmp & -tmp
                    ub += w[lsb.bit_length() - 1]
                    tmp ^= lsb
                if ub <= best_w[0] + 1e-9:
                    return
                # Pick first remaining vertex (highest weight / lowest degree)
                lsb = rem_mask & -rem_mask
                v = lsb.bit_length() - 1
                rest = rem_mask ^ lsb
                # Branch 1: include v (remove v and its neighbors)
                dfs(rest & ~nb_mask[v], cur_w + w[v], cur_mask | lsb)
                # Branch 2: exclude v (only useful if v has at least one remaining neighbor)
                if rest & nb_mask[v]:
                    dfs(rest, cur_w, cur_mask)

            dfs((1 << m) - 1, 0.0, 0)
            bm = best_mask[0]
            for idx in range(m):
                if bm & (1 << idx):
                    selected_set.add(comp[idx])
        else:
            # Greedy minimum-conflict-degree heuristic (tie-break by higher priority weight)
            used_greedy = True
            rem = set(comp)
            while rem:
                pick = min(rem, key=lambda x: (len(adj[x] & rem), -weights[x], order.index(x)))
                selected_set.add(pick)
                rem.remove(pick)
                rem -= adj[pick]

    selected = [i for i in order if i in selected_set]
    dropped = []
    for i in eligible:
        if i not in selected_set:
            confs = sorted(
                [{'with': nb, 'corr': pair_corr[(i, nb)]} for nb in adj[i] if nb in selected_set],
                key=lambda x: -abs(x['corr']),
            )
            if not confs:
                confs = sorted(
                    [{'with': nb, 'corr': pair_corr[(i, nb)]} for nb in adj[i]],
                    key=lambda x: -abs(x['corr']),
                )
            dropped.append({'id': i, 'reason': 'basket_conflict', 'conflicts': confs[:5]})

    total_mult = round(sum(float(by_id[i].get('mult') or 1.0) for i in selected if not str(by_id[i].get('route') or '').startswith('SA')), 2)
    return {
        'threshold': thr,
        'selected': selected,
        'dropped': dropped,
        'pool_conflicted': pool_conflicted,
        'method': 'greedy' if used_greedy else 'exact',
        'total_count': len(items),
        'selected_count': len(selected),
        'total_mult': total_mult,
    }


def _month_bounds(year, month):
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _add_months(year, month, delta):
    idx = year * 12 + (month - 1) + delta
    return idx // 12, (idx % 12) + 1


def date_window_preset(preset='quarter', today_est=None):
    """Compute (start_date_str, end_date_str, label) for Quarter / Month / VF 3-month sliding windows."""
    today = today_est or datetime.now(NY).date()
    y, m = today.year, today.month
    if preset == 'month':
        s, e = _month_bounds(y, m)
        return s.isoformat(), e.isoformat(), f'本月 ({y}-{m:02d})'
    if preset in ('vf0', 'vf1', 'vf2', 'vf3'):
        # BrainAuto VF 3-month sliding windows:
        # vf0: M-2..M, vf1: M-3..M-1, vf2: M-4..M-2, vf3: M-5..M-3
        shift = int(preset[2])
        sy, sm = _add_months(y, m, -(2 + shift))
        ey, em = _add_months(y, m, -shift)
        s, _ = _month_bounds(sy, sm)
        _, e = _month_bounds(ey, em)
        tag = f'M-{2+shift}至M' if shift == 0 else f'M-{2+shift}至M-{shift}'
        return s.isoformat(), e.isoformat(), f'VF {tag} ({s.isoformat()[:7]} ~ {e.isoformat()[:7]})'
    # Default: current quarter
    q_idx = (m - 1) // 3
    q_start_m = q_idx * 3 + 1
    s, _ = _month_bounds(y, q_start_m)
    _, e = _month_bounds(y, q_start_m + 2)
    return s.isoformat(), e.isoformat(), f'本季度 ({y}-Q{q_idx+1})'


def _est_date_str(iso_ts):
    if not iso_ts or iso_ts == 'UNKNOWN':
        return None
    try:
        dt = datetime.fromisoformat(str(iso_ts).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(NY).date().isoformat()
    except Exception:
        s = str(iso_ts)[:10]
        return s if len(s) == 10 and s[4] == '-' else None


def _region_sort_key(col):
    region, delay = col
    prio = REGION_PRIORITY.index(region) if region in REGION_PRIORITY else len(REGION_PRIORITY)
    return (prio, region, int(delay))


def pyramid_matrix(c, base_pyramids=None, preset='quarter', start=None, end=None, threshold=2):
    """Build a 2D Category x (Region, Delay) pyramid matrix matching BrainAuto's Home pyramid view."""
    if start and end:
        start_s, end_s, label = start[:10], end[:10], f'{start[:10]} ~ {end[:10]}'
        preset_used = 'custom'
    else:
        start_s, end_s, label = date_window_preset(preset or 'quarter')
        preset_used = preset or 'quarter'

    cols_set = set()
    cats_set = set()
    base_counts = {}

    for p in base_pyramids or []:
        if not isinstance(p, dict):
            continue
        reg = p.get('region')
        dly = p.get('delay')
        cat = p.get('category')
        cid = (cat.get('id') if isinstance(cat, dict) else str(cat or '')).strip().upper()
        if reg and dly is not None:
            col = (str(reg).upper(), int(dly))
            cols_set.add(col)
            if cid:
                cats_set.add(cid)
                base_counts[(cid, col)] = {
                    'count': int(p.get('alphaCount') or 0),
                    'useless': int(p.get('uselessCount') or p.get('useless_count') or 0),
                    'multiplier': p.get('multiplier'),
                }

    # Aggregate submitted alphas within [start_s, end_s] (America/New_York date)
    counts = {}

    def bump(cat_key, col, useless=False):
        cell = counts.setdefault((cat_key, col), {'count': 0, 'useless': 0})
        cell['count'] += 1
        if useless:
            cell['useless'] += 1

    matched_alphas = 0
    rows = c.execute(
        "select id,route,region,settings,submitted,asset from alpha where submitted is not null and submitted!='UNKNOWN'"
    ).fetchall()
    for r in rows:
        sub_day = _est_date_str(r['submitted'])
        if not sub_day or not (start_s <= sub_day <= end_s):
            continue
        asset = json.loads(r['asset'] or '{}') if r['asset'] else {}
        settings = json.loads(r['settings'] or '{}') if r['settings'] else {}
        aset = asset.get('settings') or {}
        reg = (r['region'] or aset.get('region') or settings.get('region') or '').upper()
        dly = aset.get('delay') if aset.get('delay') is not None else settings.get('delay')
        if not reg or dly is None:
            continue
        col = (reg, int(dly))
        cols_set.add(col)
        matched_alphas += 1
        is_super = (asset.get('type') == 'SUPER') or str(r['route'] or '').startswith('SA')
        inactive = bool(asset.get('status')) and asset.get('status') != 'ACTIVE'
        if is_super:
            bump('Super', col, useless=inactive)
            continue
        bump('Regular', col, useless=inactive)
        pyrs = asset.get('pyramids') or []
        pyr_cats = []
        for p in pyrs:
            if isinstance(p, dict):
                name = str(p.get('name') or '')
                parts = name.split('/')
                cat_name = parts[2].upper() if len(parts) >= 3 else str((p.get('category') or {}).get('id') if isinstance(p.get('category'), dict) else p.get('category') or '').upper()
                if cat_name:
                    pyr_cats.append(cat_name)
        pyr_cats = list(dict.fromkeys(pyr_cats))
        if not pyr_cats:
            bump('无塔Regular', col, useless=inactive)
        elif len(pyr_cats) > 2:
            bump('超过2塔Regular', col, useless=True)
            for cn in pyr_cats:
                cats_set.add(cn)
                bump(cn, col, useless=True)
        else:
            for cn in pyr_cats:
                cats_set.add(cn)
                bump(cn, col, useless=inactive)

    # Fallback: if viewing current quarter and no local submitted rows matched yet, use base_pyramids alphaCount
    used_base_fallback = False
    if matched_alphas == 0 and preset_used == 'quarter' and base_counts:
        used_base_fallback = True
        for (cid, col), val in base_counts.items():
            counts[(cid, col)] = {'count': val['count'], 'useless': val['useless']}

    columns = sorted(cols_set, key=_region_sort_key)
    # Build two-level region header spans
    region_groups = []
    for reg, dly in columns:
        if region_groups and region_groups[-1]['region'] == reg:
            region_groups[-1]['delays'].append(dly)
        else:
            region_groups.append({'region': reg, 'delays': [dly]})

    categories = PINNED_PYRAMID_ROWS + sorted(c_name for c_name in cats_set if c_name not in PINNED_PYRAMID_ROWS)
    grid_rows = []
    lit_towers = 0
    total_towers = 0
    for cat_name in categories:
        pinned = cat_name in PINNED_PYRAMID_ROWS
        cells = []
        row_total = 0
        for col in columns:
            cell = counts.get((cat_name, col))
            base = base_counts.get((cat_name, col))
            cnt = cell['count'] if cell else 0
            useless = cell['useless'] if cell else 0
            effective = max(0, cnt - useless)
            exists = bool(base is not None or cell is not None)
            if not pinned and base is not None:
                total_towers += 1
                if effective >= threshold:
                    lit_towers += 1
            row_total += cnt
            cells.append({
                'region': col[0],
                'delay': col[1],
                'count': cnt,
                'useless': useless,
                'effective': effective,
                'lit': (not pinned) and effective >= threshold,
                'exists': exists,
                'multiplier': base.get('multiplier') if base else None,
            })
        grid_rows.append({'category': cat_name, 'pinned': pinned, 'total': row_total, 'cells': cells})

    return {
        'preset': preset_used,
        'start': start_s,
        'end': end_s,
        'label': label,
        'threshold': threshold,
        'matched_alphas': matched_alphas,
        'fallback': used_base_fallback,
        'lit_towers': lit_towers,
        'total_towers': total_towers,
        'region_groups': region_groups,
        'columns': [{'region': r, 'delay': d} for r, d in columns],
        'rows': grid_rows,
    }


def genius_overview(live=None, strategy=None, fallback_board=None):
    """Merge live /consultant/summary + /consultant/boards/leader with local strategy.json."""
    live = live or {}
    summary = live.get('summary') or {}
    leader = live.get('leader') or {}
    perf = summary.get('performance') or {}
    cur = perf.get('current') or {}
    lb = summary.get('leaderboard') or fallback_board or {}
    strategy = strategy or {}
    # Only display the project's MASTER reference cohort, never global ranks.
    ranks = strategy.get('master_reference_ranks') or {}
    quarter_start = (cur.get('quarter') or {}).get('startDate') or (perf.get('currentQuarter') or {}).get('startDate')
    if quarter_start and strategy.get('quarter_start') and strategy['quarter_start'] != quarter_start:
        ranks = {}
    priorities = strategy.get('priorities') or {}

    level = perf.get('currentLevel') or lb.get('geniusLevel') or '待核'
    best_level = perf.get('bestLevel') or lb.get('bestLevel')
    quarter = (perf.get('currentQuarter') or {}).get('name') or (cur.get('quarter') or {}).get('name')

    def pick(k, default=None):
        if cur.get(k) is not None:
            return cur.get(k)
        if lb.get(k) is not None:
            return lb.get(k)
        if ranks.get(k, {}).get('value') is not None:
            return ranks[k]['value']
        return default

    # Build rich metric cards with optional previous MASTER benchmark comparison
    metric_defs = [
        ('alphaCount', 'Alpha 数量', 'int', True),
        ('pyramidCount', '金字塔数', 'int', True),
        ('operatorCount', '算子覆盖', 'int', True),
        ('operatorAvg', '平均算子数', 'float', False),
        ('fieldCount', '字段覆盖', 'int', True),
        ('fieldAvg', '平均字段数', 'float', False),
        ('communityActivity', '社区活跃', 'float', True),
        ('maxSimulationStreak', '连续模拟(天)', 'int', True),
    ]
    cards = []
    reference_ranks = {}
    for key, label, kind, higher_better in metric_defs:
        val = pick(key)
        ref = (priorities.get(key) or {}).get('previous_master_mean')
        rk = ranks.get(key) or {}
        # A changed account value no longer matches the rank in the saved board.
        if (rk.get('state', 'COMPLETE') == 'COMPLETE' and rk.get('value', val) == val
                and type(rk.get('rank')) is int and type(rk.get('population')) is int
                and 1 <= rk['rank'] <= rk['population']):
            reference_ranks[key] = rk
        else:
            rk = {}
        met = None
        gap = None
        if isinstance(val, (int, float)) and isinstance(ref, (int, float)):
            met = (val >= ref) if higher_better else (val <= ref)
            gap = round(ref - val, 2) if higher_better else round(val - ref, 2)
        cards.append({
            'key': key,
            'label': label,
            'value': val,
            'master_ref': ref,
            'lower_better': not higher_better,
            'met': met,
            'gap': gap,
            'rank': rk.get('rank'),
            'population': rk.get('population'),
            'action': (priorities.get(key) or {}).get('action'),
        })

    extras = {
        'weightFactor': leader.get('weightFactor'),
        'valueFactor': leader.get('valueFactor'),
        'dailyOsmosisRank': leader.get('dailyOsmosisRank'),
        'dataFieldsUsed': leader.get('dataFieldsUsed'),
        'submissionsCount': leader.get('submissionsCount'),
        'meanProdCorrelation': leader.get('meanProdCorrelation'),
        'meanSelfCorrelation': leader.get('meanSelfCorrelation'),
        'superAlphaSubmissionsCount': leader.get('superAlphaSubmissionsCount'),
        'combinedPowerPoolAlphaPerformance': pick('combinedPowerPoolAlphaPerformance'),
        'combinedAlphaPerformance': pick('combinedAlphaPerformance'),
        'combinedSelectedAlphaPerformance': pick('combinedSelectedAlphaPerformance'),
        'combinedOsmosisPerformance': pick('combinedOsmosisPerformance'),
    }

    return {
        'level': level,
        'best_level': best_level,
        'rank': lb.get('rank'),
        'quarter': quarter,
        'at': live.get('at') or strategy.get('observed_at'),
        'live': bool(live.get('at')),
        'reference_ranks': reference_ranks,
        'reference_at': (strategy.get('board_observed_at') or strategy.get('observed_at')) if ranks else None,
        'cards': cards,
        'extras': extras,
    }


def pnl_health(points):
    """Inspect cumulative PnL series [[date, val], ...] for flat/zero streaks and span gaps."""
    if not points or len(points) < 2:
        return {
            'status': 'EMPTY',
            'days': len(points or []),
            'max_zero_streak': 0,
            'max_same_streak': 0,
            'zero_ratio': 0.0,
            'span_years': 0.0,
            'all_zero': False,
            'issues': [],
        }

    vals = [float(p[1]) for p in points if isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[1], (int, float))]
    dates = [str(p[0])[:10] for p in points if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(vals) < 2:
        return {
            'status': 'EMPTY',
            'days': len(vals),
            'max_zero_streak': 0,
            'max_same_streak': 0,
            'zero_ratio': 0.0,
            'span_years': 0.0,
            'all_zero': False,
            'issues': [],
        }

    all_zero = all(abs(v) < 1e-9 for v in vals)
    max_same = 1
    cur_same = 1
    for i in range(1, len(vals)):
        if abs(vals[i] - vals[i - 1]) < 1e-6:
            cur_same += 1
            if cur_same > max_same:
                max_same = cur_same
        else:
            cur_same = 1

    zero_diffs = 0
    max_zero = 0
    cur_zero = 0
    for i in range(1, len(vals)):
        if abs(vals[i] - vals[i - 1]) < 1e-6:
            zero_diffs += 1
            cur_zero += 1
            if cur_zero > max_zero:
                max_zero = cur_zero
        else:
            cur_zero = 0

    zero_ratio = round(zero_diffs / max(1, len(vals) - 1), 4)
    span_years = 0.0
    start_d = dates[0] if dates else ''
    end_d = dates[-1] if dates else ''
    try:
        d0 = date.fromisoformat(start_d)
        d1 = date.fromisoformat(end_d)
        span_years = round((d1 - d0).days / 365.25, 2)
    except Exception:
        span_years = round(len(vals) / 252.0, 2)

    issues = []
    if all_zero:
        issues.append({'level': 'danger', 'code': 'ALL_ZERO', 'message': 'PnL 序列全为零，无有效收益曲线'})
    elif max_zero >= 60:
        issues.append({'level': 'danger', 'code': 'LONG_FLAT', 'message': f'存在长达 {max_zero} 个交易日的连续平盘/零变动'})
    elif max_zero >= 25:
        issues.append({'level': 'warn', 'code': 'MID_FLAT', 'message': f'存在 {max_zero} 个交易日连续平盘/零变动'})

    if not all_zero and zero_ratio >= 0.35:
        issues.append({'level': 'warn', 'code': 'HIGH_ZERO_RATIO', 'message': f'无变动交易日占比偏高（{zero_ratio * 100:.1f}%）'})

    if len(vals) >= 30 and span_years < 3.5:
        issues.append({'level': 'warn', 'code': 'SHORT_SPAN', 'message': f'有效样本跨度仅 {span_years:.1f} 年（不足 4 年）'})

    status = 'FAIL' if any(x['level'] == 'danger' for x in issues) else 'WARN' if issues else 'PASS'
    return {
        'status': status,
        'days': len(vals),
        'start': start_d,
        'end': end_d,
        'span_years': span_years,
        'max_zero_streak': max_zero,
        'max_same_streak': max_same,
        'zero_ratio': zero_ratio,
        'all_zero': all_zero,
        'issues': issues,
    }


def draft_description(alpha_row, fields_meta=None, ops_meta=None, super_snapshot=None):
    """Generate structured >=100-char submission description drafts for PPA and SuperAlpha."""
    import re
    fields_meta = fields_meta or {}
    ops_meta = ops_meta or {}
    route = str(alpha_row.get('route') or 'PPA')
    region = alpha_row.get('region') or 'GLOBAL'
    settings = alpha_row.get('settings') or {}
    if isinstance(settings, str):
        try:
            settings = json.loads(settings or '{}')
        except Exception:
            settings = {}
    universe = settings.get('universe') or 'default universe'
    delay = settings.get('delay')
    neut = settings.get('neutralization') or 'MARKET'
    decay = settings.get('decay')
    delay_txt = f'Delay-{delay}' if delay is not None else 'configured delay'

    if route.startswith('SA') or super_snapshot:
        snap = super_snapshot or {}
        sel_code = (snap.get('selection') or {}).get('code') if isinstance(snap.get('selection'), dict) else ''
        cmb_code = (snap.get('combo') or {}).get('code') if isinstance(snap.get('combo'), dict) else ''
        if not sel_code and isinstance(alpha_row.get('code'), str) and alpha_row['code'].startswith('['):
            try:
                pair = json.loads(alpha_row['code'])
                if isinstance(pair, list) and len(pair) == 2:
                    sel_code = (pair[0] or {}).get('code', '') if isinstance(pair[0], dict) else str(pair[0] or '')
                    cmb_code = (pair[1] or {}).get('code', '') if isinstance(pair[1], dict) else str(pair[1] or '')
            except Exception:
                pass
        sel_limit = settings.get('selectionLimit') or 'the configured'
        sel_handling = settings.get('selectionHandling') or 'POSITIVE'
        own_scope = 'self-authored' if route == 'SA_OWN' else 'diversified platform'
        name_draft = snap.get('name') or f"{region}_D{delay if delay is not None else 1}_{'OWN' if route == 'SA_OWN' else 'DIV'}_SA_{str(alpha_row.get('id') or '')[:5]}"
        sel_draft = (
            f"Selection focuses on {own_scope} alphas in {region} ({delay_txt}) using expression `{sel_code or 'quality-filtered pool'}`. "
            f"The {sel_handling} handling rule determines which selection scores are eligible, "
            f"with the component count capped by selectionLimit ({sel_limit})."
        )
        cmb_draft = (
            f"The combo expression `{cmb_code}` sets the weights assigned to the selected components. "
            f"These weights determine how much each component contributes to the combined {region} signal. "
            f"The simulation uses neutralization setting {neut}{f' and decay {decay}' if decay is not None else ''}."
        )
        return {
            'route': route,
            'mode': 'SA',
            'name': name_draft,
            'selection': sel_draft,
            'selection_len': len(sel_draft),
            'combo': cmb_draft,
            'combo_len': len(cmb_draft),
            'valid': len(sel_draft) >= 100 and len(cmb_draft) >= 100 and bool(name_draft.strip()),
        }

    code = str(alpha_row.get('code') or '')
    tokens = re.findall(r'\b[a-zA-Z_][a-zA-Z0-9_]*\b', code)
    # Distinguish operators (followed by '(') vs data fields
    op_set = []
    field_set = []
    for tok in dict.fromkeys(tokens):
        if re.search(rf'\b{re.escape(tok)}\s*\(', code):
            op_set.append(tok)
        elif tok.lower() not in ('true', 'false', 'nan', 'inf', 'std', 'gaussian', 'uniform', 'cauchy', 'sector', 'industry', 'subindustry', 'market', 'country', 'dense', 'min', 'max', 'mean', 'sum'):
            field_set.append(tok)

    field_descs = []
    for f in field_set[:5]:
        meta = fields_meta.get(f) or {}
        ds = meta.get('dataset') or meta.get('dataset_id')
        desc = (meta.get('description') or '').strip()
        if desc:
            field_descs.append(f"{f} ({ds + ': ' if ds else ''}{desc[:90]})")
        elif ds:
            field_descs.append(f"{f} (dataset {ds})")
        else:
            field_descs.append(f)

    op_descs = []
    for op in op_set[:6]:
        meta = ops_meta.get(op) or {}
        desc = (meta.get('description') or '').strip()
        if desc:
            op_descs.append(f"{op} ({desc[:70]})")
        else:
            op_descs.append(op)

    fields_txt = '; '.join(field_descs) if field_descs else 'the underlying cross-sectional market and fundamental signals'
    ops_txt = '; '.join(op_descs) if op_descs else 'cross-sectional normalization and time-series smoothing operators'

    idea = (
        f"Idea: Test whether differences in the signal {code} across {region} {universe} equities "
        f"({delay_txt}) predict relative returns under the {neut} neutralization setting."
    )
    data_rat = (
        f"Rationale for data used: The inputs {fields_txt} define the stock-level observations "
        f"used to compare securities in this universe."
    )
    op_rat = (
        f"Rationale for operators used: The expression uses {ops_txt} to transform the inputs "
        f"into a signal for comparing relative positions across securities."
    )
    full = f"{idea}\n\n{data_rat}\n\n{op_rat}"
    return {
        'route': route,
        'mode': 'PPA',
        'text': full,
        'length': len(full),
        'valid': len(full) >= 100,
        'fields': field_set[:10],
        'operators': op_set[:12],
    }
