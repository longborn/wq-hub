"""Observe Hub-bound batches and resume opted-in regular queues only."""
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from backend.storage import storehub as s


def eligible(c,tid):
    row=c.execute("""select owner,body from task where id=? and state='ACTIVE'
        and mirror=0""",(tid,)).fetchone()
    if not row or not row['owner'] or not s.valid(tid):return
    score=c.execute('select summary from task_score where task_id=?',(tid,)).fetchone()
    if score and (json.loads(score[0]).get('feedback') or {}).get('blocked'):return
    rule=json.loads(row['body']).get('acceptance') or {}
    until=rule.get('dispatch_until')
    if (rule.get('route')=='RA' and (not until or datetime.fromisoformat(until).timestamp()>time.time())
            and s.get(c,'resumeRunner:'+tid)==row['owner']):
        return row['owner']


def rate_limited(row):
    return (row['state']=='QUEUED' and row.get('reason')=='Concurrency/rate limit'
            and not row.get('location') and not row.get('booked_day')
            and 0 < (row.get('next_at') or 0) <= time.time())


def retry_reservation(c,tid,actor,slot,n):
    """Reuse a slot once per confirmed 429; never replay an ambiguous POST."""
    path=s.STATE/'queue.sqlite3'
    if slot['received'] or slot['n']!=n or not path.is_file():return False
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        db.row_factory=sqlite3.Row
        row=db.execute('select * from batches where key=?',(slot['batch'],)).fetchone()
    if not row or not rate_limited(dict(row)):return False
    meta=json.loads(row['metadata'])
    if (meta.get('hub_task_id'),meta.get('hub_actor'),meta.get('route'))!=(tid,actor,'RA'):return False
    if len(json.loads(row['payload']))!=n:return False
    key='rateRetry:'+tid+':'+slot['batch']
    if s.get(c,key)==row['next_at']:return False
    s.put(c,key,row['next_at'])
    s.event(c,'限流后复用预留',tid,dict(batch=slot['batch'],n=n))
    return True


def scoped(rows,tid,owner,reserved):
    keys=set()
    for row in rows:
        meta=json.loads(row['metadata'])
        if (meta.get('hub_task_id'),meta.get('hub_actor'),meta.get('route'))!=(tid,owner,'RA'):continue
        if row['state']=='QUEUED' and not row['location'] and (row['key'] not in reserved or rate_limited(row)):
            if (row['next_at'] or 0)>time.time():continue
        elif not (row['state'] in ('RUNNING','FETCH_PENDING') and row['location'] and row['key'] in reserved):
            continue
        keys.add(row['key'])
    return keys


def resume():
    import workflow as wf
    from lib.common import ProcessLock
    from backend.tasks.ra_pool import Scheduler,board

    class PoolStore(wf.Store):
        def active_rows(self):
            # Keep recovery, retries and queue statistics within opted-in tasks.
            with s.connect() as c:
                owners={(t['id'],t['owner']) for t in board(c)['items'] if t['enabled']}
            result=[]
            for row in super().active_rows():
                meta=json.loads(row['metadata'])
                if meta.get('route')=='RA' and (meta.get('hub_task_id'),meta.get('hub_actor')) in owners:
                    result.append(row)
            return result

    with ProcessLock(wf.LOCK):
        db=PoolStore(wf.DB)
        try:
            cfg=wf.policy()
            execution=cfg['execution']
            scheduler=Scheduler()
            rows=db.active_rows()
            due=[r for r in rows if r['state'] in ('QUEUED','RUNNING','FETCH_PENDING')
                 and r['next_at']<=time.time() and all(p.get('type')=='REGULAR' for p in json.loads(r['payload']))]
            if not scheduler.choose(due,rows,set(),set(),execution['max_inflight_batches']):return
            scheduler.last=None
            client=wf.Client(execution['request_timeout_seconds'])
            client.login()
            cache={}
            def refresh():
                for folder in scheduler.folders:
                    for path in folder.glob('*.json'):
                        stamp=path.stat().st_mtime_ns
                        if path not in cache or cache[path][0]!=stamp:
                            cache[path]=(stamp,wf.read_json(path))
                if cache:
                    docs=[(k,v[1]) for k,v in cache.items()]
                    wf.atomic_json(s.SOURCE/'runs/shortlist_ra.json',wf.screen_report(docs,'RA',cfg))
            result=wf.run(db,client,execution,s.SOURCE/'runs',execution['daily_target'],
                          execution['max_inflight_batches'],simulation_type='REGULAR',hub_scheduler=scheduler,on_results=refresh)
            wf.atomic_json(s.SOURCE/'runs/summary.json',dict(observed_at=s.now(),**result))
        finally:db.close()


