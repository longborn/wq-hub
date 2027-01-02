"""Bounded, local RA feedback. Agent chooses direction; Hub validates the review."""
from contextlib import closing
from functools import lru_cache
import json
import sqlite3
from fastapi import HTTPException
from backend.storage import storehub as s

INTERVAL = 200
BUFFER = 200


def setup(c):
    c.execute("""create table if not exists task_family(
        task_id text,id text,family text,primary key(task_id,id))""")
    c.execute('create index if not exists family_alpha on task_family(id)')


@lru_cache(maxsize=512)
def local_family(path,tid,batch):
    if not batch or len(batch)!=64 or not path.is_file():return None
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
        row=db.execute("select metadata from batches where key=?",(batch,)).fetchone()
    meta=json.loads(row[0]) if row else {}
    return meta.get('family') if meta.get('hub_task_id')==tid else None


def record(c,t,i,batch,family=None):
    if not json.loads(t['body']).get('acceptance',{}).get('dispatch_until'):return
    try:
        family=local_family(s.STATE/'queue.sqlite3',t['id'],batch) or family
    except (sqlite3.Error,ValueError):
        pass
    if isinstance(family,str) and family.strip():
        c.execute("insert or ignore into task_family values(?,?,?)",(t['id'],i,family[:160]))


def summary(c,tid,reported,details=()):
    scores={x['id']:x.get('raScorePass') for x in details}
    c.create_function('ra_pass',1,scores.get)
    previous=s.get(c,'miningReview:'+tid,{})
    start=previous.get('reported',0)
    new=reported-start
    # A migrated task can keep one buffer in flight during its first review.
    due_at=start+INTERVAL
    limit=max(due_at,previous.get('baseline',0))+BUFFER
    execution=s.policy()['execution']
    def credit(n):
        if n is None or n>execution['max_distinct_operators']:
            return 0
        return 100-s.operator_penalty(n,execution)
    c.create_function('genius_credit',1,credit)
    rows=c.execute("""select family,count(*),max(sh),max(fit),sum(hit),sum(near),min(sh),
        sum(case when pc>=.7 then 1 else 0 end),sum(hit*genius_credit(ops_count)),sum(ra_pass(id)),sum(ra_pass(id)=0)
        from (select coalesce(f.family,'待关联') family,a.id,a.sh,a.fit,o.pc,a.ops_count,
          (a.sh>=? and a.fit>=1) hit,(a.sh>=1.25 and a.fit>=.75) near
          from task_result tr join alpha a using(id)
          left join task_family f on f.task_id=tr.task_id and f.id=tr.id
          left join pc_outcome o on o.id=a.id and o.route='RA'
          where tr.task_id=? order by tr.rowid desc limit ?)
        group by family""",(s.policy()['project_gates']['RA']['sharpe_min'],tid,min(max(new,INTERVAL),1000) if previous.get("reported") else reported))
    groups=[]
    for family,n,sh,fit,hits,near,low,pc,points,passed,below in rows:
        if sh is None or fit is None:action='补指标'
        elif passed:action='过线，优先复核独立性'
        elif below and below>=hits:action='低分，优先简化或更换机制'
        elif hits:action='核查历史及PC，验证邻域'
        elif near:action='小步扩窗并验证稳定性'
        elif low<=-1.25:action='抽样反向验证'
        elif n>=20 and sh<1:action='暂停原模板，换机制'
        else:action='补探或换字段'
        groups.append(dict(family=family,n=n,peak=sh,fitnessMax=fit,hits=hits or 0,
                           scorePass=passed or 0,below=below or 0,adjustedHits=(points or 0)/100,near=near or 0,pcFail=pc,action=action))
    groups.sort(key=lambda x:(-x['scorePass'],-x['adjustedHits'],-x['hits'],-x['near'],-x['n'],x['family']))
    return dict(reported=reported,new=new,due=new>=INTERVAL,interval=INTERVAL,
                remaining=max(0,limit-reported),blocked=reported>=limit,
                sample=sum(g['n'] for g in groups),groups=groups[:30],
                last=previous.get('plan'),lastActor=previous.get('actor'))


def review(c,tid,actor,plan):
    if not isinstance(plan,dict):raise HTTPException(422,'需要结构化 mining_review')
    n=c.execute('select count(*) from task_result where task_id=?',(tid,)).fetchone()[0]
    at=plan.get('reported')
    previous=s.get(c,'miningReview:'+tid,{}).get('reported',0)
    if type(at)!=int or not previous<at<=n or n-at>BUFFER:
        raise HTTPException(409,'请按 task_progress 最新回执数复盘')
    if not all(isinstance(plan.get(k),str) and 4<=len(plan[k].strip())<=600
               for k in ('evidence','change','next')):
        raise HTTPException(422,'请说明实测依据、方向调整和下一轮验证方法')
    family=plan.get('family')
    window=n if previous==0 else 1000
    if not isinstance(family,str) or not c.execute(
        """select 1 from (select coalesce(f.family,'待关联') family from task_result tr
          left join task_family f using(task_id,id) where tr.task_id=?
          order by tr.rowid desc limit ?) where family=?""",(tid,window,family)).fetchone():
        raise HTTPException(422,'请引用最近回执中的家族')
    c.execute("update task_score set summary=json_remove(summary,'$.validated') where task_id=?",(tid,))
    s.put(c,'miningReview:'+tid,dict(reported=at,actor=actor,at=s.now(),plan=plan))
