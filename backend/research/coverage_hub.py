from backend.platform.account_sync import *
from collections import Counter
from lib.coverage import _quarter_bounds
from lib.simulation_guard import distinct_operators

def features(code):
    if not code:return set(),set()
    d=build_quarter_inventory({'regular_rows':[{'dateSubmitted':_quarter_bounds()[1],'regular':{'code':code}}]})
    return set(d['used_fields']),set(d['used_operators'])

def load_fields(names,limit=250):
    with connect() as c:
        catalog=get(c,'catalog',{})
    for field in sorted(set(names)-set(catalog))[:limit]:
        if not re.fullmatch('[a-zA-Z0-9_]+',field):continue
        data=get_json('/data-fields/'+field)
        if data.get('id')!=field:continue
        item=dict(dataset=(data.get('dataset') or {}).get('id'),category=(data.get('category') or {}).get('id'),description=data.get('description') or '',at=now())
        with connect() as c:put(c,'catalog',{**get(c,'catalog',{}),field:item})
        time.sleep(.3)

def sync_catalog(region='USA',delay=1,universe='TOP3000',max_pages=40):
    """Batch sync datasets, data-fields, and operators into indexed SQLite tables (BrainAuto style)."""
    at=now()
    ds_rows=[];df_rows=[]
    # 1. Datasets
    offset=0
    for _ in range(max_pages):
        q=urlencode(dict(instrumentType='EQUITY',region=region,delay=delay,universe=universe,limit=50,offset=offset))
        resp=get_json('/data-sets?'+q)
        page=resp.get('results') or []
        ds_rows.extend(page)
        offset+=len(page)
        if not page or offset>=int(resp.get('count') or 0):break
        time.sleep(.2)
    # 2. Data fields
    offset=0
    for _ in range(max_pages):
        q=urlencode(dict(instrumentType='EQUITY',region=region,delay=delay,universe=universe,limit=50,offset=offset))
        resp=get_json('/data-fields?'+q)
        page=resp.get('results') or []
        df_rows.extend(page)
        offset+=len(page)
        if not page or offset>=int(resp.get('count') or 0):break
        time.sleep(.2)
    # 3. Operators (cached once)
    ops_map={}
    try:
        ops=get_json('/operators')
        if isinstance(ops,list):
            for op in ops:
                if isinstance(op,dict) and op.get('name'):
                    ops_map[op['name']]=dict(category=op.get('category'),definition=op.get('definition'),description=op.get('description') or '')
    except Exception:
        logging.warning('operators sync skipped')
    with connect() as c:
        catalog=get(c,'catalog',{}) or {}
        for d in ds_rows:
            did=d.get('id')
            if not did:continue
            cat=(d.get('category') or {}).get('id') if isinstance(d.get('category'),dict) else d.get('category')
            c.execute("insert or replace into datasets values(?,?,?,?,?,?,?,?,?,?)",
                (did,region,int(delay),universe,d.get('name') or did,cat or '',d.get('description') or '',d.get('fieldCount'),d.get('alphaCount'),at))
        for f in df_rows:
            fid=f.get('id')
            if not fid:continue
            ds=(f.get('dataset') or {}).get('id') if isinstance(f.get('dataset'),dict) else f.get('dataset')
            cat=(f.get('category') or {}).get('id') if isinstance(f.get('category'),dict) else f.get('category')
            c.execute("insert or replace into data_fields values(?,?,?,?,?,?,?,?,?,?,?)",
                (fid,region,int(delay),universe,ds or '',cat or '',f.get('type') or '',f.get('description') or '',f.get('userCount'),f.get('alphaCount'),at))
            catalog[fid]=dict(dataset=ds,category=cat,description=f.get('description') or '',at=at)
        put(c,'catalog',catalog)
        if ops_map:put(c,'operatorsCatalog',ops_map)
        event(c,'同步目录',f'{region}/D{delay}/{universe}',{'datasets':len(ds_rows),'fields':len(df_rows),'operators':len(ops_map)})
    return dict(region=region,delay=int(delay),universe=universe,datasets=len(ds_rows),fields=len(df_rows),operators=len(ops_map),at=at)

