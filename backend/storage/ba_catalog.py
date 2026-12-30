"""Read-only import of BrainAuto field snapshots into a separate Hub catalog."""
import json, sqlite3, zlib, os
from pathlib import Path
from backend.storage import storehub as s

def setup(c):
    c.execute("""create table if not exists ba_fields(
        id text,region text,delay int,universe text,dataset_id text,category text,field_type text,
        description text,user_count int,alpha_count int,updated text,primary key(id,region,delay,universe))""")
    c.execute("""create view if not exists hub_fields as select * from data_fields union all
        select b.* from ba_fields b where not exists(select 1 from data_fields d where
        d.id=b.id and d.region=b.region and d.delay=b.delay and d.universe=b.universe)""")

def sync(path=None):
    path=Path(path or os.environ.get('WQ_BA_DB',s.BASE.parent/'BrainAuto'/'wq.db')).resolve()
    if not path.is_file():return
    src=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        src.execute('begin')
        stamp=list(src.execute('select count(*),max(create_time),sum(length(data)) from dataset_field').fetchone())
        with s.connect() as c:
            setup(c)
            if s.get(c,'baStamp')==stamp:return
            c.execute('create temp table imported as select * from ba_fields where 0')
            for region,delay,universe,ds,at,raw in src.execute('select region,delay,universe,dataset_id,create_time,data from dataset_field order by create_time'):
                fields=json.loads(zlib.decompress(raw))
                batch=[]
                for f in fields:
                    cat=f.get('category') or {}
                    batch.append((f['id'],region,delay,universe,ds,cat.get('id') if isinstance(cat,dict) else cat,
                        f.get('type'),f.get('description') or '',f.get('userCount'),f.get('alphaCount'),at))
                c.executemany('insert into imported values(?,?,?,?,?,?,?,?,?,?,?)',batch)
            if not c.execute('select 1 from imported').fetchone():raise ValueError('empty BA catalog')
            c.execute('delete from ba_fields')
            c.execute('insert or replace into ba_fields select * from imported')
            s.put(c,'baStamp',stamp)
            stats=dict(c.execute('select count(*) as rows,count(distinct id) as fields from ba_fields').fetchone())
            s.put(c,'baSync',dict(stats,at=s.now()))
            return stats
    finally:src.close()

def lookup(c,names,settings):
    out={}
    for name in names:
        rows=c.execute("""select *, (region=?) as same_region,(delay=?) as same_delay,(universe=?) as same_universe
            from hub_fields where id=? and length(trim(description))>0
            order by same_region desc,same_delay desc,same_universe desc,updated desc""",
            (settings.get('region'),settings.get('delay'),settings.get('universe'),name)).fetchall()
        if not rows:continue
        row=rows[0]
        exact=all(row[k] for k in ('same_region','same_delay','same_universe'))
        if not exact and len({(r['dataset_id'],r['description'].strip()) for r in rows})>1:continue
        out[name]=dict(description=row['description'],dataset=row['dataset_id'],category=row['category'],
                       type=row['field_type'],scope=[row['region'],row['delay'],row['universe']],exact=exact)
    return out

if __name__=='__main__':print(sync())