def processes():
    import psutil
    found={}
    for p in psutil.process_iter(['name']):
        if not (p.info['name'] or '').lower().startswith('python'):continue
        try:
            args=p.cmdline()
            if not any(Path(x).name in ('workflow.py','mining_watch.py','backend.tasks.mining_watch') for x in args):continue
            if '--ra-pool' in args:found['pool']=p.pid
            if 'run' in args and '--execute' in args or '--resume' in args:
                for x in args:
                    for part in Path(x).parts:
                        if part.startswith('T-') and s.valid(part):found[part]=p.pid
        except (OSError,psutil.Error):continue
    return found


def observe():
    with s.connect() as c:
        tasks=[dict(x) for x in c.execute("""select id,owner from task where state='ACTIVE'
            and mirror=0 and json_extract(body,'$.acceptance.route')='RA'""")]
        enabled={t['id'] for t in tasks if eligible(c,t['id'])}
    if not tasks:return []
    live=processes()
    result=[]
    with closing(sqlite3.connect((s.STATE/'queue.sqlite3').as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        for task in tasks:
            tid=task['id']
            rows=db.execute("""select state,count(*),max(unixepoch(updated)),min(next_at)
                from batches where state in ('RUNNING','SUBMITTING','QUEUED','FETCH_PENDING','UNCERTAIN','PAUSED_QUOTA')
                and json_extract(metadata,'$.hub_task_id')=? and json_extract(metadata,'$.hub_actor')=?
                group by state""",(tid,task['owner'])).fetchall()
            counts={state:n for state,n,_,_ in rows}
            running=counts.get('RUNNING',0)+counts.get('SUBMITTING',0)
            queued=counts.get('QUEUED',0)
            fetch=counts.get('FETCH_PENDING',0)
            pid=live.get(tid) or (live.get('pool') if tid in enabled else None)
            stamp=max((at or 0 for state,_,at,_ in rows if state in ('RUNNING','SUBMITTING')),default=0)
            stalled=running and time.time()-stamp>900
            if stalled:label='执行停滞' if pid else '执行器失联'
            elif pid:label='挖掘中' if running else '执行器在线'
            elif running:label='执行器失联'
            elif queued or fetch:label='等待执行器'
            elif counts.get('PAUSED_QUOTA'):label='额度暂停'
            elif counts.get('UNCERTAIN'):label='待核实回执'
            else:label='等待新批次'
            due=any(state in ('RUNNING','FETCH_PENDING') or state=='QUEUED' and (due or 0)<=time.time()
                    for state,_,_,due in rows)
            result.append(dict(id=tid,label=label,pid=pid,running=running,queued=queued,fetch=fetch,
                auto=tid in enabled,due=due,at=s.now()))
    return result


_heartbeat=()


def status():
    rows=[dict(row) for row in _heartbeat]
    for row in rows:
        if time.time()-datetime.fromisoformat(row['at']).timestamp()>90:
            row.update(label='心跳超时',pid=None)
    return rows


def worker():
    global _heartbeat
    retry=0
    while os.getenv('WQ_OFFLINE')!='1':
        try:
            rows=observe()
            # A heartbeat describes this server process, not durable task state.
            # Publish the whole snapshot without competing with batch receipts.
            _heartbeat=tuple(rows)
            if not any(r['auto'] and r['due'] for r in rows):retry=0
            if any(r['pid'] for r in rows):rows=[]
            for row in rows:
                tid=row['id']
                if row['pid'] or not row['auto'] or not row['due']:continue
                if time.monotonic()<retry:break
                retry=time.monotonic()+60
                path=s.BASE/'logs'/('resume-'+tid+'.log')
                path.parent.mkdir(exist_ok=True)
                with path.open('ab') as log:
                    proc=subprocess.Popen([sys.executable,'-X','utf8','-u','-m','backend.tasks.mining_watch','--ra-pool'],
                        cwd=s.BASE,stdout=log,stderr=log,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                with s.connect() as c:s.event(c,'执行器续接',tid,dict(pid=proc.pid))
                break
        except Exception:logging.exception('挖掘心跳')
        time.sleep(5)


if __name__=='__main__' and sys.argv[1:2]==['--ra-pool'] and os.getenv('WQ_OFFLINE')!='1':
    os.chdir(s.SOURCE)
    resume()