def field_lookup_map(c):
    """Merge kv['catalog'] and indexed data_fields table into {field_id: {dataset, category, description}}."""
    out=dict(get(c,'catalog',{}) or {})
    for fid,ds,cat,desc in c.execute("select id,dataset_id,category,description from data_fields"):
        cur=out.get(fid) or {}
        out[fid]=dict(dataset=ds or cur.get('dataset'),category=cat or cur.get('category'),description=desc or cur.get('description') or '')
    return out

def field_ids(c,ids):
    names=set()
    for i in ids:
        row=c.execute('select code,route from alpha where id=?',(i,)).fetchone()
        if row and not row[1].startswith('SA'):names.update(features(row[0])[0])
    return names

from backend.research.analytics import _est_date_str

def current_inventory(c):
    inv=get(c,'inventory',{}) or {}
    return inv if inv.get('quarter')==_quarter_bounds()[0] else {}

def rebuild():
    quarter,start,end=_quarter_bounds()
    rows=[]
    with connect() as c:
        at=get(c,'poolAt')
        for sub,raw in c.execute("select submitted,asset from alpha where asset is not null and submitted is not null"):
            day=_est_date_str(sub)
            if not day or not start<=day<end:continue
            asset=json.loads(raw)
            if asset.get('type')=='REGULAR' and asset.get('status')=='ACTIVE':
                rows.append(dict(asset,dateSubmitted=day))
    inv=build_quarter_inventory({'regular_rows':rows,'observed_at':at},quarter=quarter)
    counts=Counter()
    for row in rows:
        names={p['name'] for p in row.get('pyramids') or [] if p.get('name')}
        if len(names)<=2:counts.update(names)
    inv['pyramids']=dict(counts)
    inv['complete']=bool(at and (_est_date_str(at) or '')>=start and
                         (datetime.now(timezone.utc)-parse(at)).days<7 and
                         all((x.get('regular') or {}).get('code') for x in rows))
    with connect() as c:
        if get(c,'poolAt')==at and quarter==_quarter_bounds()[0]:
            put(c,'inventory',inv)
            put(c,'inventory:'+quarter,inv)

def delta(c,ids):
    inv=current_inventory(c)
    catalog=field_lookup_map(c)
    fields=set(inv.get('used_fields',[]))
    def datasets(names):return {catalog[n]['dataset'] for n in names if catalog.get(n,{}).get('dataset')}
    used=datasets(fields)
    unknown=sorted(f for f in fields if not catalog.get(f,{}).get('dataset'))
    fs=set();ops=set();pyramids=Counter();per={}
    for i in ids:
        a=c.execute('select * from alpha where id=?',(i,)).fetchone()
        if not a or a['route'].startswith('SA') or not a['code']:continue
        names,op=features(a['code'])
        fs.update(names);ops.update(op)
        settings=json.loads(a['settings'])
        raw=c.execute("select body from evidence where id=? and kind='details' and state='COMPLETE'",(i,)).fetchone()
        doc=json.loads(raw[0])['body'] if raw else json.loads(a['asset'] or '{}')
        towers={p['name'] for p in doc.get('pyramids') or [] if p.get('name')}
        inferred=not towers
        if inferred and a['region'] and settings.get('delay') is not None:
            towers={f"{a['region']}/D{settings['delay']}/{catalog[n]['category'].upper()}" for n in names if catalog.get(n,{}).get('category')}
        pyramids.update(towers)
        per[i]={'fields':sorted(names-fields),'operators':sorted(op-set(inv.get('used_operators',[]))),
                'datasets':sorted(datasets(names)-used),'pyramids':sorted(towers),'inferred':inferred}
    threshold=policy()['pyramid_completion']['min_alpha_count']
    counts=inv.get('pyramids',{})
    fresh=bool(inv.get('complete') and inv.get('quarter')==_quarter_bounds()[0] and inv.get('observed_at')==get(c,'poolAt') and time.time()-parse(inv['observed_at']).timestamp()<604800)
    missing=sorted(set(unknown)|{n for n in fs if not catalog.get(n,{}).get('dataset')})
    return dict(fields=sorted(fs-fields),operators=sorted(ops-set(inv.get('used_operators',[]))),
                datasets=sorted(datasets(fs)-used),pyramids=sorted(k for k,n in pyramids.items() if counts.get(k,0)<threshold<=counts.get(k,0)+n),
                missing=missing,per=per,fresh=fresh,threshold=threshold,used=sorted(used),at=inv.get('observed_at'))
