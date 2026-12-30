"""Mining-time cursor and append-only local screening history."""
import json
from collections import Counter
from backend.storage import storehub as store


def setup(c):
    c.execute("create index if not exists alpha_mined on alpha(julianday(created))")
    c.execute("""create table if not exists screen_log(
        seq integer primary key,id text,at text,mode text,reason text,body text)""")
    c.execute("create index if not exists screen_log_id on screen_log(id,seq)")
    c.execute("""create table if not exists screen_current(
        id text primary key,first_at text,last_at text,reason text,group_key text)""")
    c.execute("create index if not exists screen_group on screen_current(group_key)")
    c.execute("create table if not exists screen_arrival(id text primary key)")
    c.execute("""create trigger if not exists screen_arrived after insert on screen_snapshot
        when not exists(select 1 from screen_current where id=new.id)
        or exists(select 1 from screen_current where id=new.id and reason='failed_or_incomplete')
        begin insert or ignore into screen_arrival values(new.id); end""")
    if store.get(c,'screenCursor') is None and store.get(c,'screenStats') is not None:
        # Preserve the previous full run, including ties at the initial boundary.
        latest=latest_time(c)
        at=store.now()
        c.execute("""insert into screen_log(id,at,mode,reason,body)
            select id,?,'baseline',reason,body from screen_audit union all
            select id,?,'baseline',phase,'{}' from screen_result where id not in (select id from screen_audit)""",(at,at))
        c.execute("""insert or ignore into screen_current
            select id,null,null,reason,null from screen_log where mode='baseline'""")
        c.execute("""insert or ignore into screen_current select id,null,null,'baseline',null
            from alpha where julianday(created)=julianday(?)""",(latest,))
        for i,route,region,settings,mechanism in c.execute("""select a.id,a.route,a.region,a.settings,
                json_extract(s.body,'$.mechanism') from screen_audit s join alpha a using(id)"""):
            if mechanism:
                st=json.loads(settings)
                key=store.js([route,region,st.get('delay'),st.get('neutralization'),mechanism])
                c.execute('update screen_current set group_key=? where id=?',(key,i))
        store.put(c,'screenCursor',latest)
    if not store.get(c,'screenRetireLogV1'):
        c.execute("""insert into screen_log(id,at,mode,reason,body)
            select target,at,'retire','RETIRED',body from events
            where kind='Alpha淘汰' order by seq""")
        store.put(c,'screenRetireLogV1',True)


def latest_time(c):
    row=c.execute("""select created from alpha where julianday(created) is not null
                     order by julianday(created) desc limit 1""").fetchone()
    return row[0] if row else ''


def prepare(c,full):
    c.execute('create temp table work(id text primary key)')
    cursor=store.get(c,'screenCursor','')
    latest=latest_time(c)
    if full:
        c.execute("""insert into work select id from alpha where sh>=1 or meta is not null
            union select id from screen_result union select id from screen_audit union select id from screen_current""")
    else:
        # Creation time can precede the cursor by hours when a batch arrives late.
        c.execute('insert into work select id from screen_arrival')
        # Track IDs at the boundary too: several simulations can finish in one second.
        c.execute("""insert or ignore into work select a.id from alpha a
            where julianday(a.created)>=coalesce(julianday(?),0)
            and julianday(a.created)<=julianday(?)
            and not exists(select 1 from screen_current s where s.id=a.id)""",(cursor,latest))
        c.execute("""insert or ignore into work select s.id from screen_audit s
            join screen_current sc using(id) join alpha a using(id)
            join pc_outcome o on o.id=json_extract(s.body,'$.against')
            where s.reason='correlated' and o.discarded and o.at>=sc.last_at
            and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','SUBMITTED','PARKED')""")
        c.execute("""insert or ignore into work select s.id from screen_audit s
            join alpha a using(id) where s.reason='overlap_unknown'
            and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','SUBMITTED','PARKED')
            and exists(select 1 from json_each(s.body,'$.missingRefs') m
                left join evidence e on e.id=m.value and e.kind='pnl'
                left join pc_outcome o on o.id=m.value
                where e.state='COMPLETE' or o.discarded)""")
        c.execute("""insert or ignore into work select s.id from screen_audit s
            join alpha a using(id) where s.reason='missing_records'
            and a.submitted is null and coalesce(a.stage,'') not in ('RETIRED','SUBMITTED','PARKED')
            and exists(select 1 from json_each(s.body,'$.missing') m join evidence e
                on e.id=s.id and e.kind=m.value where e.state='COMPLETE' and e.body is not null)""")
    return latest,c.execute('select count(*) from work').fetchone()[0]


def save(c,mode,at,reasons,results,audits,keys):
    phases={r[0]:r[3] for r in results}
    records=[]
    current=[]
    for i,stage,submitted in c.execute('select id,stage,submitted from alpha where id in (select id from work)'):
        audit=audits.get(i,{})
        reason=('SUBMITTED' if submitted else stage if stage in ('SUBMITTED','PARKED','RETIRED')
                else audit.get('reason') or phases.get(i) or reasons.get(i,'below_floor'))
        records.append((i,at,mode,reason,store.js(audit or dict(phase=phases.get(i)))))
        current.append((i,at,at,reason,keys.get(i)))
    c.executemany('insert into screen_log(id,at,mode,reason,body) values(?,?,?,?,?)',records)
    c.execute('delete from screen_arrival where id in (select id from work)')
    c.executemany("""insert into screen_current values(?,?,?,?,?) on conflict(id) do update set
        first_at=coalesce(screen_current.first_at,excluded.first_at),last_at=excluded.last_at,reason=excluded.reason,group_key=excluded.group_key""",current)


def totals(c,stats):
    counts=Counter(dict(c.execute('select reason,count(*) from screen_audit group by reason')))
    stats.update(families=sum(counts.values()),screened=counts['passed'],reasons=dict(counts),
        pending=sum(counts[k] for k in ('missing_records','history_unknown','ppa_review','overlap_unknown')),
        included=c.execute('select count(*) from screen_result').fetchone()[0])
