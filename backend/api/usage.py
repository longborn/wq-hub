"""Local UI counts, keyed exclusively by the installed build's catalogue."""
import json
from datetime import datetime,timedelta,timezone
from functools import lru_cache
from fastapi import HTTPException,Request
from backend.storage import storehub as s
from backend.api.hub import app


@lru_cache(maxsize=2)
def catalogue(path,stamp):
    return json.loads(path.read_bytes())


def controls(req):
    if getattr(req.state,'agent',False):
        raise HTTPException(403,'仅限本机界面')
    path=s.BASE/'dist'/'usage.json'
    if not path.exists():
        raise HTTPException(503,'请构建前端以生成操作清单')
    return catalogue(path,path.stat().st_mtime_ns)


@app.post('/api/usage')
def record_usage(req:Request,b:dict):
    items=controls(req)
    rows=b.get('rows')
    if not isinstance(rows,list) or len(rows)>400:
        raise HTTPException(422,'无效统计批次')
    at=s.now()
    values=[]
    for row in rows:
        if not isinstance(row,list) or len(row)!=4:continue
        key,context,metric,n=row
        if not all(isinstance(x,str) for x in (key,context,metric)):continue
        if key not in items or context not in items or items[context]['kind'] not in ('页面','分栏','弹窗'):continue
        if metric not in ('visit','seen','click','ok','fail') or type(n)!=int or not 1<=n<=10000:continue
        values.append((at,key,context,metric,n))
    if values:
        with s.connect() as c:
            c.executemany('insert into ui_usage values(?,?,?,?,?)',values)
    return {'accepted':len(values)}


@app.get('/api/usage')
def usage_report(req:Request,days:int=7):
    items=controls(req)
    if days not in (1,7,30):raise HTTPException(422,'请选择 1、7 或 30 天')
    cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat(timespec='seconds')
    result={k:dict(v,id=k,visit=0,click=0,seen=0,ok=0,fail=0,last='',contexts={}) for k,v in items.items()}
    with s.connect() as c:
        first=c.execute('select min(at) from ui_usage').fetchone()[0]
        for k,ctx,metric,n,last in c.execute("""select control,context,metric,sum(n),max(at)
                from ui_usage where at>=? group by control,context,metric""",(cutoff,)):
            if k not in result:continue
            row=result[k]
            row[metric]+=n
            if metric in ('visit','click'):
                row['last']=max(last,row['last'])
            if metric in ('seen','click') and ctx in items:
                counts=row['contexts'].setdefault(items[ctx]['label'],dict(seen=0,click=0))
                counts[metric]+=n
    return dict(first=first,cutoff=cutoff,items=list(result.values()))
