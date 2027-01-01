import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from backend.api import actions
from backend.storage import storehub as s
from backend.tasks.ra_pool import Scheduler


class PoolTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for k,v in dict(DB=Path(tmp.name)/'test.sqlite',DATA=Path(tmp.name),SOURCE=Path(tmp.name),
                        policy=lambda:{'execution':{'max_inflight_batches':8}}).items():
            p=patch.object(s,k,v)
            p.start()
            self.addCleanup(p.stop)
        s.setup()
        self.client=TestClient(actions.app,headers={'x-hub':actions.token})
        self.rows=[]
        with s.connect() as c:
            for tid in ('one','two','three'):
                c.execute("insert into task values(?,?,'ACTIVE','worker',1,?,?,0)",
                          (tid,tid,s.now(),s.js(dict(acceptance=dict(route='RA')))))
                for n in range(10):
                    self.rows.append(dict(metadata=s.js(dict(hub_task_id=tid,hub_actor='worker',route='RA')),
                                          key=tid+str(n),state='QUEUED',location=None,next_at=0))
        self.pool=Scheduler()

    def change(self,tid,n,status=200):
        res=self.client.post('/api/ra-pool',json=dict(id=tid,owner='worker',floor=n))
        self.assertEqual(res.status_code,status)

    def pick(self,rows,active=()):
        return [r['key'] for r in self.pool.choose([r for r in rows if r['key'] not in active],
                                                   rows,set(active),set(),8)]

    def test_live(self):
        self.change('one',4)
        self.change('two',2)
        self.change('three',3,409)
        self.change('three',2)
        self.assertEqual(self.pick(self.rows[:10]),['one'+str(i) for i in range(8)])
        self.assertEqual(sorted(k[:-1] for k in self.pick(self.rows)),['one']*4+['three']*2+['two']*2)
        self.change('one',0)
        self.change('two',6)
        active=['one'+str(i) for i in range(7)]
        self.assertEqual(self.pick(self.rows,active),['two0'])
        self.change('two',-1)
        self.assertEqual(self.pick(self.rows,active),['three0'])

    def test_receipts_and_scope(self):
        self.change('one',0)
        self.change('two',0)
        with s.connect() as c:
            c.execute("insert into task_batch_slot values('one','one0',1,0)")
        self.rows[1]['state']='UNCERTAIN'
        self.rows[2]['metadata']=self.rows[2]['metadata'].replace('worker','former')
        picked=self.pick(self.rows)
        self.assertEqual(sum(k.startswith('one') for k in picked),4)
        self.assertFalse({'one0','one1','one2'} & set(picked))
        self.rows[0].update(state='RUNNING',location='receipt')
        picked=self.pool.choose(self.rows,self.rows,set(),{'one'},8)
        self.assertEqual([r['key'] for r in picked],['one0']+['two'+str(i) for i in range(7)])

    def test_shared_runner(self):
        import inspect
        from lib import runner
        if 'hub_scheduler' not in inspect.signature(runner.run).parameters:
            self.skipTest('Install RA runner hooks for integration test')
        self.change('one',1)
        self.change('two',1)
        db=runner.Store(s.DATA/'queue.sqlite3')
        self.addCleanup(db.close)
        for row in (self.rows[0],self.rows[10],self.rows[20]):
            db.db.execute("insert into batches(key,payload,metadata,state) values(?,?,?,'QUEUED')",
                          (row['key'],s.js([dict(type='REGULAR')]),row['metadata']))
        db.db.commit()
        calls=[]
        def execute(row,store,client,budget,stop,cfg,output):
            key=row['key']
            (output/(key+'.json')).write_text(s.js(dict(alpha_results=[])))
            store.set(key,state='COMPLETE')
        def dispatch(row,action,*args):
            calls.append((row['key'],action))
            return True
        with patch.object(runner,'execute_batch',execute),patch.object(runner,'hub_dispatch',dispatch), \
             patch.object(runner,'block_invalid_batch',return_value=False),patch('builtins.print'):
            runner.run(db,None,dict(max_inflight_batches=8,quota_reserve=0,summary_seconds=60),
                       s.DATA,None,2,simulation_type='REGULAR',hub_scheduler=self.pool)
        self.assertEqual(calls[:2],[('one0','reserve'),('two0','reserve')])
        self.assertCountEqual(calls[2:],[('one0','results'),('two0','results')])
        self.assertEqual([r['key'] for r in db.active_rows()],['three0'])
        for tid in ('one','two'):
            self.assertTrue((s.SOURCE/'runs'/tid/'results_resume'/(tid+'0.json')).exists())
