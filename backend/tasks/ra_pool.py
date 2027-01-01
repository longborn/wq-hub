"""Live per-task guarantees for the single REGULAR runner."""
import json
from collections import Counter, defaultdict, deque
from fastapi import HTTPException
from backend.storage import storehub as s


def board(c):
    cap=min(8,s.policy()['execution']['max_inflight_batches'])
    items=[]
    for row in c.execute("""select id,title,owner from task where mirror=0 and state='ACTIVE'
            and json_extract(body,'$.acceptance.route')='RA' and owner!='' order by id"""):
        tid=row['id']
        enabled=s.get(c,'resumeRunner:'+tid)==row['owner']
        items.append(dict(row,enabled=enabled,floor=s.get(c,'raFloor:'+tid,0) if enabled else 0))
    return dict(cap=cap,items=items,total=sum(t['floor'] for t in items))


def change(c,b):
    data=board(c)
    t=next((t for t in data['items'] if t['id']==b.get('id')),None)
    if not t or t['owner']!=b.get('owner'):
        raise HTTPException(409,'任务或负责人已变化，请刷新')
    n=b.get('floor')
    if type(n)!=int or not -1<=n<=data['cap']:
        raise HTTPException(422,'并发档位无效')
    if n>t['floor'] and data['total']-t['floor']+n>data['cap']:
        raise HTTPException(409,'保底总和超过上限，请先调低其他任务')
    tid=t['id']
    s.put(c,'resumeRunner:'+tid,t['owner'] if n>=0 else None)
    s.put(c,'raFloor:'+tid,max(n,0))
    s.event(c,'RA 并发调整',tid,dict(floor=n))
    return board(c)


def allocate(groups,floors,busy,free,last):
    """Fill deficits first, then equalize borrowed slots; rotate ties."""
    order=list(groups)
    if last in order:
        i=order.index(last)+1
        order=order[i:]+order[:i]
    result=[]
    while free>0 and order:
        def priority(k):
            gap=busy[k]-floors[k]
            return (gap>=0,gap)
        tid=min(order,key=priority)
        result.append(groups[tid].popleft())
        busy[tid]+=1
        last=tid
        order.remove(tid)
        if groups[tid]:order.append(tid)
        free-=1
    return result,last


class Scheduler:
    def __init__(self):
        self.last=None
        self.folders=set()

    def folder(self,row):
        tid=json.loads(row['metadata'])['hub_task_id']
        if not s.valid(tid):raise ValueError('Invalid task')
        path=s.SOURCE/'runs'/tid/'results_resume'
        path.mkdir(parents=True,exist_ok=True)
        self.folders.add(path)
        return path

    def choose(self,candidates,rows,active,paused,cap):
        from backend.tasks.mining_watch import eligible,scoped
        if len(active)>=cap:return []
        groups=defaultdict(deque)
        busy=Counter()
        fetch=[]
        by_task=defaultdict(list)
        for row in candidates:
            by_task[json.loads(row['metadata']).get('hub_task_id')].append(row)
        floors={}
        for row in rows:
            if row['key'] in active:
                busy[json.loads(row['metadata']).get('hub_task_id')]+=1
        with s.connect() as c:
            for t in board(c)['items']:
                tid=t['id']
                if not t['enabled'] or tid not in by_task:continue
                floors[tid]=t['floor']
                post=tid not in paused and eligible(c,tid)
                reserved={r[0] for r in c.execute('select batch from task_batch_slot where task_id=?',(tid,))}
                keys=scoped(by_task[tid],tid,t['owner'],reserved)
                for row in by_task[tid]:
                    if row['key'] not in keys:continue
                    if row['location']:fetch.append(row)
                    elif post:groups[tid].append(row)
        chosen,self.last=allocate(groups,floors,busy,cap-len(active)-len(fetch),self.last)
        return fetch+chosen
