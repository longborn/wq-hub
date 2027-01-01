import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient
from backend.api import actions
from backend.storage import storehub as store
from backend.platform import verification
from backend.tasks import work_queue as queue


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        for obj,k,v in [(store,'DB',root/'hub.sqlite'),(store,'STATE',root),(queue,'workflows',lambda:[]),
                        (verification,'_inflight',set())]:
            p=patch.object(obj,k,v);p.start();self.addCleanup(p.stop)
        store.setup()
        self.client=TestClient(actions.app,headers={'x-hub':actions.token})

    def test_pool_recheck_crosses_pages_without_basket(self):
        with store.connect() as c:
            for n in range(54):
                i=f'MOCK{n:03d}'
                route='RA' if n<51 else 'SA_NOT_OWN'
                c.execute("insert into alpha(id,route,region) values(?,?,'USA')",(i,route))
                c.execute("insert into screen_result values(?,?,1,'CORRELATED')",(i,i))
                c.execute("insert into pc_outcome values(?,?,.3,?,null,null,0)",(i,route,store.now()))
            c.execute("update alpha set stage='RETIRED' where id='MOCK053'")
        with patch.object(actions,'returns',return_value={}):
            response=self.client.post('/api/checks',json=dict(mode='pool'))
            self.assertEqual(response.json()['queued'],53)
            self.assertEqual(self.client.post('/api/checks',json=dict(mode='pool')).json()['queued'],0)
        with store.connect() as c:
            self.assertFalse(c.execute('select 1 from basket').fetchone())
            self.assertFalse(c.execute("select 1 from jobs where kind='pc' or id='MOCK053'").fetchone())
            self.assertEqual(c.execute("select count(*) from jobs where kind='check'").fetchone()[0],53)
            self.assertTrue(store.get(c,'saPending:MOCK051')['full'])
            for i,result in [('MOCK001','FAIL'),('MOCK002','PASS')]:
                verification.finish_recheck(c,i,[dict(name='SELF_CORRELATION',result=result)],store.get(c,'basketReview:'+i))
            self.assertEqual([x[0] for x in c.execute("select id from jobs where kind='pc'")],['MOCK002'])

    def test_pc_window_and_discard(self):
        from datetime import timedelta, timezone
        clock=datetime.now(timezone.utc)
        for age in (29,31):
            at=(clock-timedelta(days=age)).isoformat()
            self.assertEqual(verification.current_evidence('pc',at,store.now()),age==29)
            self.assertFalse(verification.current_evidence('check',at,''))
        with store.connect() as c:
            i='MOCKPC'
            c.execute("insert into alpha(id,route) values(?,'RA')",(i,))
            c.execute('insert into basket values(?,1)',(i,))
            for value in (.25,.7,.2):
                verification.cache_check_pc(c,i,[dict(name='PROD_CORRELATION',value=value,result='PASS' if value<.7 else 'FAIL')],store.now())
                verification.route_pc(c,i)
                verification.enqueue(c,i,kinds=['pc'])
                self.assertFalse(c.execute("select 1 from jobs where kind='pc' and state='QUEUED'").fetchone())
            self.assertEqual(tuple(c.execute('select pc,discarded from pc_outcome').fetchone()),(.7,1))
            self.assertFalse(c.execute('select 1 from basket').fetchone())

    def test_basket_peers(self):
        from backend.platform.operator_ui import discard_basket_peers
        with store.connect() as c:
            for n,i in enumerate(['ANCHOR','PEER','SHORT','NEG','OTHER','POWER']):
                c.execute('insert into alpha(id,region,route) values(?,?,?)',
                          (i,'EUR' if i=='OTHER' else 'USA','PPA' if i=='POWER' else 'RA'))
                if n:c.execute('insert into basket values(?,?)',(i,n))
            def pnl(c,i):
                return {k:-k if i=='NEG' else k for k in range(29 if i=='SHORT' else 40)}
            with patch.object(actions,'returns',side_effect=pnl):
                discard_basket_peers(c,'ANCHOR')
            self.assertEqual({x[0] for x in c.execute('select id from basket')},{'SHORT','NEG','OTHER','POWER'})
            self.assertEqual(store.get(c,'rejectedSC:PEER')['other'],'ANCHOR')

    def test_sc_gate_waits_for_every_peer_and_rechecks_new_pool(self):
        v=verification
        with store.connect() as c:
            for n,i in enumerate(['LEFT1','LEFT2']):
                c.execute("insert into alpha(id,region,route) values(?,'USA','RA')",(i,))
                c.execute('insert into basket values(?,?)',(i,n))
            def peer(i):
                c.execute("insert into alpha(id,region,submitted,asset) values(?,'USA',?,?)",
                          (i,store.now(),store.js(dict(status='ACTIVE'))))
            peer('PEER1')
        self.client.post('/api/checks',json=dict(ids=['LEFT1','LEFT2'],mode='basket')).raise_for_status()
        job=dict(id='LEFT1',kind='check',route='RA',tries=0)
        with patch.object(v,'remote') as remote:
            v.process_job(job)
            remote.assert_not_called()
        with store.connect() as c:
            self.assertEqual(c.execute("select count(*) from jobs where kind='pnl'").fetchone()[0],3)
            def pnl(i,sign):
                body=dict(records=[[f'2020-{1+k//25:02}-{1+k%25:02}',sign*k*k] for k in range(40)])
                c.execute("insert into evidence values(?,'pnl',?,'COMPLETE',null,?)",(i,store.now(),store.js(body)))
                c.execute("update jobs set state='DONE' where id=? and kind='pnl'",(i,))
            pnl('LEFT1',1)
        self.assertFalse(v.sc_ready(job))
        with store.connect() as c:pnl('PEER1',-1)
        self.assertTrue(v.sc_ready(job))
        with store.connect() as c:peer('PEER2')
        self.assertFalse(v.sc_ready(job))
        with store.connect() as c:pnl('PEER2',1)
        self.assertFalse(v.sc_ready(job))
        with store.connect() as c:
            self.assertEqual(store.get(c,'rejectedSC:LEFT1')['other'],'PEER2')
            self.assertFalse(c.execute("select 1 from basket where id='LEFT1'").fetchone())

    def test_basket_sc_first(self):
        from unittest.mock import Mock
        ids=['HIGH1','CACHE1','NEED1','SUPER1','POWER1']
        with store.connect() as c:
            for n,i in enumerate(ids):
                route=['RA','RA','RA','SA_OWN','PPA'][n]
                c.execute("insert into alpha(id,route,region) values(?,?,'USA')",(i,route))
                c.execute("insert into basket values(?,?)",(i,n))
                c.execute("insert into evidence values(?,'check',?,'COMPLETE',null,'{}')",(i,store.now()))
            c.execute("insert into alpha(id,region,submitted,asset) values('PEER1','USA',?,?)",
                      (store.now(),store.js(dict(status='ACTIVE'))))
            c.execute("insert into evidence values('CACHE1','pc',?,'COMPLETE',.2,'{}')",(store.now(),))
        data=dict(ids=ids,mode='basket')
        pnl={k:k for k in range(40)}
        with patch.object(actions,'returns',side_effect=lambda c,i:pnl if i in ('HIGH1','PEER1') else {k:-k for k in pnl}):
            self.assertEqual(self.client.post('/api/checks',json=data).json()['queued'],4)
            data['ids']=ids[1:]
            self.assertEqual(self.client.post('/api/checks',json=data).json()['queued'],0)
        with store.connect() as c:
            self.assertGreater(store.get(c,'basketSC:HIGH1')['value'],.99)
            self.assertIsNone(store.get(c,'basketSC:POWER1'))
            self.assertFalse(c.execute("select 1 from jobs where kind='pc'").fetchone())
            self.assertEqual(c.execute("select count(*) from jobs where kind='check'").fetchone()[0],4)
            self.assertFalse(c.execute("select 1 from basket where id='HIGH1'").fetchone())
            self.assertFalse(verification.enqueue(c,'HIGH1',kinds=['pc']))
            self.assertFalse(c.execute("select 1 from jobs where id='HIGH1'").fetchone())
        res=Mock(status_code=200,headers={},content=b'{}')
        with patch.object(verification,'remote',return_value=res),patch.object(verification,'assess'):
            for i in ids[1:3]:
                res.json.return_value=dict(checks=[dict(name='SELF_CORRELATION',result='PASS',value=.2)])
                verification.process_job(dict(id=i,route='RA',kind='check',tries=0))
            with store.connect() as c:
                self.assertEqual([r[0] for r in c.execute("select id from jobs where kind='pc'")],['NEED1'])
            res.json.return_value=dict(checks=[dict(name='SELF_CORRELATION',result='PASS',value=.2),
                                               dict(name='PROD_CORRELATION',result='PENDING')])
            with patch.object(verification,'request_pc',return_value=res) as call:
                for _ in range(2):verification.process_correlation_check('SUPER1','/mock/check',False)
                self.assertEqual([r.args[1] for r in call.call_args_list],['/mock/check']*2)

    def test_ppa_correlation_without_description(self):
        from unittest.mock import Mock
        from backend.platform import operator_ui
        v=verification
        i='PPA123'
        with store.connect() as c:
            store.ingest(c,dict(id=i,route='PPA',expression='rank(close)',settings={}), 'test')
            c.execute("insert into screen_result values(?,?,1,'SCREEN')",(i,i))
            c.execute("insert into screen_audit values(?,'passed','{}')",(i,))
        for value in (.42,.50):
            with store.connect() as c:v.enqueue(c,i,kinds=['pc'])
            if value<.5:
                with store.connect() as c:c.execute('delete from screen_result where id=?',(i,))
            r=Mock(status_code=200,content=b'{}',headers={})
            r.json.return_value={'max':value}
            with patch.object(v,'remote',return_value=r) as call:
                v.process_job(v.claim_job(['check']))
                call.assert_called_once_with('/alphas/PPA123/correlations/power-pool')
            with store.connect() as c:
                self.assertEqual(i in v.platform_candidates(c), value<.5)
                self.assertEqual(store.get(c,'ppaPPC:'+i)['value'],value)
                self.assertIsNone(c.execute('select state from evidence').fetchone())
                rd=operator_ui.basket_readiness(c,actions.single(c,i))
                self.assertEqual(rd['ok'],value<.5)
                if value<.5:self.assertTrue(rd['materials'])
                else:self.assertEqual(rd['blockers'][0]['code'],'PPC_LIMIT')
            item=next(queue.queries(time.time()))
            self.assertEqual(item['state'],'done' if value<.5 else 'failed')
            self.assertIn('PPC',item['note'])

    def test_legacy_platform_rows_reuse_pc_with_current_sc(self):
        from backend.platform.operator_ui import basket_readiness
        with store.connect() as c:
            for n,route in enumerate(('RA','SA_OWN','SA_NOT_OWN')):
                i=f'PAST{n}'
                c.execute("insert into alpha(id,region,route,gate_pass) values(?,'USA',?,1)",(i,route))
                c.execute("insert into screen_result values(?,?,1,'PLATFORM')",(i,i))
                c.execute("insert into pc_outcome values(?,?,.4,?,null,null,0)",(i,route,store.now()))
                store.put(c,'basketRecheckAt:'+i,store.now())
                a=c.execute('select * from alpha where id=?',(i,)).fetchone()
                with patch.object(actions,'returns',return_value={k:k for k in range(40)}):
                    self.assertEqual(actions.local_sc_gate(c,a),'')
                    self.assertTrue(basket_readiness(c,a)['ok'])
                    store.put(c,'poolChange',str(n))
                    self.assertFalse(basket_readiness(c,a)['ok'])
                    self.assertEqual(actions.local_sc_gate(c,a),'')
                    self.assertTrue(basket_readiness(c,a)['ok'])
                c.execute("update pc_outcome set at='2020-01-01T00:00:00Z' where id=?",(i,))
                self.assertFalse(basket_readiness(c,a)['ok'])

    def test_screened_local_review_supersedes_pending_check(self):
        from backend.platform.operator_ui import basket_readiness
        with store.connect() as c:
            for n,route in enumerate(('RA','SA_OWN','SA_NOT_OWN')):
                i=f'LOCAL{n}'
                c.execute("insert into alpha(id,region,route) values(?,'USA',?)",(i,route))
                c.execute("insert into screen_result values(?,?,1,'CORRELATED')",(i,i))
                c.execute("insert into pc_outcome values(?,?,.32,?,null,null,0)",(i,route,store.now()))
                c.execute('insert into basket values(?,?)',(i,n))
                verification.enqueue(c,i,kinds=['check'])
                store.put(c,'basketRecheckAt:'+i,store.now())
                a=c.execute('select * from alpha where id=?',(i,)).fetchone()
                with patch.object(actions,'returns',return_value={k:k for k in range(40)}):
                    self.assertEqual(actions.local_sc_gate(c,a),'')
                self.assertTrue(basket_readiness(c,a)['ok'])
                self.assertTrue(verification.finish_local_review(c,i))
                self.assertFalse(c.execute("select 1 from jobs where id=? and state='QUEUED'",(i,)).fetchone())
                c.execute("update pc_outcome set at='2020-01-01T00:00:00Z' where id=?",(i,))
                self.assertFalse(basket_readiness(c,a)['ok'])

    def test_sa_cached_pc_and_pending_materials(self):
        from unittest.mock import Mock
        from datetime import timedelta, timezone
        from backend.platform.operator_ui import basket_readiness
        i='MOCKSA'
        at=(datetime.now(timezone.utc)-timedelta(days=29)).isoformat()
        with store.connect() as c:
            c.execute("insert into alpha(id,route) values(?,'SA_NOT_OWN')",(i,))
            c.execute("insert into pc_outcome values(?,'SA_NOT_OWN',.32,?,null,null,0)",(i,at))
            body=dict(selection=dict(code='x'),combo=dict(code='y'))
            c.execute("insert into evidence values(?,'details',?,'COMPLETE',null,?)",(i,at,store.js(dict(body=body))))
            verification.enqueue(c,i,kinds=['pc'])
            store.put(c,'basketRecheckAt:'+i,store.now())
            r=basket_readiness(c,dict(c.execute('select * from alpha').fetchone()))
            self.assertTrue(r['materials'])
            self.assertEqual(r['blockers'][0]['code'],'JOB_PENDING')
            self.assertEqual(r['cachedPC']['at'],at)
        response=Mock(status_code=200,content=b'{}',headers={})
        response.json.return_value={'max':.4}
        with patch.object(verification,'request_pc',return_value=response) as call:
            verification.process_correlation_check(i,'/mock/check',False)
            call.assert_called_once_with(i,'/alphas/'+i+'/correlations/self')
        with store.connect() as c:
            self.assertEqual(verification.cached_sa_pc(c,i)['at'],at)
            c.execute('update pc_outcome set at=?',((datetime.now(timezone.utc)-timedelta(days=31)).isoformat(),))
            self.assertIsNone(verification.cached_sa_pc(c,i))
            self.assertFalse(c.execute("select 1 from evidence where kind='check'").fetchone())

    def test_sa_poll_and_partial_result(self):
        from unittest.mock import Mock
        v=verification
        with store.connect() as c:
            c.execute("insert into alpha(id,route,region) values('SA123','SA_OWN','USA')")
            c.execute("insert into screen_result values('SA123','SA123',1,'SCREEN')")
            v.enqueue(c,'SA123',kinds=['pc'])
        r=Mock(status_code=200,content=b'',headers={})
        sc=Mock(status_code=200,content=b'{}',headers={})
        sc.json.return_value={'max':.41}
        with patch.object(actions,'returns',return_value={k:k for k in range(40)}),patch.object(v,'STATE',store.STATE),patch.object(v,'remote',side_effect=lambda path:sc if path.endswith('/self') else r) as call:
            for expected in (15,30,60,120,250):
                if expected==250:r.headers={'Retry-After':'250'}
                v.process_job(v.claim_job(['check']))
                with store.connect() as c:
                    due=c.execute('select due from jobs').fetchone()[0]
                    self.assertAlmostEqual(due-time.time(),expected,delta=2)
                    c.execute('update jobs set due=0')
                    pending=store.get(c,'saPending:SA123')
                    pending.pop('pcDue')
                    store.put(c,'saPending:SA123',pending)
            r.headers={}
            r.content=b'{}'
            r.json.return_value={'max':.52}
            v.process_job(v.claim_job(['check']))
            paths=[x.args[0] for x in call.call_args_list]
            self.assertEqual(paths.count('/alphas/SA123/correlations/self'),1)
            self.assertEqual(paths.count('/alphas/SA123/correlations/prod'),6)
            with store.connect() as c:
                self.assertEqual(c.execute('select pc from pc_outcome').fetchone()[0],.52)
                self.assertEqual(store.get(c,'saSC:SA123')['value'],.41)
                self.assertEqual(c.execute('select state from jobs').fetchone()[0],'DONE')
                self.assertIsNone(c.execute('select state from evidence').fetchone())
        checks=[dict(name='PROD_CORRELATION',result='PENDING'),dict(name='COMBO_DESCRIPTION_LENGTH',result='FAIL')]
        self.assertEqual(v.sa_result(checks)[0],'QUEUED')
        checks[0].update(result='PASS',value=.52)
        self.assertEqual(v.sa_result(checks)[0],'DONE')
        checks.append(dict(name='SELF_CORRELATION',result='FAIL',value=.707))
        self.assertEqual(v.sa_result(checks)[0],'FAILED')

    def test_sa_timeout_and_endpoint_backoff(self):
        from unittest.mock import Mock
        v=verification
        with store.connect() as c:
            c.execute("insert into alpha(id,route) values('SA123','SA_OWN')")
            v.enqueue(c,'SA123',kinds=['check'])
            c.execute("insert into sa_poll values('SA123',?,1,null,12)",(time.time()-3601,))
        self.assertIsNone(v.claim_job(['check']))
        with store.connect() as c:
            self.assertAlmostEqual(c.execute('select due from jobs').fetchone()[0]-time.time(),7200,delta=4)
        for _ in range(2):v.note_rate_limit('/alphas/SA123/check',Mock(headers={'Retry-After':'7'}))
        with store.connect() as c:
            self.assertGreater(v.cooldown_until(c,'check')-time.time(),115)
            self.assertEqual(v.cooldown_until(c,'submit'),0)
            c.execute('update jobs set due=0')
        self.assertIsNone(v.claim_job(['check']))

    def test_receipts_and_synced_submissions(self):
        from backend.platform import operator_ui
        operator_ui.init()
        with store.connect() as c:
            for i in ('SYNC1','DONE1'):
                store.ingest(c,dict(id=i,status='ACTIVE',dateSubmitted=store.now()),'test',asset=True)
            for i,state in [('DONE1','VERIFIED'),('STOP1','NOT_SENT'),('WAIT1','UNCERTAIN')]:
                at='2020-01-01T00:00:00Z' if i=='WAIT1' else store.now()
                c.execute("insert into intents values(?,?,'submit',?,?, '{}','test')",(i,i,at,state))
            self.assertEqual(store.dispatched_ids(c),{'DONE1','WAIT1'})
        rows=list(queue.submissions(queue.queue_day()))
        self.assertEqual(len(rows),4)
        self.assertEqual({x['alpha']:x['state'] for x in rows},
                         dict(SYNC1='accepted',DONE1='accepted',STOP1='unsent',WAIT1='attention'))

    def test_resume_scope(self):
        from backend.tasks import mining_watch as watch
        def batch(key,state='QUEUED',location=None,actor='miner'):
            return dict(key=key,state=state,location=location,next_at=0,
                        metadata=store.js(dict(hub_task_id='T-1',hub_actor=actor,route='RA')))
        rows=[batch('new'),batch('reserved'),batch('other',actor='someone'),
              batch('fetch','FETCH_PENDING','location'),batch('unsafe','UNCERTAIN'),
              batch('incomplete','RUNNING'),batch('unknown','FETCH_PENDING','location')]
        self.assertEqual(watch.scoped(rows,'T-1','miner',{'reserved','fetch','unsafe','incomplete'}),{'new','fetch'})

    def test_rate_retry_once_per_rejection(self):
        from backend.tasks import mining_watch as watch
        from contextlib import closing
        with closing(sqlite3.connect(store.STATE/'queue.sqlite3')) as db, db:
            db.execute('create table batches(key,state,reason,location,booked_day,next_at,metadata,payload)')
            meta=store.js(dict(hub_task_id='T-1',hub_actor='miner',route='RA'))
            db.execute("insert into batches values('b','QUEUED','Concurrency/rate limit',null,null,?,?, '[{}]')",(time.time()-1,meta))
        with store.connect() as c:
            args=(c,'T-1','miner',dict(batch='b',received=0,n=1),1)
            self.assertTrue(watch.retry_reservation(*args))
            self.assertFalse(watch.retry_reservation(*args))

    def test_mining_readonly(self):
        db=sqlite3.connect(store.STATE/'queue.sqlite3')
        self.addCleanup(db.close)
        db.execute('create table batches(key,state,updated,next_at,metadata,payload)')
        for i,at in enumerate([store.now(),'2001-01-01T00:00:00Z',None]):
            db.execute('insert into batches values(?,?,?,?,?,?)',(str(i),'RUNNING',at,0,'{"family":"pc_test"}','[{}]'))
        db.commit()
        data=self.client.get('/api/work-queue').raise_for_status().json()
        self.assertEqual(data['live'],{'mine':1})
        self.assertEqual(len(data['items']),1)
        self.assertEqual(db.execute("select count(*) from batches where state='RUNNING'").fetchone()[0],3)

    def test_beijing_midnight_keeps_live_work_and_receipts(self):
        before='2026-12-25T15:59:59Z'
        after='2026-12-25T16:00:00Z'
        clock=datetime.fromisoformat(after.replace('Z','+00:00')).timestamp()
        db=sqlite3.connect(store.STATE/'queue.sqlite3')
        self.addCleanup(db.close)
        db.execute('create table batches(key,state,updated,next_at,metadata,payload)')
        db.executemany("insert into batches values(?,?,?,0,'{}','[]')",[
            ('expired','QUEUED','2026-12-19T15:59:59Z'),('old','QUEUED','2026-12-19T16:00:00Z'),('fresh','QUEUED',after),('live','RUNNING',before),
            ('stale','RUNNING','2026-12-25T08:00:00Z'),('paused','PAUSED_RESEARCH',before)])
        db.commit()
        with store.connect() as c:
            for i,kind,state,at in [('RA001','pc','DONE',before),('RA002','pc','DONE',after),
                                    ('RA003','check','UNKNOWN',before),('RA004','pnl','QUEUED',before)]:
                store.ingest(c,dict(id=i,route='RA',expression='rank(close)'), 'test')
                c.execute("insert into jobs values(?,?,?,1,0,1,'')",(i,kind,state))
                c.execute("insert into evidence values(?,?,?,'COMPLETE',.3,'{}')",(i,kind,at))
                if kind=='pc':store.put(c,'auto_pc:'+i,dict(kind=kind))
        with patch.object(store,'now',return_value=before),queue.screening('昨日筛选'):pass
        with patch.object(queue.time,'time',return_value=clock):
            full=queue.snapshot()
            self.assertEqual(full['day'],'2026-12-26')
            self.assertEqual({x['key'] for x in full['items'] if x['kind']!='screen'},
                             {'batch:old','batch:paused','batch:stale','job:RA001:pc','job:RA003:check','batch:fresh','batch:live','job:RA002:pc','job:RA004:pnl'})
            self.assertIn('昨日筛选',[x['name'] for x in full['items']])
            self.assertEqual(full['counts'],queue.snapshot(True)['counts'])
            home=actions.home()
            self.assertEqual(home['stats']['autoPC']['done'],1)
            self.assertEqual(home['queueSummary']['unknown'],0)
            self.assertEqual({j['id'] for j in home['jobs']},{'RA002','RA004'})
        with store.connect() as c:
            self.assertEqual(c.execute("select val from evidence where id='RA001'").fetchone()[0],.3)

    def test_status_and_screen(self):
        with store.connect() as c:
            store.ingest(c,dict(id='RA001',route='RA',expression='rank(close)',settings={}), 'test')
            verification.enqueue(c,'RA001')
            c.execute("update jobs set due=? where kind='details'",(time.time()+120,))
        verification.claim_job(['pc'])
        with queue.screening('筛选测试'):
            data=self.client.get('/api/work-queue?compact=true').raise_for_status().json()
            self.assertNotIn('items',data)
            self.assertEqual(data['live'],{'screen':1,'pc':1})
        data=queue.snapshot()
        self.assertTrue(data['warnings'])
        self.assertEqual({x['kind']:x['state'] for x in data['items']},dict(pc='running',check='queued',data='waiting',screen='done'))
