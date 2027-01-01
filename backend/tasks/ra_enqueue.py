"""Validate and enqueue Hub RA request files while the shared runner is busy."""
import argparse
from contextlib import closing
from pathlib import Path
from backend.storage import storehub as s
from backend.tasks.mining_watch import eligible
from lib.runner import Store,normalize_batch,require_batch


def enqueue(paths):
    cfg=s.policy()['execution']
    pending=[]
    with s.connect() as c:
        for path in paths:
            doc=s.read(path)
            tid=doc.get('hub_task_id')
            if not tid or not doc.get('hub_actor') or doc.get('route')!='RA' or eligible(c,tid)!=doc['hub_actor']:
                raise ValueError('需要已加入调度且允许派发的 RA 任务和当前负责人')
            payload=normalize_batch(doc)
            if not payload or any(p.get('type')!='REGULAR' for p in payload):
                raise ValueError('仅接受 REGULAR 批次')
            require_batch(payload,cfg)
            meta={k:v for k,v in doc.items() if k!='simulations'}
            pending.append((payload,dict(meta,source=str(path.resolve()))))
    with closing(Store(s.STATE/'queue.sqlite3')) as db:
        return sum(db.add(payload,meta)[1] for payload,meta in pending)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths',type=Path,nargs='+')
    print('已入队表达式',enqueue(parser.parse_args().paths))
