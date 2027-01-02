import tempfile,unittest
from unittest.mock import patch
from pathlib import Path
from fastapi.testclient import TestClient
from backend.storage import storehub as s
from backend.api import actions as a

class HubTest(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name,v in [('DB',Path(d.name)/'db.sqlite'),('DATA',Path(d.name))]:
            p=patch.object(s,name,v);p.start();self.addCleanup(p.stop)
        s.setup()
        with s.connect() as c:
            c.execute('delete from sources')
            c.execute('insert into sources values(?)',(str(s.DATA),))
        self.client=TestClient(a.app)
        self.client.headers.update({'x-hub':a.token})
    def screen_fixture(self,c):
        """Provide a precomputed input set to tests of sorting and live query state."""
        c.execute("""insert or replace into screen_result
            select id,id,1,'SCREEN' from alpha where gate_pass=1 and route!='SA'
            and coalesce(json_extract(meta,'$.tier'),'VALIDATE')='VALIDATE'""")

    def test_bulk_retire(self):
        with s.connect() as c:
            for i in ('Alpha01','Alpha02','Alpha03','Alpha04'):
                s.ingest(c,dict(id=i,route='RA',expression='rank(close)',settings={'decay':1}),'one')
                c.execute('insert into basket values(?,1)',(i,))
            c.execute("insert into screen_result values('Alpha01','Alpha01',1,'CORRELATED')")
            c.execute("insert into pc_outcome values('Alpha01','RA',.6989,?,'A',null,0)",(s.now(),))
            c.execute("update alpha set submitted='2026-01-01' where id='Alpha03'")
        body={'ids':['Alpha01','Alpha02','Alpha01','Alpha03','missing']}
        result=self.client.post('/api/personal/retire',json=body).json()
        self.assertEqual((result['updated'],result['skipped']),(2,2))
        self.assertEqual(self.client.post('/api/personal/retire',json=body).json()['updated'],0)
        with s.connect() as c:
            for status in ('READY_REVIEW','STALE_POOL'):
                s.candidate(c,dict(alpha_id='Alpha01',route='RA',status=status),'ledger')
            retired=a.listing(c,'已淘汰')['items']
            self.assertEqual({r['id'] for r in retired},{'Alpha01','Alpha02'})
            self.assertTrue(all(r['stage']=='RETIRED' and not r['ready'] for r in retired))
            self.assertEqual(a.listing(c,'候选池',q='Alpha01')['total'],0)
            self.assertEqual({r[0] for r in c.execute('select id from basket')},{'Alpha03','Alpha04'})
            s.candidate(c,dict(alpha_id='Alpha01',route='RA',status='SUBMITTED'),'ledger')
            self.assertEqual(a.single(c,'Alpha01')['stage'],'SUBMITTED')

    def test_group_retire(self):
        from backend.research import screen_history
        path='/api/personal/retire-groups'
        def add(c,i,d=1):
            s.ingest(c,dict(id=i,route='RA',expression='ts_rank(close,10)',
                settings=dict(region='EUR',delay=d,neutralization='MARKET')),'fixture')
        with s.connect() as c:
            for i in ('aaa','bbb','ccc','sub'):add(c,i)
            add(c,'ddd',0)
            add(c,'eee',0)
            c.execute("update alpha set submitted='today' where id='sub'")
        body=dict(ids=['aaa','bbb','ddd'])
        plan=self.client.post(path,json=body).json()
        self.assertEqual((plan['groups'],plan['count']),(2,5))
        with s.connect() as c:
            c.execute("insert into basket values('ccc',1)")
        self.assertEqual(self.client.post(path,json=dict(body,version=plan['version'])).status_code,409)
        plan=self.client.post(path,json=body).json()
        self.assertEqual(plan['basket'],1)
        self.assertEqual(self.client.post(path,json=dict(body,version=plan['version'])).status_code,200)
        with s.connect() as c:
            self.assertEqual(c.execute("select count(*) from alpha where stage='RETIRED'").fetchone()[0],5)
            self.assertFalse(c.execute('select 1 from basket').fetchone())
            self.assertNotEqual(a.single(c,'sub')['stage'],'RETIRED')
            add(c,'future')
            add(c,'other',2)
            rows=[dict(a.single(c,i),digest='',sh=2,fit=1) for i in ('future','other')]
            self.assertEqual([r['id'] for r in screen_history.representatives(c,rows)[0]],['other'])

    def test_dedupe(self):
        x=dict(id='x123',route='RA',settings={'decay':1},expression='rank(close)')
        with s.connect() as c:
            for src in ['one','two','one']:s.ingest(c,x,src)
            self.assertEqual(c.execute('select count(*) from origins').fetchone()[0],2)
            self.assertEqual(c.execute('select count(*) from alpha').fetchone()[0],1)
            self.assertNotEqual(s.fingerprint(x['expression'],x['settings']),s.fingerprint(x['expression'],{'decay':2}))
    def test_csv_and_duplicate(self):
        import csv,json
        f=s.DATA/'results.csv'
        with f.open('w',newline='',encoding='utf8') as out:
            w=csv.writer(out)
            w.writerow(['alpha_id','route','expression','settings','metrics'])
            w.writerow(['A123','RA','rank(close)',json.dumps({'region':'USA'}),json.dumps({'sharpe':1.7})])
        s.import_file(f)
        s.import_file(f)
        with s.connect() as c:
            self.assertEqual(tuple(c.execute('select count(*),max(sh),max(region) from alpha').fetchone()),(1,1.7,'USA'))
    def test_routing(self):
        with s.connect() as c:
            for route in ['RA','PPA']:
                i=route+'001'
                s.ingest(c,{'id':i,'route':route,'expression':'rank(close)','settings':{'region':'USA'}},'test')
                for n in range(2):a.enqueue(c,i)
            self.assertEqual(c.execute("select count(*) from jobs").fetchone()[0],5)
            self.assertEqual(c.execute("select id from jobs where kind='pc'").fetchone()[0],'RA001')
            c.execute("delete from jobs")
            c.execute("insert into evidence values('RA001','pc',?,'COMPLETE',0.3,'{}')",(s.now(),))
            a.enqueue(c,'RA001')
            self.assertFalse(c.execute("select * from jobs where kind='pc'").fetchone())
    def test_pc_slots_timeout_and_reentry(self):
        from backend.platform import verification as v
        from backend.tasks import work_queue
        from unittest.mock import Mock
        self.addCleanup(v._inflight.clear)
        with s.connect() as c:
            for i in ('PC01','PC02','PC03','PC04'):
                s.ingest(c,dict(self.raw(i),route='RA'),'batch',batch_route='RA')
                self.recordsets(c,i)
                v.enqueue(c,i,kinds=['pc'])
            c.execute("update jobs set tries=30 where kind='pc'")
        clock=v.time.time()
        with patch.object(v.time,'time',return_value=clock) as tick:
            batch=[v.claim_job(['pc']) for _ in range(3)]
            self.assertEqual(len({j['id'] for j in batch}),3)
            self.assertIsNone(v.claim_job(['pc']))
            with patch.object(v,'STATE',s.DATA),patch.object(v,'remote',return_value=Mock(
                    status_code=200,headers={'Retry-After':'1.0'},content=b'')):
                for j in batch:v.process_job(j)
            self.assertIsNone(v.claim_job(['pc']))
            row=next(x for x in work_queue.queries(clock) if x.get('round'))
            self.assertEqual((row['tries'],row['nextPoll']),(31,(clock+10)*1000))
            tick.return_value=clock+3600
            fourth=v.claim_job(['pc'])
            self.assertNotIn(fourth['id'],[j['id'] for j in batch])
            self.assertEqual(sum(x.get('nextPoll')==(clock+10800)*1000 for x in work_queue.queries(clock+3600)),3)
            tick.return_value=clock+10799
            self.assertIsNone(v.claim_job(['pc']))
            tick.return_value=clock+10800
            retry=v.claim_job(['pc'])
            self.assertIn(retry['id'],[j['id'] for j in batch])
            self.assertTrue(any(x.get('round')==2 for x in work_queue.queries(clock+10800)))

    @patch.dict(s.os.environ,WQ_OFFLINE='0')
    def test_pc_preference_busy_queue(self):
        from backend.platform import verification as v
        self.addCleanup(v._inflight.clear)
        def save(sh,fit):
            return self.client.post('/api/manage',json=dict(op='pcThresholds',sh=sh,fit=fit))
        for sh,fit in [(1.57,1),(2,.99),(True,1)]:
            self.assertEqual(save(sh,fit).status_code,422)
        save(2,1.4).raise_for_status()
        with s.connect() as c:
            pref=v.pc_order(c)
            self.assertFalse(pref('RA','CHN','{}',2,1.4))
            self.assertFalse(pref('RA','USA','{"delay":0}',2.8,1.4))
            for i,sh,fit in [('OLD1',3,1.1),('OLD2',1.9,2),('OLD3',1.7,1.2),('BEST',2,1.4)]:
                doc=self.raw(i,sh=sh)
                doc['is']['fitness']=fit
                s.ingest(c,dict(doc,route='RA'),'batch')
                c.execute("insert into screen_result values(?,?,1,'SCREEN')",(i,i))
                c.execute("insert into screen_audit values(?,'passed','{}')",(i,))
                if i!='BEST':v.enqueue(c,i,priority=3,kinds=['pc'])
        self.assertEqual(v.schedule_pc('pc'),'BEST')
        self.assertEqual(v.claim_job(['pc'])['id'],'BEST')
        self.assertEqual(v.claim_job(['pc'])['id'],'OLD1')
        save(1.58,1).raise_for_status()
        with s.connect() as c:self.assertIsNone(s.get(c,'pcThresholds'))

    def test_pc_poll_log(self):
        from backend.platform import verification as v
        from unittest.mock import Mock
        responses=[Mock(status_code=200,headers={'Retry-After':'6'},content=b''),
                   Mock(status_code=429,headers={'Retry-After':'60'},content=b'busy'),TimeoutError()]
        with patch.object(v,'remote',side_effect=responses):
            for _ in range(2):v.request_pc('RA001','/alphas/RA001/correlations/prod')
            with self.assertRaises(TimeoutError):v.request_pc('RA001','/alphas/RA001/correlations/prod')
        with s.connect() as c:
            rows=c.execute("select http_status,retry_after,body_bytes,body,error from pc_request_log order by seq")
            self.assertEqual(list(map(tuple,rows)),[(200,'6',0,'',None),(429,'60',4,'busy',None),
                                                    (None,None,None,None,'TimeoutError')])

    def test_pc_only_is_independent_and_cacheable(self):
        from backend.platform import verification as v
        from unittest.mock import Mock
        with s.connect() as c:
            for route in ('RA','PPA','SA_OWN'):
                s.ingest(c,dict(id=route.replace('_','')+'001',route=route,expression='rank(close)',settings={}), 'test')
            c.execute("update alpha set sh=2,fit=1.2,turn=.2,gate_pass=1")
            self.screen_fixture(c)
            c.execute("update alpha set region='USA' where id='RA001'")
            self.recordsets(c,'RA001')
        query=dict(ids=['RA001','PPA001','SAOWN001'],mode='pc')
        self.client.post('/api/checks',json=query).raise_for_status()
        with s.connect() as c:
            self.assertEqual([tuple(r) for r in c.execute('select id,kind from jobs order by id')],[('PPA001','check'),('RA001','pc'),('SAOWN001','check')])
        resp=Mock(status_code=200,content=b'data',headers={})
        resp.json.return_value={'max':.37}
        with patch.object(v,'STATE',s.DATA),patch.object(v,'remote',return_value=resp) as remote:
            v.process_job(v.claim_job(['pc']))
            remote.assert_called_once_with('/alphas/RA001/correlations/prod')
        self.client.post('/api/checks',json=query).raise_for_status()
        with s.connect() as c:
            self.assertEqual(a.view(c,a.single(c,'RA001'))['pc'],.37)
            item=a.listing(c,'候选池',grade='A')['items'][0]
            self.assertEqual((item['id'],item['stage'],item['ready']),('RA001','LOCAL_READY',True))
            self.assertEqual(a.listing(c,'可提交')['total'],1)
            self.assertFalse(s.get(c,'decision:RA001'))
            self.assertFalse(c.execute("select 1 from jobs where state='QUEUED' and kind='pc'").fetchone())
            self.assertEqual(a.listing(c,tab='全部回测',max_pc='0.4',sort='pc')['total'],1)

    def test_pc_boundary_regrades_and_overrides_older_pass(self):
        with s.connect() as c:
            s.ingest(c,dict(self.raw('EDGE1',sh=2.3),route='RA'),'batch',batch_route='RA')
            c.execute("update alpha set fit=2.3,grade='C',gate_pass=1")
            self.screen_fixture(c)
            def result(pc):
                c.execute("insert or replace into evidence values('EDGE1','pc',?,'COMPLETE',?,'{}')",(s.now(),pc))
                a.route_pc(c,'EDGE1')
            result(.64)
            self.assertEqual(a.listing(c,'候选池',grade='S')['total'],1)
            result(.69999)
            self.assertEqual(a.listing(c,'候选池',grade='A')['total'],1)
            s.put(c,'passed:EDGE1',dict(route='RA',at=s.now()))
            c.execute("insert into basket values('EDGE1',0)")
            result(.7)
            a.sync_pc_outcomes(c)
            self.assertEqual(a.listing(c,'废弃区')['items'][0]['pc'],.7)
            for tab in ('候选池','待终验','可提交','全库筛选','篮子','待复查'):
                self.assertEqual(a.listing(c,tab)['total'],0,tab)
            self.assertTrue(s.get(c,'passed:EDGE1'))
            result(.3)
            a.sync_pc_outcomes(c)
            self.assertEqual(a.listing(c,'废弃区')['items'][0]['pc'],.7)
            self.assertEqual(a.listing(c,'可提交')['total'],0)

    def test_daily_not_own_quota_while_correlations_pending(self):
        from backend.platform import account_sync as acc
        with s.connect() as c:
            c.execute("insert into alpha(id,route) values('SA123','SA_NOT_OWN')")
        with patch.dict(s.os.environ,WQ_OFFLINE='0'),patch.object(acc,'remote') as remote:
            response=remote.return_value
            response.status_code=200
            response.json.return_value={'is':{'checks':[
                dict(name='PROD_CORRELATION',result='PENDING'),
                dict(name='SELF_CORRELATION',result='PENDING'),
                dict(name='SUPER_SUBMISSION',result='PASS',value=0,limit=1),
                dict(name='NON_SELF_SUPER_ALPHA',result='PASS',value=15,limit=18)]}}
            acc.daily_not_own()
            acc.daily_not_own()
            remote.assert_called_once_with('/alphas/SA123/check')
            with s.connect() as c:
                self.assertEqual(acc.resources(c)['not_own_quota']['remaining'],1)
                self.assertIsNone(acc.not_own_quota(s.get(c,'limits'),'2099-12-31'))
                self.assertFalse(c.execute('select 1 from evidence').fetchone())

    def test_light_poll_without_limits_and_partial_failure(self):
        from backend.platform import account_sync as acc
        day=acc.platform_day()
        with patch.dict(s.os.environ,WQ_OFFLINE='0'),patch.object(acc,'get_json') as get,patch.object(acc,'submission_limits') as check:
            get.side_effect=[dict(count=0,results=[]),dict(records=dict(records=[[day,321]])),
                             ConnectionError(),dict(records=dict(records=[[day,333]])),dict(count=0,results=[]),TimeoutError()]
            self.assertTrue(acc.refresh_resources())
            self.assertFalse(acc.refresh_resources())
            self.assertFalse(acc.refresh_resources())
            check.assert_not_called()
            self.assertEqual(get.call_count,6)
            self.assertFalse(any('/check' in a.args[0] for a in get.call_args_list))
        res=self.client.get('/api/resources').raise_for_status().json()
        self.assertEqual(res['limits']['REGULAR_SUBMISSION']['live_used'],0)
        self.assertEqual(res['daily']['simulations'],333)
        self.assertEqual(res['poll']['errors'],{'simulations':'网络请求超时'})
        with s.connect() as c:
            self.assertIsNone(s.get(c,'limits'))
            s.put(c,'cooldown',s.time.time()+30)
        with patch.object(acc,'daily_account') as daily:
            self.assertFalse(acc.refresh_resources())
            daily.assert_not_called()

    def test_deadline_target(self):
        from backend.tasks import task_acceptance as tasks
        task=self.managed_task(budget='',dispatch_until='2099-01-01T00:00:00Z')
        with s.connect() as c:
            self.assertFalse(tasks.evaluate(c,task)['stop'])
            s.ingest(c,dict(self.raw('WIN01'),route='RA'),'test',batch_route='RA')
            c.execute('insert into task_result values(?,?,?)',(task,'WIN01',s.now()))
            with patch('backend.tasks.task_acceptance.match',return_value='达标'):
                p=tasks.evaluate(c,task)
                self.assertEqual((p['state'],p['met'],p['stop']),('DONE',True,True))
        expired=self.managed_task(budget='',dispatch_until='2099-01-01T00:00:00Z')
        with s.connect() as c:
            c.execute("update task set body=replace(body,'2099-01-01','2020-01-01') where id=?",(expired,))
            p=tasks.evaluate(c,expired)
            self.assertEqual((p['state'],p['met'],p['stop']),('EXPIRED',False,True))

    def test_mining_feedback_buffer_and_review(self):
        from backend.tasks import task_acceptance as tasks
        tid=self.managed_task(budget='',dispatch_until='2099-01-01T00:00:00Z')
        with patch('backend.tasks.mining_feedback.INTERVAL',1),patch('backend.tasks.mining_feedback.BUFFER',1),s.connect() as c:
            for i in ['FB01','FB02']:
                s.ingest(c,dict(self.raw(i),route='RA'),'test',batch_route='RA')
                c.execute('insert into task_result values(?,?,?)',(tid,i,s.now()))
                c.execute('insert into task_family values(?,?,?)',(tid,i,'probe'))
                p=tasks.evaluate(c,tid)
                self.assertTrue(p['feedback']['due'])
                self.assertEqual(p['stop'],i=='FB02')
            slot=dict(task_id=tid,actor='miner',batch='next1',n=10)
            self.assertFalse(tasks.reserve(c,slot)['allowed'])
            plan=dict(reported=2,family='probe',evidence='limited history',change='shift horizon',next='test stability')
            with self.assertRaises(tasks.HTTPException):
                tasks.feedback.review(c,tid,'miner',dict(plan,family='unknown'))
            tasks.feedback.review(c,tid,'miner',plan)
            self.assertTrue(tasks.reserve(c,slot)['allowed'])
            with self.assertRaises(tasks.HTTPException):tasks.feedback.review(c,tid,'miner',plan)

    def managed_task(self,**criteria):
        rules=dict(route='RA',target=1,budget=4,region='USA',delay=1)
        rules.update(criteria)
        task=self.client.post('/api/task',json=dict(action='create',title='test',actor='me',body=dict(acceptance=rules))).json()
        i=task['id']
        response=self.client.post('/api/task',json=dict(action='claim',actor='miner',rev=1,id=i))
        self.assertEqual(response.status_code,200,response.text)
        return i

    @patch('backend.api.hub._base_pyramids',return_value=([],None))
    def test_unlimited_pyramid_batches(self,_base):
        i=self.managed_task(goal='pyramid',category='analyst',budget='')
        slot=dict(task_id=i,actor='miner',action='reserve',n=240)
        for batch in ('first','second'):
            result=self.client.post('/api/task-dispatch',json=dict(slot,batch=batch)).json()
            self.assertTrue(result['allowed'])
            self.assertIsNone(result['remaining'])
        self.assertEqual((result['state'],result['used']),('ACTIVE',480))
        self.assertFalse(self.client.post('/api/task-dispatch',json=dict(slot,batch='second')).json()['allowed'])

    @patch('backend.tasks.task_acceptance.pyramid',return_value=dict(lit=False))
    @patch('backend.tasks.task_acceptance.match',return_value='达标')
    def test_pyramid_reopens_on_conflict(self,*_):
        from backend.tasks import task_acceptance as tasks
        task=self.managed_task(goal='pyramid',category='analyst',budget='',target=2)
        with s.connect() as c:
            for n,i in enumerate(['PAIR01','PAIR02','PAIR03']):
                s.ingest(c,dict(self.raw(i,'rank(close)+'+str(n),2+n),route='RA'),'batch',batch_route='RA')
                c.execute('insert into task_result values(?,?,?)',(task,i,s.now()))
            x=[['2025-01-%02d'%d,d%2] for d in range(1,32)]
            data={'PAIR01':x,'PAIR02':[[d,-v] for d,v in x],'PAIR03':[[d,k%3] for k,(d,v) in enumerate(x)]}
            with patch('backend.api.hub.series',side_effect=lambda c,i:data[i]):
                p=tasks.evaluate(c,task)
                self.assertEqual((p['state'],p['ids']),('AWAIT_SUBMIT',['PAIR02','PAIR03']))
                data['PAIR03']=[]
                p=tasks.evaluate(c,task)
                self.assertEqual((p['state'],p['ids'],p['stop']),('ACTIVE',['PAIR02'],False))
                self.assertTrue(c.execute("select 1 from jobs where id='PAIR03' and kind='pnl'").fetchone())
                data['PAIR03']=[[d.replace('2025','2024'),v] for d,v in x]
                self.assertEqual(tasks.evaluate(c,task)['qualified'],1)
                item=dict(id='PAIR02',reason='达标')
                self.assertEqual(tasks.independent(c,[item],.7,['PAIR01']),[])
                self.assertEqual(item['reason'],'与已提交候选互相关超限')

    def test_early_check_before_screen(self):
        from backend.tasks import task_acceptance
        task=self.managed_task()
        with s.connect() as c:
            s.ingest(c,dict(self.raw('EARLY1'),route='RA'),'batch',batch_route='RA')
            c.execute("insert into task_result values(?,'EARLY1',?)",(task,s.now()))
            c.execute("insert into screen_current values('EARLY1',?,?, 'queried_unresolved',null)",(s.now(),s.now()))
            c.execute("insert into screen_result values('EARLY1','EARLY1',1,'PLATFORM')")
            c.execute("insert into pc_outcome values('EARLY1','RA',.66,?,'A',null,0)",(s.now(),))
            def ids():return task_acceptance.evaluate(c,task)['ids']
            self.assertEqual(ids(),[])
            s.put(c,'passed:EARLY1',dict(route='RA',at=s.now(),fp='different'))
            self.assertEqual(ids(),[])
            s.put(c,'passed:EARLY1',dict(route='RA',at=s.now(),fp=a.single(c,'EARLY1')['fp']))
            self.assertEqual(ids(),[])  # PC and a platform pass still need IS history.
            self.recordsets(c,'EARLY1')
            c.execute("update pc_outcome set pc=.3 where id='EARLY1'")
            self.assertEqual(ids(),['EARLY1'])
            c.execute("update screen_current set reason='same_group' where id='EARLY1'")
            self.assertEqual(ids(),[])

    def test_managed_stop_and_manual_submission(self):
        i=self.managed_task(corr=.6,grade='A')
        slot=dict(task_id=i,actor='miner',batch='batch01',action='reserve',n=1)
        url='/api/task-dispatch'
        self.assertTrue(self.client.post(url,json=slot).json()['allowed'])
        self.assertFalse(self.client.post(url,json=slot).json()['allowed'])
        self.assertEqual(self.client.post(url,json=dict(slot,actor='someone')).status_code,409)
        for action,body in [('finish',{}),('progress',{'acceptance':{'target':0}})]:
            self.assertEqual(self.client.post('/api/task',json=dict(action=action,body=body,actor='miner',id=i,rev=2)).status_code,409)
        self.assertEqual(self.client.post('/api/task/batch',json=dict(action='finish',ids=[i])).json()['ok'],0)
        doc=self.raw('TASK01')
        payload=dict(slot,action='results',results=[doc])
        for _ in range(2):
            p=self.client.post(url,json=payload).json()
            self.assertEqual((p['reported'],p['qualified'],p['stop']),(1,0,False))
        at=s.now()
        self.client.post('/api/checks',json=dict(ids=['TASK01'],mode='check')).raise_for_status()
        with s.connect() as c:
            self.assertFalse(c.execute("select 1 from jobs where id='TASK01' and kind in ('pc','check')").fetchone())
            self.recordsets(c,'TASK01')
        from backend.research import screening
        from backend.platform import verification as v
        from backend.tasks import task_acceptance
        screening.rebuild()
        status='/api/task/'+i+'/acceptance'
        self.assertFalse(self.client.get(status).json()['met'])
        with s.connect() as c:
            for pc in (.69,.6,.3):
                env=dict(body={'max':pc},state='COMPLETE',http_status=200,observed_at=at)
                c.execute("insert or replace into evidence values('TASK01','pc',?,'COMPLETE',?,?)",(at,pc,s.js(env)))
                v.route_pc(c,'TASK01')
                if pc>=.6:self.assertFalse(task_acceptance.evaluate(c,i)['met'])
            c.execute("update alpha set dd=.2,turn=.39,ret=.01,sh=1.6,fit=1 where id='TASK01'")
            low=task_acceptance.evaluate(c,i,True)
            self.assertEqual(low['qualified'],0)
            self.assertIn('RA 低于验收线 · 保留候选',low['reasons'])
            self.assertTrue(a.listing(c,'候选池',ra_band='below')['items'][0]['ready'])
            c.execute("update alpha set dd=.05,turn=.2,ret=.1,sh=2,fit=1.4 where id='TASK01'")
            self.assertTrue(a.listing(c,'候选池',ra_band='pass',sort='raScore')['items'][0]['ready'])
            self.assertFalse(c.execute("select 1 from jobs where kind='check'").fetchone())
        p=self.client.post(url,json=dict(slot,batch='batch02')).json()
        self.assertEqual((p['state'],p['allowed'],p['ids']),('AWAIT_SUBMIT',False,['TASK01']),p)
        with s.connect() as c:
            self.assertIsNone(a.single(c,'TASK01')['submitted'])
            self.assertFalse(c.execute('select 1 from basket').fetchone())
            c.execute("update alpha set submitted=?,asset=? where id='TASK01'",(at,s.js(dict(status='ACTIVE'))))
        self.assertEqual(self.client.get(status).json()['state'],'DONE')

    @patch('backend.api.hub._base_pyramids',return_value=([],None))
    def test_managed_budget_and_pyramid(self,_base):
        i=self.managed_task(goal='pyramid',category='analyst',budget=1)
        slot=dict(task_id=i,actor='miner',batch='last',action='reserve',n=1)
        result=self.client.post('/api/task-dispatch',json=slot).json()
        self.assertEqual((result['state'],result['allowed']),('BUDGET',True))
        result=self.client.post('/api/task-dispatch',json=dict(slot,action='results',results=[self.raw('LATE1')])).json()
        self.assertEqual(result['reported'],1)
        self.assertEqual(result['pyramid']['gap'],3)
        with s.connect() as c:
            for j in range(3):
                s.ingest(c,dict(self.raw('SUB'+str(j)),status='ACTIVE',dateSubmitted=s.now(),
                    pyramids=[dict(name='USA/D1/ANALYST')]),'submitted',asset=True)
        result=self.client.get('/api/task/'+i+'/acceptance').json()
        self.assertTrue(result['pyramid']['lit'])
        self.assertEqual((result['qualified'],result['state']),(0,'BUDGET'))

    def test_description_manual_write(self):
        from backend.platform import operator_ui as op
        from backend.platform import verification as v
        from unittest.mock import Mock
        op.init()
        for route in ('PPA','SA_OWN','SA_NOT_OWN'):
            i='DESC_'+route
            doc=dict(self.raw(i),route=route)
            if route!='PPA':
                doc.pop('regular')
                doc.update(type='SUPER',selection=dict(code='own' if route=='SA_OWN' else 'not(own)'),combo=dict(code='1'))
            with s.connect() as c:
                s.ingest(c,doc,'fixture')
                c.execute('update alpha set route=? where id=?',(route,i))
            path='/api/personal/description/'+i
            draft=self.client.get('/api/draft-description/'+i).json()
            session=Mock()
            session.patch.return_value.status_code=200
            with patch.object(op,'current',return_value=doc),patch.object(v.client,'local',Mock(session=session)):
                preview=self.client.post(path,json=dict(draft,action='preview')).json()
                session.patch.assert_not_called()
                self.assertIn('ref',preview)
                def write(url,json,**kwargs):
                    self.assertTrue(url.endswith('/alphas/'+i))
                    self.assertEqual(set(json),{'regular'} if route=='PPA' else {'name','selection','combo'})
                    for k,x in json.items():
                        if k=='name':doc[k]=x
                        else:doc[k].update(x)
                    return Mock(status_code=200)
                session.patch.side_effect=write
                confirm=dict(action='confirm',ref=preview['ref'])
                result=self.client.post(path,json=confirm)
                self.assertTrue(result.json().get('ok'),result.text)
                self.assertEqual(self.client.post(path,json=confirm).status_code,409)
                session.patch.assert_called_once()
            with s.connect() as c:
                self.assertFalse(c.execute('select 1 from jobs where id=?',(i,)).fetchone())
                self.assertEqual(s.get(c,'submitDetails:'+i)['body'],doc)
                self.assertIsNone(a.single(c,i)['submitted'])

    def test_handoff(self):
        def change(**b):return self.client.post('/api/task',json=b)
        i=change(action='create',title='test',actor='A').json()['id']
        self.assertEqual(change(id=i,action='claim',rev=1,actor='A').status_code,200)
        self.assertEqual(change(id=i,action='claim',rev=1,actor='B').status_code,409)
        self.assertEqual(change(id=i,action='handoff',rev=2,actor='A').status_code,422)
        body=dict.fromkeys('request progress attempts findings failures next_steps artifacts budget unresolved user_amendments'.split(),'none')
        self.assertEqual(change(id=i,action='handoff',rev=2,actor='A',released=True,body=body).status_code,200)
        self.assertEqual(change(id=i,action='claim',rev=3,actor='B').json()['owner'],'B')
    def test_boundaries(self):
        self.assertEqual(self.client.post('/api/personal',json={},headers={'x-agent-key':a.agentkey}).status_code,403)
        self.assertEqual(self.client.get('/api/session',headers={'Origin':'https://example.org'}).status_code,403)
        self.assertEqual(self.client.get('/api/session',headers={'Host':'example.org'}).status_code,403)
    def test_basket(self):
        with s.connect() as c:
            s.ingest(c,{'id':'x123','regular':{'code':'rank(volume)'}},'test')
            c.execute("update alpha set sh=2,fit=1.2,turn=.2,gate_pass=1")
            self.screen_fixture(c)
        a.manage(dict(op='basket',prev=[],ids=['x123']))
        with self.assertRaises(a.HTTPException):a.manage(dict(op='basket',prev=[],ids=[]))
        self.assertEqual(len(a.home()['basket']),1)
    def test_alpha_group_split(self):
        with s.connect() as c:
            for item in [
                dict(id='RA001',route='RA',status='ACTIVE',expression='rank(close)',settings={'region':'USA'}),
                dict(id='PPA01',route='PPA',status='ACTIVE',expression='rank(open)',settings={'region':'USA'}),
                dict(id='SA001',route='SA_OWN',status='ACTIVE',expression='combo1',settings={'region':'USA'}),
                dict(id='SA002',route='SA_NOT_OWN',status='ACTIVE',expression='combo2',settings={'region':'USA'}),
                dict(id='SA003',type='SUPER',selection='s',combo='c',settings={'region':'USA'}),
            ]:
                if 'status' in item:s.candidate(c,{**item,'alpha_id':item['id']},'test')
                else:s.ingest(c,item,'test')
            c.execute("update alpha set sh=2,fit=1.2,turn=.2,gate_pass=1")
            self.screen_fixture(c)
        self.assertEqual(self.client.get('/api/alphas',params={'tab':'候选池'}).json()['total'],0)
        ra=self.client.get('/api/alphas',params={'tab':'研究池','group':'RA'}).json()
        sa=self.client.get('/api/alphas',params={'tab':'研究池','group':'SA'}).json()
        self.assertEqual(ra['counts'],{'RA':2,'SA':2})
        self.assertEqual([x['id'] for x in ra['items']],['PPA01','RA001'])
        self.assertEqual(sa['counts'],{'RA':2,'SA':2})
        self.assertEqual([x['id'] for x in sa['items']],['SA001','SA002'])
        sa_all=self.client.get('/api/alphas',params={'tab':'全部回测','group':'SA','route':'SA'}).json()
        self.assertEqual(sa_all['items'],[])
        compat=self.client.get('/api/alphas',params={'tab':'全部回测','route':'SA'}).json()
        self.assertEqual(compat['total'],2)
    def test_task_delete_and_mirror_hide(self):
        def change(**b):return self.client.post('/api/task',json=b)
        i=change(action='create',title='temp task',actor='A').json()['id']
        self.assertEqual(self.client.post('/api/task',json={'action':'delete','id':i,'rev':1},headers={'x-agent-key':a.agentkey}).status_code,403)
        self.assertEqual(change(action='delete',id=i,rev=99).status_code,409)
        self.assertEqual(change(action='delete',id=i,rev=1,actor='本人').status_code,200)
        self.assertEqual(self.client.get('/api/task/'+i).status_code,404)
        self.assertEqual(change(action='delete',id=i,rev=1).status_code,404)
        src=s.DATA/'mock_src'
        (src/'tracking/state/tasks').mkdir(parents=True)
        (src/'tracking/state/tasks/m1.json').write_text('{"title":"mirror1","status":"DONE","owner_agent":"bot","revision":1,"updated_at":"2026-01-01"}',encoding='utf8')
        with s.connect() as c:
            c.execute("delete from sources")
            c.execute("insert into sources values(?)",(str(src),))
        with patch.object(s,'STATE',src/'tracking/state'):
            s.local()
            res=change(action='delete',id='mock_src:m1',rev=1)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.json()['mirror'],1)
            with s.connect() as c:
                self.assertIn('mock_src:m1',s.get(c,'hiddenTasks',[]))
                self.assertIsNone(c.execute("select 1 from task where id='mock_src:m1'").fetchone())
            s.local()
            with s.connect() as c:
                self.assertIsNone(c.execute("select 1 from task where id='mock_src:m1'").fetchone())
            self.assertEqual(change(action='restore_mirrors').status_code,200)
            with s.connect() as c:
                self.assertEqual(s.get(c,'hiddenTasks',[]),[])
                self.assertIsNotNone(c.execute("select 1 from task where id='mock_src:m1'").fetchone())
    def raw(self,i,code='rank(close)',sh=2):
        checks=[dict(name=n,result='PASS') for n in
                ('LOW_SHARPE','LOW_FITNESS','LOW_TURNOVER','HIGH_TURNOVER','CONCENTRATED_WEIGHT','LOW_SUB_UNIVERSE_SHARPE')]
        checks.append(dict(name='LOW_2Y_SHARPE',result='PASS',limit=1.58,value=1.8))
        return {'id':i,'type':'REGULAR','status':'UNSUBMITTED','author':s.ACCOUNT,
                'classifications':[dict(id='DATA_USAGE:SINGLE_DATA_SET')],
                'settings':dict(region='USA',delay=1,maxTrade='ON',simulationMode='FULL',
                                startDate='2014-01-01',endDate='2023-12-31'),
                'regular':dict(code=code),
                'is':dict(sharpe=sh,fitness=1.4,turnover=.2,margin=.0006,drawdown=.05,returns=.1,checks=checks)}

    def recordsets(self,c,aid,inactive=(),sign=1):
        from datetime import date,timedelta
        start,end=date(2014,1,1),date(2023,12,31)
        pnl,years=[],[]
        total=0
        for day in range((end-start).days+1):
            stamp=start+timedelta(days=day)
            if stamp.weekday()>=5:continue
            if stamp.year not in inactive:
                total+=sign*(day%17-7)
            pnl.append(dict(date=stamp.isoformat(),pnl=total))
        for year in range(2014,2024):
            held=0 if year in inactive else 200
            years.append(dict(year=str(year),stage='IS',longCount=held,shortCount=held,
                              returns=.1 if held else 0,sharpe=2 if held else 0,drawdown=.05,bookSize=20000000))
        for k,rows in [('pnl',pnl),('yearly',years)]:
            env=dict(state='COMPLETE',http_status=200,observed_at=s.now(),body=dict(records=rows))
            c.execute("insert or replace into evidence values(?,?,?,'COMPLETE',null,?)",
                      (aid,k,s.now(),s.js(env)))

    def test_all_batches_are_screened_independently_of_ledger(self):
        from backend.research import screening
        samples=[self.raw('RAW1'),self.raw('RAW2','ts_rank(close,5)',2.3),self.raw('LED1'),
                 self.raw('GAP1'),self.raw('GAP2'),self.raw('GAP3'),self.raw('GAP4'),self.raw('GAP5')]
        samples[2]['is']['margin']=.0005
        samples[3]['is']['checks'][-1]['value']=1.57
        samples[4]['is']['checks'].pop()
        samples[5]['settings']['simulationMode']='FAST'
        samples[6]['settings'].pop('maxTrade')
        samples[7]['is']['drawdown']=.2
        file=s.DATA/'batch.json'
        file.write_text(s.js(dict(metadata=dict(route='RA',mechanism_key='same_signal'),alpha_results=[
            dict(details=d,status='COMPLETE') for d in samples])),encoding='utf8')
        s.import_file(file)
        with s.connect() as c:
            c.execute("insert into ledger_members values('src','LED1','RA','ACTIVE','PRIMARY')")
            c.execute("update alpha set gate_pass=1")
            c.execute("insert into personal(id,star) values('LED1',1)")
            c.execute("delete from screen_snapshot where id='RAW2'")
            self.recordsets(c,'RAW2')
        self.assertEqual(screening.backfill(),1)
        screening.rebuild()
        with s.connect() as c:
            self.assertEqual(a.listing(c,'收藏')['total'],0)
            self.assertEqual(a.listing(c,'候选池')['total'],0)
            for tab in ('全库筛选','候选台账','研究池','全部回测','粗筛'):
                self.assertEqual([r['id'] for r in a.listing(c,tab)['items']],['RAW2'])
                self.assertEqual(a.listing(c,tab,variants='1')['total'],1)
                self.assertEqual(a.listing(c,tab,q='RAW1')['total'],0)
                self.assertEqual(a.listing(c,tab,q='RAW2')['items'][0]['peers'],2)
        self.assertEqual(self.client.get('/api/detail/LED1').status_code,404)
        self.assertEqual(self.client.get('/api/detail/RAW2').json()['item']['stage'],'COARSE_SCREEN')
        self.assertEqual(self.client.get('/api/home').json()['stats']['ra'],1)

    @patch.dict(s.os.environ,WQ_OFFLINE='0')
    def test_auto_pc_yields_and_keeps_mechanism_leader(self):
        from backend.research import screening
        from backend.platform import verification as v
        from unittest.mock import Mock
        with s.connect() as c:
            for i,sh in [('RAW1',2),('RAW2',2.3)]:
                s.ingest(c,self.raw(i,sh=sh),'batch',batch_route='RA')
                self.recordsets(c,i)
        screening.rebuild()
        self.client.post('/api/manage',json=dict(op='autoPC',enabled=False))
        self.assertIsNone(v.schedule_pc('pc'))
        self.client.post('/api/manage',json=dict(op='autoPC',enabled=True))
        with s.connect() as c:
            s.put(c,'cooldown',v.time.time()+60)
            self.assertIsNone(v.auto_pc_next(c,'pc'))
            s.put(c,'cooldown',0)
            v.enqueue(c,'RAW1',kinds=['pc'])
            self.assertIsNone(v.auto_pc_next(c,'pc'))
            c.execute("delete from jobs where id='RAW1'")
        task=self.managed_task()
        with s.connect() as c:
            c.execute('insert into task_result values(?,?,?)',(task,'RAW2',s.now()))
        self.assertIsNone(v.schedule_pc('check'))
        self.assertEqual(v.schedule_pc('pc'),'RAW2')
        self.assertIsNone(v.schedule_pc('pc'))
        screening.rebuild()
        response=Mock(status_code=200,headers={},content=b'pc')
        response.json.return_value={'max':.4}
        with patch.object(v,'STATE',s.DATA),patch.object(v,'remote',return_value=response) as remote:
            v.process_job(v.claim_job(('pc',)))
            remote.assert_called_once_with('/alphas/RAW2/correlations/prod')
        with s.connect() as c:
            self.assertEqual(a.listing(c,'可提交')['items'][0]['id'],'RAW2')
        self.assertIsNone(v.schedule_pc('check'))
        self.assertTrue(self.client.get('/api/task/'+task+'/acceptance').json()['met'])
        screening.rebuild()
        self.assertIsNone(v.schedule_pc('pc'))

    def test_raw_route_specific_checks(self):
        from backend.research import screening
        ppa=self.raw('PPA1',sh=1)
        ppa['is'].update(fitness=.6)
        ppa['is']['checks'][-1]['result']='FAIL'
        sa=self.raw('SUP1',sh=4.1)
        sa.update(type='SUPER',selection='own',combo='combo')
        sa['settings'].update(selectionLimit=10,selectionHandling='POSITIVE')
        sa['is'].update(fitness=4.1)
        sa['is']['checks'][-1]['name']='IS_LADDER_SHARPE'
        with s.connect() as c:
            self.recordsets(c,'PPA1')
            self.recordsets(c,'SUP1')
            sa['settings']['region']='IND'
            s.ingest(c,ppa,'batch',batch_route='PPA')
            s.ingest(c,sa,'batch',batch_route='SA_OWN')
            ppa['is']['fitness']=.59
            s.ingest(c,dict(ppa,id='PPA2'),'batch',batch_route='PPA')
            sa['settings']['selectionLimit']=9
            s.ingest(c,dict(sa,id='SUP2'),'batch',batch_route='SA_OWN')
        with patch.object(screening,'load_active_ppa_themes',return_value=[dict(region='USA',delay=1)]):
            screening.rebuild()
        with s.connect() as c:
            self.assertEqual({r['id'] for r in a.listing(c,'粗筛',variants='1')['items']},{'PPA1','SUP1'})

            with patch.dict(s.os.environ,WQ_OFFLINE='0'):
                self.assertIsNone(a.auto_pc_next(c,'pc'))
                self.assertEqual(a.auto_pc_next(c,'check'),'SUP1')
                self.assertEqual({tuple(x) for x in c.execute('select id,kind from jobs')},
                                 {('SUP1','check'),('SUP1','details')})

    def test_screen_retries_stale_wal_snapshot(self):
        from backend.research import screening
        with s.connect() as c:
            s.ingest(c,dict(self.raw('LOCK1'),dateCreated='2026-12-01T10:00:00Z'),'batch',batch_route='RA')
        original=screening.evaluate
        def race(c,*args):
            result=original(c,*args)
            if not s.get(c,'concurrent'):
                with s.connect() as other:s.put(other,'concurrent',True)
            return result
        with patch.object(screening,'evaluate',side_effect=race):
            screening.rebuild(full=False)
        with s.connect() as c:
            self.assertTrue(s.get(c,'concurrent'))
            self.assertEqual(c.execute("select count(*) from screen_log where id='LOCK1'").fetchone()[0],1)
            self.assertFalse(c.execute('select 1 from screen_arrival').fetchone())

    def test_recover_unknown_keeps_evidence(self):
        from backend.platform import verification as v
        with s.connect() as c:
            for i in ('RETRY1','RETIRED1'):
                s.ingest(c,dict(self.raw(i),route='RA'),'batch',batch_route='RA')
                c.execute("insert into jobs values(?,'pc','UNKNOWN',30,0,1,'timeout')",(i,))
                c.execute("insert into evidence values(?,'pc',?,'UNKNOWN',null,'{}')",(i,s.now()))
            c.execute("update alpha set stage='RETIRED' where id='RETIRED1'")
            self.assertEqual(v.recover_unknown(c),{'归档':1,'重查':1})
            self.assertEqual(v.recover_unknown(c),{})
            self.assertEqual(dict(c.execute("select id,state from jobs")),{'RETRY1':'QUEUED'})
            self.assertEqual(c.execute("select count(*) from evidence").fetchone()[0],2)

    def test_mining_time_cursor_and_manual_history(self):
        from backend.research import screening
        def add(i,t,field):
            with s.connect() as c:
                row=self.raw(i,'rank('+field+')')
                row['dateCreated']=t
                s.ingest(c,row,'batch',batch_route='RA')
                self.recordsets(c,i)
        add('FIRST','2026-12-01T10:00:00-05:00','open')
        screening.rebuild(full=False)
        add('LATE','2026-12-01T14:59:59Z','low')
        add('TIE','2026-12-01T15:00:00Z','high')
        add('NEXT','2026-12-01T15:01:00Z','open')
        with patch.object(screening,'precheck',wraps=screening.precheck) as pre:
            screening.rebuild(full=False)
            screening.rebuild(full=False)
            self.assertEqual(pre.call_count,3)
        with s.connect() as c:
            rows=dict(c.execute('select id,reason from screen_log'))
            self.assertEqual(set(rows),{'FIRST','LATE','TIE','NEXT'})
            self.assertEqual(rows['FIRST'],'passed')
            self.assertEqual(rows['NEXT'],'same_group')
            self.assertEqual(c.execute("select count(*) from screen_log where id='LATE'").fetchone()[0],1)
        self.assertEqual(self.client.post('/api/manage',json={'op':'rescreen'}).status_code,200)
        self.assertEqual(len(self.client.get('/api/screen-history?q=FIRST').json()),2)
        self.assertEqual(self.client.get('/api/screen-history?q=LATE').json()[0]['mode'],'manual')
        self.client.post('/api/personal',json=dict(id='FIRST',retire=True))
        self.assertEqual(self.client.get('/api/screen-history?q=FIRST').json()[0]['reason'],'RETIRED')

    def test_pending_screen_resumes_only_on_new_evidence(self):
        from backend.research import screening
        with s.connect() as c:
            s.ingest(c,dict(self.raw('WAIT'),dateCreated='2026-12-01T12:00:00Z'),'batch',batch_route='RA')
        screening.rebuild(full=False)
        with s.connect() as c:
            self.recordsets(c,'WAIT')
        screening.rebuild(full=False)
        screening.rebuild(full=False)
        with s.connect() as c:
            self.assertEqual([r[0] for r in c.execute('select reason from screen_log order by seq')],
                             ['missing_records','passed'])

    def test_recover_missed_batch(self):
        from backend.tasks import task_acceptance
        tid=self.managed_task()
        batch='a'*64
        raw=self.raw('MISSED1')
        data=dict(batch_key=batch,metadata=dict(hub_actor='miner',hub_task_id=tid,route='RA'),
                  payload=[{}],alpha_results=[dict(status='COMPLETE',details=raw)])
        path=s.DATA/'runs'/(batch+'.json')
        path.parent.mkdir(exist_ok=True)
        path.write_text(s.js(data),encoding='utf8')
        with s.connect() as c:
            c.execute('insert into task_batch_slot values(?,?,1,0)',(tid,batch))
        s.import_file(path)
        self.assertEqual(task_acceptance.reconcile_batches(),1)
        self.assertEqual(task_acceptance.reconcile_batches(),0)
        with s.connect() as c:
            self.assertEqual(c.execute('select received from task_batch_slot').fetchone()[0],1)
            self.assertFalse(c.execute("select 1 from jobs where kind='check'").fetchone())

    def test_reference_completion_then_pc_discard(self):
        from backend.research import screening
        with s.connect() as c:
            for i,code in [('REF1','rank(high)'),('NEW1','rank(open)')]:
                s.ingest(c,dict(self.raw(i,code),route='RA'),'batch',batch_route='RA')
            self.recordsets(c,'NEW1')
            c.execute("insert into basket values('REF1',1)")
        with patch.dict(s.os.environ,WQ_OFFLINE='0'):
            screening.rebuild(ids=['NEW1'],fetch=True)
        with s.connect() as c:
            self.assertTrue(c.execute("select 1 from jobs where id='REF1' and kind='pnl'").fetchone())
            self.recordsets(c,'REF1')
        screening.rebuild(full=False)
        with s.connect() as c:
            self.assertEqual(c.execute("select reason from screen_current where id='NEW1'").fetchone()[0],'correlated')
            c.execute("insert into pc_outcome values('REF1','RA',.8,?,null,null,1)",(s.now(),))
        screening.rebuild(full=False)
        with s.connect() as c:
            self.assertEqual(c.execute("select reason from screen_current where id='NEW1'").fetchone()[0],'passed')

    def test_timed_ra_keeps_siblings_through_history(self):
        from backend.research import screening
        tid=self.managed_task(budget='',dispatch_until='2099-01-01T00:00:00Z')
        ids=['SIB01','SIB02']
        with s.connect() as c:
            for n,i in enumerate(ids):
                s.ingest(c,dict(self.raw(i,'ts_rank(close,'+str(10+n)+')'),route='RA'),'batch',batch_route='RA')
                c.execute('insert into task_result values(?,?,?)',(tid,i,s.now()))
                self.recordsets(c,i)
        for i in ids:screening.rebuild(ids=[i])
        with s.connect() as c:
            self.assertEqual(dict(c.execute('select id,reason from screen_current')),dict.fromkeys(ids,'passed'))

    def test_history_and_correlation_before_coarse(self):
        from backend.research import screening
        with s.connect() as c:
            for i,code,sh in [('LEAD','rank(open)',2.4),('CLONE','rank(high)',2.1),
                              ('PADDED','rank(close)',2.5),('WAIT','rank(low)',2.6)]:
                s.ingest(c,self.raw(i,code,sh),'batch',batch_route='RA')
            self.recordsets(c,'LEAD')
            self.recordsets(c,'CLONE',sign=-1)
            self.recordsets(c,'PADDED',inactive=range(2014,2022))
        stats=screening.rebuild()
        self.assertEqual(stats['reasons'],dict(passed=1,correlated=1,inactive_years=1,missing_records=1))
        with s.connect() as c:
            self.assertEqual([x['id'] for x in a.listing(c,'粗筛')['items']],['LEAD'])
            self.assertEqual(a.listing(c,'全库筛选',q='CLONE')['total'],0)
            self.assertFalse(c.execute('select 1 from jobs').fetchone())
        with patch.dict(s.os.environ,WQ_OFFLINE='0'):
            screening.rebuild(fetch=True)
        with s.connect() as c:
            self.assertEqual(set(map(tuple,c.execute('select id,kind from jobs'))),
                             {('WAIT','pnl'),('WAIT','yearly')})

    def test_local_campaign_override(self):
        from backend.research import screen_history as h
        row=dict(id='DEMO_A',region='USA',route='RA',code='rank(close)')
        rules={'families':{'demo':{'group':'example'}},'ids':{'DEMO_B':{'exclude':'local_rule'}}}
        with patch.object(h,'campaign_rules',return_value=rules):
            self.assertEqual(h.mechanism(row,{},dict(family='demo')),'example')
            self.assertEqual(h.exclusions(dict(row,id='DEMO_B'),{},{}),'local_rule')
            self.assertIsNone(h.exclusions(row,{},{}))

    def test_historical_results_outside_ledger_stay_out_of_live_pool(self):
        from backend.research import screening
        with s.connect() as c:
            for i in ('HIST1','HIST2','HIST3','HIST4'):
                s.ingest(c,self.raw(i),'batch',batch_route='RA')
        receipts=[]
        for i,pc in [('HIST1',.25),('HIST2',.7),('HIST3',.4),('HIST4',.2)]:
            folder=s.DATA/i
            folder.mkdir()
            env=dict(state='COMPLETE',http_status=200,observed_at='2020-01-01T00:00:00Z')
            doc=dict(details=dict(env,body=self.raw(i)),correlation=dict(env,body={'max':pc}))
            if i in ('HIST3','HIST4'):
                doc['check']=dict(env,body=dict(checks=[dict(name='PROD_CORRELATION',result='PASS',value=pc)]))
                report=dict(alpha_id=i,route='RA',platform=dict(state='PASS' if i=='HIST3' else 'FAIL'))
                (folder/'decision.json').write_text(s.js(report),encoding='utf8')
            path=folder/'platform.json'
            path.write_text(s.js(doc),encoding='utf8')
            receipts.append((path,'v1'))
        s.index_receipts(receipts)
        screening.rebuild()
        with s.connect() as c:
            rows=a.listing(c,'全库筛选')['items']
            self.assertEqual({x['id']:x['stage'] for x in rows},{'HIST1':'LOCAL_READY','HIST3':'CHECK_PASSED','HIST4':'LOCAL_READY'})
            self.assertEqual(a.listing(c,'粗筛')['total'],0)
            self.assertEqual(a.listing(c,'待复查')['total'],0)
            self.assertEqual({x['id'] for x in a.listing(c,'候选池')['items']},{'HIST1','HIST3','HIST4'})
            self.assertEqual({x['id'] for x in a.listing(c,'可提交')['items']},{'HIST1','HIST3','HIST4'})
            self.assertEqual([x['id'] for x in a.listing(c,'废弃区')['items']],['HIST2'])
            self.assertEqual(a.listing(c,'待终验')['total'],0)

    def test_source_receipts_retire_coarse_without_creating_submission_evidence(self):
        with s.connect() as c:
            for i,route in [('AAA','RA'),('BBB','PPA'),('CCC','SA_OWN'),('DDD','RA')]:
                s.candidate(c,dict(alpha_id=i,route=route,metrics=dict(sharpe=5,fitness=5,turnover=.2)),'test')
            c.execute('update alpha set gate_pass=1')
            self.screen_fixture(c)
            self.assertEqual(a.listing(c,tab='粗筛')['total'],4)
        for i,doc in {
            'runs/AAA/correlation.json':dict(endpoint='/alphas/AAA/correlations/prod',http_status=200,state='UNKNOWN'),
            'tracking/evidence/BBB/platform.json':dict(details=dict(body=dict(id='BBB',author=s.ACCOUNT)),
                check=dict(http_status=200,body=dict(checks=[dict(name='POWER_POOL_CORRELATION',result='FAIL')]))),
            'runs/CCC/check.json':dict(endpoint='/alphas/CCC/check',http_status=200,
                body=dict(checks=[dict(name='PROD_CORRELATION',result='PENDING')])),
            'runs/DDD/correlation.json':dict(endpoint='/alphas/DDD/correlations/prod',http_status=None,error='CORRELATION_BUSY'),
            'tracking/evidence/DDD/platform.json':dict(details=dict(body=dict(id='DDD',author='other')),correlation=dict(http_status=200))
        }.items():
            path=s.DATA/i
            path.parent.mkdir(parents=True)
            path.write_text(s.js(doc),encoding='utf8')
        with patch.object(s,'local'):
            s.scan()
        with s.connect() as c:
            self.assertEqual([r['id'] for r in a.listing(c,tab='粗筛')['items']],['DDD'])
            self.assertEqual(c.execute('select count(*) from evidence').fetchone()[0],0)
            self.assertEqual(a.listing(c,tab='候选池')['total'],0)

    def test_coarse_stage_requires_route_metrics_and_no_correlation_query(self):
        with s.connect() as c:
            def add(i,route='RA',sh=1.58,fit=1,turn=.4,**extra):
                metrics=dict(sharpe=sh,fitness=fit,turnover=turn)
                metrics.update(extra.pop('metrics',{}))
                s.candidate(c,dict(alpha_id=i,route=route,metrics=metrics,**extra),'test')
            add('ATOM1',subtype='ATOM')
            add('PPA1','PPA',1,.6,.01,metrics={'prod_corr':.7})
            add('OWN1','SA_OWN',4.1,4.1,.02)
            add('EXT1','SA_NOT_OWN',5.1,5.1,.39)
            add('BAD1',sh=1.57)
            add('BAD2','PPA',1,.59,.1)
            add('BAD3','SA_OWN',4,5,.39)
            add('BAD4','SA_NOT_OWN',5.1,5,.39)
            add('BAD5','SA_OWN',5,5,.4)
            add('BAD6','SA',6,6,.1)
            add('BAD7',turn=None)
            add('BAD8',settings={'delay':0})
            add('FIX1',tier='REPAIR_REVIEW')
            add('GATE1')
            c.execute("update alpha set gate_pass=0 where id='GATE1'")
            add('OLD1',metrics={'prod_corr':0})
            add('OLD2','PPA',metrics={'ppc':.2})
            add('OLD3','SA_OWN',6,6,.1)
            s.put(c,'decision:OLD3',{'pc':.7})
            add('OLD4')
            c.execute("insert into history values('OLD4','pc','2020-01-01','COMPLETE',.5,'{}')")
            add('OLD5','SA_NOT_OWN',6,6,.1,evidence_path='review/decision.json',verdicts={'platform':'UNKNOWN'})
            s.ingest(c,{'id':'RAW1','route':'RA','is':{'sharpe':2,'fitness':1,'turnover':.1,
                'checks':[{'name':'PROD_CORRELATION','result':'FAIL'}]}},'test')
            add('RAW1')
            add('RAW2','PPA',metrics={'ppc':0})
            add('RAW2','PPA')
            add('STALE1',status='STALE_POOL')
            add('PARK1',status='PARKED')
            add('SENT1',status='SUBMITTED')
            c.execute("update alpha set gate_pass=1 where gate_pass is null")
            self.screen_fixture(c)
            a.enqueue(c,'ATOM1',pnl=True)
        def listing(**kw):
            return self.client.get('/api/alphas',params={'tab':'粗筛',**kw}).json()
        data=listing(sort='stage')
        self.assertEqual(data['counts'],{'RA':2,'SA':2})
        self.assertEqual({r['id'] for r in data['items']},{'ATOM1','PPA1','OWN1','EXT1'})
        self.assertTrue(all(r['stage']=='COARSE_SCREEN' for r in data['items']))
        self.assertEqual(listing(group='RA',route='PPA')['total'],1)
        self.assertEqual(self.client.get('/api/home').json()['stats']['shortlist'],4)
        item=self.client.get('/api/detail/OWN1').json()['item']
        self.assertEqual((item['stage'],item['source_stage']),('COARSE_SCREEN','SHORTLIST'))
        with s.connect() as c:
            a.enqueue(c,'ATOM1',kinds=['pc'])
            for i,name in [('PPA1','POWER_POOL_CORRELATION'),('OWN1','PROD_CORRELATION')]:
                body={'checks':[{'name':name,'result':'FAIL'}]}
                c.execute("insert into evidence values(?,'check',?,'COMPLETE',null,?)",(i,s.now(),s.js({'body':body})))
            c.execute("insert into evidence values('EXT1','check',?,'UNKNOWN',null,'{}')",(s.now(),))
        self.assertEqual(listing()['total'],0)
        self.assertEqual(self.client.get('/api/home').json()['stats']['shortlist'],0)
        self.assertFalse(any(r['stage']=='COARSE_SCREEN' for r in listing(tab='全部回测')['items']))

    def test_created_filter_and_metric_sorting(self):
        from datetime import datetime, timezone, timedelta
        now_dt=datetime.now(timezone.utc)
        t_recent=(now_dt-timedelta(hours=6)).isoformat(timespec='seconds')
        t_mid=(now_dt-timedelta(days=5)).isoformat(timespec='seconds')
        t_old=(now_dt-timedelta(days=40)).isoformat(timespec='seconds')
        with s.connect() as c:
            rows=[
                dict(alpha_id='M001',route='RA',status='SHORTLIST',grade='B',dateCreated=t_old,expression='rank(close)',settings={'region':'USA'},metrics={'sharpe':1.6,'fitness':1.1,'turnover':0.25,'drawdown':0.08,'returns':0.12,'prod_corr':0.65,'ppc':0.40,'self_corr':0.55}),
                dict(alpha_id='M002',route='RA',status='SHORTLIST',grade='S',created_at=t_recent,expression='rank(open)',settings={'region':'USA'},metrics={'sharpe':2.8,'fitness':1.9,'turnover':0.12,'drawdown':0.04,'returns':0.21,'prod_corr':0.35,'ppc':0.20,'self_corr':0.25}),
                dict(alpha_id='M003',route='RA',status='SHORTLIST',grade='A',dateCreated=t_mid,expression='rank(high)',settings={'region':'USA'},metrics={'sharpe':2.1,'fitness':1.4,'turnover':0.40,'drawdown':0.15,'returns':0.18}),
            ]
            for r in rows:s.candidate(c,r,'test')
            a.multcalc.recompute_all(c)
            self.screen_fixture(c)
        q=lambda **kw: [x['id'] for x in self.client.get('/api/alphas',params={'tab':'全部回测','group':'RA',**kw}).json()['items']]
        self.assertEqual(q(sort='created',order='desc'),['M002','M003','M001'])
        self.assertEqual(q(sort='created',order='asc'),['M001','M003','M002'])
        self.assertEqual(q(created='24h'),['M002'])
        self.assertEqual(q(created='7d',sort='created',order='desc'),['M002','M003'])
        self.assertEqual(q(sort='sh',order='desc'),['M002','M003','M001'])
        self.assertEqual(q(sort='sh',order='asc'),['M001','M003','M002'])
        self.assertEqual(q(sort='fit',order='desc'),['M002','M003','M001'])
        self.assertEqual(q(sort='turn',order='asc'),['M002','M001','M003'])
        self.assertEqual(q(sort='dd',order='asc'),['M002','M001','M003'])
        self.assertEqual(q(sort='ret',order='desc'),['M002','M003','M001'])
        self.assertEqual(q(sort='pc',order='asc'),['M002','M001','M003'])
        self.assertEqual(q(sort='pc',order='desc'),['M001','M002','M003'])
        self.assertEqual(q(sort='ppc',order='asc'),['M002','M001','M003'])
        self.assertEqual(q(sort='sc',order='asc'),['M002','M001','M003'])
        self.assertEqual(q(sort='grade',order='desc'),['M002','M003','M001'])
        self.assertEqual(q(sort='grade',order='asc'),['M001','M003','M002'])
    def test_platform_multiplier_calculation(self):
        from backend.research import multiplier as mc
        themes=[{
            'name':'USA/D1 TOP1000 Theme','announcement_id':'A6bGlLA','theme_id':'AyE5VLy',
            'region':'USA','delay':1,'universe':'TOP1000','regular_multiplier':2.0,'atom_underutilized_multiplier':3.0,
        }]
        pyr_table={'USA/D1/MODEL':1.3,'EUR/D1/ANALYST':1.4,'EUR/D1/PV':1.1}
        # 1. Fails platform metric gate -> no multiplier
        fail_doc={'id':'FAIL01','route':'RA','settings':{'region':'USA','delay':1,'universe':'TOP1000'},
                  'is':{'sharpe':1.1,'fitness':0.7,'turnover':0.1,'checks':[{'name':'LOW_SHARPE','result':'FAIL'},{'name':'MATCHES_PYRAMID','result':'PASS','multiplier':1.3,'pyramids':[{'name':'USA/D1/MODEL','multiplier':1.3}]}]}}
        g,m,info=mc.compute_multiplier({'id':'FAIL01','route':'RA','region':'USA','sh':1.1,'fit':0.7,'turn':0.1,'settings':fail_doc['settings']},mc.extract_facts(fail_doc,'RA'),pyr_table,themes)
        self.assertEqual(g,0);self.assertIsNone(m);self.assertIsNone(info)
        # 2. Passes platform gate with LOW_2Y_SHARPE WARNING -> gets 3.0 (ATOM+Underutilized TOP1000) + 1.3 (MODEL) = 3.3
        pass_doc={'id':'PASS01','route':'RA','settings':{'region':'USA','delay':1,'universe':'TOP1000'},
                  'classifications':[{'id':'DATA_USAGE:SINGLE_DATA_SET'},{'id':'DATA_USAGE:UNDERUTILIZED'}],
                  'is':{'sharpe':1.9,'fitness':1.2,'turnover':0.12,'checks':[
                      {'name':'LOW_SHARPE','result':'PASS'},{'name':'LOW_FITNESS','result':'PASS'},
                      {'name':'LOW_2Y_SHARPE','result':'WARNING','value':1.1,'limit':1.58},
                      {'name':'MATCHES_PYRAMID','result':'PASS','multiplier':1.3,'pyramids':[{'name':'USA/D1/MODEL','multiplier':1.3}]}]}}
        g,m,info=mc.compute_multiplier({'id':'PASS01','route':'RA','region':'USA','atom':1,'sh':1.9,'fit':1.2,'turn':0.12,'settings':pass_doc['settings']},mc.extract_facts(pass_doc,'RA'),pyr_table,themes)
        self.assertEqual(g,1);self.assertEqual(m,3.3);self.assertEqual(info['source'],'calc')
        # 3. Multiple pyramids take minimum multiplier (1.1 vs 1.4 -> 1.1)
        eur_doc={'id':'PASS02','route':'RA','settings':{'region':'EUR','delay':1,'universe':'TOP2500'},
                 'is':{'sharpe':1.8,'fitness':1.1,'turnover':0.1,'checks':[
                     {'name':'LOW_SHARPE','result':'PASS'},
                     {'name':'MATCHES_PYRAMID','result':'PASS','pyramids':[{'name':'EUR/D1/ANALYST','multiplier':1.4},{'name':'EUR/D1/PV','multiplier':1.1}]}]}}
        g,m,info=mc.compute_multiplier({'id':'PASS02','route':'RA','region':'EUR','sh':1.8,'fit':1.1,'turn':0.1,'settings':eur_doc['settings']},mc.extract_facts(eur_doc,'RA'),pyr_table,themes)
        self.assertEqual(g,1);self.assertEqual(m,1.1)
        # 4. Official /check takes precedence over local calc
        check_doc={'is':{'checks':[
            {'name':'LOW_SHARPE','result':'PASS'},
            {'name':'MATCHES_PYRAMID','result':'PASS','multiplier':1.3,'pyramids':[{'name':'USA/D1/MODEL','multiplier':1.3}]},
            {'name':'MATCHES_THEMES','result':'PASS','multiplier':2.4,'themes':[{'id':'AyE5VLy','name':'USA/D1 TOP1000 Theme','multiplier':2.0}]}]}}
        g,m,info=mc.compute_multiplier({'id':'PASS03','route':'RA','region':'USA','sh':1.8,'fit':1.1,'turn':0.1,'settings':pass_doc['settings']},None,pyr_table,themes,check_facts=mc.extract_facts(check_doc,'RA'))
        self.assertEqual(g,1);self.assertEqual(m,2.4);self.assertEqual(info['source'],'check')
        # 5. SA passes platform metric gate but does not get platform multiplier / ppc / pyramid / contribution
        sa_doc={'id':'SA_OK1','type':'SUPER','selection':'s','combo':'c','settings':{'region':'USA'},
                'is':{'sharpe':5.2,'fitness':4.1,'turnover':0.15,'checks':[{'name':'LOW_SHARPE','result':'PASS'},{'name':'LOW_FITNESS','result':'PASS'}]}}
        g,m,info=mc.compute_multiplier({'id':'SA_OK1','route':'SA_OWN','region':'USA','sh':5.2,'fit':4.1,'turn':0.15,'settings':{'region':'USA'}},mc.extract_facts(sa_doc,'SA_OWN'),pyr_table,themes)
        self.assertEqual(g,1);self.assertIsNone(m);self.assertIsNone(info)
        with s.connect() as c:
            s.candidate(c,{'alpha_id':'SA_OK1','route':'SA_OWN','status':'ACTIVE','grade':'A','pyramid':'USA/D1/MODEL','metrics':{'sharpe':5.2,'fitness':4.1,'ppc':0.3,'prod_corr':0.45,'self_corr':0.2}},'test')
            c.execute("update alpha set turn=.15,gate_pass=1 where id='SA_OK1'")
            self.screen_fixture(c)
        det=self.client.get('/api/detail/SA_OK1').json()
        self.assertIsNone(det['contribution'])
        for k in ('ppc','pyramid','mult','mult_info','grade','vf'):
            self.assertIsNone(det['item'][k])
        self.assertEqual(det['item']['pc'],0.45)
        self.assertEqual(det['item']['sc'],0.2)
        # 6. API sorting and gate filtering
        with s.connect() as c:
            s.ingest(c,{'id':'GPASS1','route':'RA','expression':'rank(close)','settings':{'region':'USA','delay':1,'universe':'TOP1000'},'is':{'sharpe':2.0,'fitness':1.3,'turnover':0.1}},'test')
            s.ingest(c,{'id':'GFAIL1','route':'RA','expression':'rank(open)','settings':{'region':'USA','delay':1,'universe':'TOP1000'},'is':{'sharpe':0.9,'fitness':0.4,'turnover':0.1}},'test')
            c.execute("update alpha set gate_pass=1,mult=3.3,mult_info='{\"value\":3.3,\"source\":\"calc\"}' where id='GPASS1'")
            c.execute("update alpha set gate_pass=0,mult=null,mult_info=null where id='GFAIL1'")
            self.screen_fixture(c)
        pool=self.client.get('/api/alphas',params={'tab':'候选池','grade':'A'}).json()
        self.assertEqual(pool['total'],0)
        r_gate=self.client.get('/api/alphas',params={'tab':'全部回测','group':'RA','gate':'1'}).json()
        self.assertEqual([x['id'] for x in r_gate['items']],['GPASS1'])
        r_sort=self.client.get('/api/alphas',params={'tab':'全部回测','group':'RA','sort':'mult','order':'desc'}).json()
        self.assertEqual(r_sort['items'][0]['id'],'GPASS1')
        self.assertEqual(r_sort['items'][0]['mult'],3.3)
    def test_p0_todos_retired_pp_and_operator_preview(self):
        from backend.platform import operator_ui as op
        from backend.platform.account_sync import platform_day
        op.init()
        with s.connect() as c:
            # Active and retired submitted PP assets
            s.ingest(c,{'author':s.ACCOUNT,'type':'REGULAR','id':'SUBACT1','status':'ACTIVE','dateSubmitted':s.now(),
                        'tags':['PowerPoolSelected','my_tag'],'classifications':[{'id':'POWER_POOL_ELIGIBLE'}]},'test',asset=True)
            s.ingest(c,{'author':s.ACCOUNT,'type':'REGULAR','id':'SUBRET1','status':'RECHECK','dateSubmitted':s.now(),
                        'tags':['PowerPoolSelected'],'classifications':[{'id':'POWER_POOL_ELIGIBLE'}]},'test',asset=True)
            # Candidate in basket missing evidence
            s.candidate(c,{'alpha_id':'BSK001','route':'RA','status':'ACTIVE','expression':'rank(close)','settings':{'region':'USA','delay':1}},'test')
            c.execute('insert into basket values(?,0)',('BSK001',))
            # Handoff task
            c.execute("insert into task values('T-h1','handoff task','HANDOFF','A',2,'2026-12-22','{}',0)")
        # 1. Home todos and retiredSelected stat
        hm=self.client.get('/api/home').json()
        self.assertEqual(hm['stats']['retiredSelected'],1)
        todo_kinds={t['kind'] for t in hm['todos']}
        self.assertTrue({'retiredSelected','basketBlocked','handoff'}.issubset(todo_kinds))
        self.assertFalse(hm['basket'][0]['readiness']['ok'])
        # 2. Submitted tab filtering: 退役带标签 / status / tag
        ret_tab=self.client.get('/api/alphas',params={'tab':'退役带标签'}).json()
        self.assertEqual([x['id'] for x in ret_tab['items']],['SUBRET1'])
        act_st=self.client.get('/api/alphas',params={'tab':'已提交','status':'ACTIVE'}).json()
        self.assertEqual([x['id'] for x in act_st['items']],['SUBACT1'])
        tag_f=self.client.get('/api/alphas',params={'tab':'已提交','tag':'my_tag'}).json()
        self.assertEqual([x['id'] for x in tag_f['items']],['SUBACT1'])
        # 3. Operator preview blocks missing evidence & blocks MCP agent
        self.assertEqual(self.client.post('/api/operator/preview',json={'id':'BSK001','action':'submit'},headers={'x-agent-key':a.agentkey}).status_code,403)
        prev_fail=self.client.post('/api/operator/preview',json={'id':'BSK001','action':'submit'}).json()
        self.assertFalse(prev_fail['can_proceed'])
        self.assertTrue(len(prev_fail['blockers'])>=1)
        # 4. Complete evidence + warning -> can_proceed True with warning listed
        with s.connect() as c:
            details=dict(id='BSK001',type='REGULAR',author=s.ACCOUNT,status='UNSUBMITTED',
                         regular={'code':'rank(close)'},settings={'region':'USA','delay':1})
            for k,body in [('details',details),('pc',{'max':.45}),('check',{'checks':[dict(name='PROD_CORRELATION',result='PASS',value=.45)]})]:
                env=dict(http_status=200,state='COMPLETE',observed_at=s.now(),body=body)
                c.execute('insert into evidence values(?,?,?,?,?,?)',('BSK001',k,s.now(),'COMPLETE',None,s.js(env)))
            s.put(c,'decision:BSK001',dict(at=s.now(),grade='B',verdicts=dict(platform='PASS',project='FAIL',robustness='PASS'),
                  report=dict(route='RA',ra_grade='B',platform={'state':'PASS','items':[]},project={'state':'FAIL','items':[{'name':'turnover','state':'FAIL','reason':'high to'}]},robustness={'state':'PASS','items':[]})))
            s.put(c,'limits',{'REGULAR_SUBMISSION':dict(day=platform_day(),at=s.now(),remaining=3,result='PASS')})
        prev_ok=self.client.post('/api/operator/preview',json={'id':'BSK001','action':'submit'}).json()
        self.assertTrue(prev_ok['can_proceed'])
        self.assertIn('turnover',prev_ok['warnings'][0]['message'])
        ready=self.client.get('/api/alphas',params={'tab':'候选池','grade':'B'}).json()
        self.assertEqual([(x['id'],x['grade']) for x in ready['items']],[('BSK001','B')])
        self.assertTrue(ready['items'][0]['ready'])
        self.assertFalse(ready['items'][0]['recommended'])
        with s.connect() as c:
            c.execute("delete from evidence where id='BSK001' and kind='pc'")
            s.put(c,'limits',{})
        self.assertEqual(self.client.get('/api/alphas',params={'tab':'候选池'}).json()['total'],0)
        self.assertEqual(self.client.get('/api/alphas',params={'tab':'待复查'}).json()['total'],1)
        # 5. Tag remove preview on ACTIVE selected asset
        prev_rm=self.client.post('/api/operator/preview',json={'id':'SUBACT1','action':'remove'}).json()
        self.assertTrue(prev_rm['can_proceed'])
        self.assertNotIn('PowerPoolSelected',prev_rm['new_tags'])
        self.assertIn('my_tag',prev_rm['new_tags'])

    def test_p0_ba_fast_slow_channels_and_yearly_stats(self):
        from backend.platform import verification as v
        with s.connect() as c:
            s.ingest(c,{'id':'YR001','route':'RA','expression':'rank(close)','settings':{'region':'USA','delay':1}},'test')
            c.execute("update alpha set sh=2,fit=1.2,turn=.2,gate_pass=1 where id='YR001'")
            self.screen_fixture(c)
            a.enqueue(c,'YR001')
        self.assertEqual(self.client.post('/api/checks',json={'ids':['YR001'],'mode':'yearly'}).status_code,200)
        # Fast worker claims details/yearly without being blocked by slow check/pc
        j_fast=v.claim_job(v.FAST_KINDS)
        self.assertIsNotNone(j_fast)
        self.assertIn(j_fast['kind'],v.FAST_KINDS)
        j_slow=v.claim_job(v.SLOW_KINDS)
        self.assertIsNotNone(j_slow)
        self.assertIn(j_slow['kind'],v.SLOW_KINDS)
        # Re-claiming while inflight never returns same job
        j_fast2=v.claim_job(v.FAST_KINDS)
        self.assertNotEqual((j_fast2['id'],j_fast2['kind']),(j_fast['id'],j_fast['kind']))
        with v.claim_lock:v._inflight.clear()
        # Yearly stats evidence parsing & detail API exposure
        yr_payload={
            'schema':{'name':'yearly-stats','properties':[
                {'name':'year','type':'year'},{'name':'pnl','type':'amount'},{'name':'bookSize','type':'amount'},
                {'name':'longCount','type':'integer'},{'name':'shortCount','type':'integer'},{'name':'turnover','type':'percent'},
                {'name':'sharpe','type':'decimal'},{'name':'returns','type':'percent'},{'name':'drawdown','type':'percent'},
                {'name':'margin','type':'permyriad'},{'name':'fitness','type':'decimal'},{'name':'stage','type':'string'}]},
            'records':[['2024',120000.0,20000000,900,850,0.08,1.95,0.06,0.02,0.0005,1.25,'IS'],
                       ['2025',150000.0,20000000,950,900,0.07,2.15,0.08,0.015,0.0006,1.42,'IS']]
        }
        with s.connect() as c:
            env=dict(http_status=200,state='COMPLETE',observed_at=s.now(),body=yr_payload)
            c.execute("insert or replace into evidence values('YR001','yearly',?,'COMPLETE',null,?)",(s.now(),s.js(env)))
        det=self.client.get('/api/detail/YR001').json()
        self.assertEqual(len(det['yearly']['rows']),2)
        self.assertEqual(det['yearly']['rows'][0]['year'],'2025')
        self.assertEqual(det['yearly']['rows'][0]['sharpe'],2.15)
        hm=self.client.get('/api/home').json()
        self.assertEqual(hm['queueSummary']['fast'],2)
        self.assertEqual(hm['queueSummary']['slow'],2)

    def test_p0_ba_vectorized_4y_corr_and_mis_solver(self):
        from backend.research import analytics as an
        import numpy as np
        # 1. 4-year PnL window slicing
        pts=[(f'{y:04d}-01-{(d%28)+1:02d}',float(i)) for i,(y,d) in enumerate((2019+k//10,k%10) for k in range(70))]
        sliced=an.slice_pnl_window(pts,4)
        self.assertLess(len(sliced),len(pts))
        self.assertEqual(sliced[-1][0],pts[-1][0])
        # 2. Vectorized correlation matches exact Pearson and respects same_region
        rng=np.random.default_rng(42)
        base=rng.normal(0,1,80)
        alt=rng.normal(0,1,80)
        dates=[f'2025-{(i//28)+1:02d}-{(i%28)+1:02d}' for i in range(80)]
        def make_pnl(arr):
            cum=np.cumsum(arr)*20000000
            return {'records':[[dates[i],float(cum[i])] for i in range(len(arr))]}
        with s.connect() as c:
            for aid,reg,mult,arr in [
                ('C01','USA',3.0,base),
                ('C02','USA',1.5,base*0.95+rng.normal(0,0.1,80)), # conflicts with C01
                ('C03','USA',2.0,alt),                            # independent of C01/C02
                ('C04','USA',1.2,base*0.99),                      # conflicts with submitted SUB_U
                ('SUB_U','USA',1.0,base),
                ('SUB_E','EUR',1.0,alt),                          # different region
            ]:
                is_sub=aid.startswith('SUB_')
                s.ingest(c,{'author':s.ACCOUNT,'id':aid,'route':'RA','type':'REGULAR','status':'ACTIVE' if is_sub else 'UNSUBMITTED',
                            'dateSubmitted':s.now() if is_sub else None,'expression':'rank(close)','settings':{'region':reg,'delay':1},
                            'is':{'sharpe':2.0,'fitness':1.2}},'test',asset=is_sub)
                if not is_sub:c.execute('update alpha set mult=? where id=?',(mult,aid))
                c.execute("insert or replace into evidence values(?,'pnl',?,'COMPLETE',null,?)",(aid,s.now(),s.js({'body':make_pnl(arr)})))
        # Comparing C01,C02,C03,C04 with pool (same_region=True): C01,C02,C04 conflict with SUB_U, so only C03 survives; SUB_E is ignored by same_region!
        res=self.client.post('/api/compare',json={'ids':['C01','C02','C03','C04'],'pool':True,'same_region':True,'threshold':0.7}).json()
        self.assertEqual(res['mis']['selected'],['C03'])
        self.assertEqual({x['id'] for x in res['mis']['pool_conflicted']},{'C01','C02','C04'})
        # Without pool: C01 & C02 & C04 form a conflict clique; C01 has highest mult (3.0) so MIS picks {C01, C03}!
        res_nopool=self.client.post('/api/compare',json={'ids':['C01','C02','C03','C04'],'pool':False,'threshold':0.7}).json()
        self.assertEqual(res_nopool['mis']['selected'],['C01','C03'])
        self.assertEqual(res_nopool['mis']['method'],'exact')
        self.assertEqual({d['id'] for d in res_nopool['mis']['dropped']},{'C02','C04'})

    def test_empty_quarter_resets_coverage(self):
        from datetime import date
        from backend.research import analytics
        self.assertEqual(analytics.date_window_preset('past1',date(2025,1,1))[:2],('2024-10-01','2024-12-31'))
        self.assertEqual(analytics._est_date_str('2025-01-01T02:00:00Z'),'2024-12-31')
        with s.connect() as c:
            s.put(c,'inventory',dict(quarter='2000Q1',used_fields=['example'],pyramids={'example':4}))
            self.assertFalse(a.coverage.current_inventory(c))
            s.put(c,'poolAt',s.now())
        a.coverage.rebuild()
        with s.connect() as c:
            inv=a.coverage.current_inventory(c)
            self.assertTrue(inv['complete'])
            self.assertEqual((inv['used_fields'],inv['used_operators'],inv['pyramids']),([],[],{}))
            matrix=analytics.pyramid_matrix(c,[dict(region='USA',delay=1,category='PV',alphaCount=9)])
            self.assertEqual((matrix['total_towers'],matrix['lit_towers']),(1,0))

    def test_p0_ba_pyramid_matrix_and_genius_live(self):
        from backend.research import analytics as an
        from datetime import date
        # Date window presets
        s_q,e_q,_=an.date_window_preset('quarter',date(2026,12,24))
        self.assertEqual((s_q,e_q),('2026-10-01','2026-12-31'))
        s_vf0,e_vf0,_=an.date_window_preset('vf0',date(2026,12,24))
        self.assertEqual((s_vf0,e_vf0),('2026-10-01','2026-12-31'))
        s_vf1,e_vf1,_=an.date_window_preset('vf1',date(2026,12,24))
        self.assertEqual((s_vf1,e_vf1),('2026-09-01','2026-11-30'))
        with s.connect() as c:
            s.put(c,'pyramidAlphas',dict(at=s.now(),pyramids=[
                {'region':'USA','delay':1,'category':{'id':'pv','name':'PV'},'alphaCount':0,'multiplier':1.2},
                {'region':'EUR','delay':1,'category':{'id':'analyst','name':'Analyst'},'alphaCount':0,'multiplier':1.4},
            ]))
            # Insert submitted alphas: 2 normal USA/D1/PV (lights tower), 1 zero-tower, 1 over-2-tower, 1 Super
            rows=[
                {'id':'PY01','type':'REGULAR','status':'ACTIVE','dateSubmitted':'2026-11-10T15:00:00Z','settings':{'region':'USA','delay':1},'pyramids':[{'name':'USA/D1/PV'}]},
                {'id':'PY02','type':'REGULAR','status':'ACTIVE','dateSubmitted':'2026-11-12T15:00:00Z','settings':{'region':'USA','delay':1},'pyramids':[{'name':'USA/D1/PV'}]},
                {'id':'PY03','type':'REGULAR','status':'ACTIVE','dateSubmitted':'2026-11-13T15:00:00Z','settings':{'region':'USA','delay':1},'pyramids':[]},
                {'id':'PY04','type':'REGULAR','status':'ACTIVE','dateSubmitted':'2026-11-14T15:00:00Z','settings':{'region':'USA','delay':1},'pyramids':[{'name':'USA/D1/PV'},{'name':'USA/D1/MODEL'},{'name':'USA/D1/NEWS'}]},
                {'id':'PY05','type':'SUPER','status':'ACTIVE','dateSubmitted':'2026-11-15T15:00:00Z','settings':{'region':'USA','delay':1},'selection':{'code':'s'},'combo':{'code':'c'}},
            ]
            for r in rows:s.ingest(c,{**r,'author':s.ACCOUNT},'test',asset=True)
            s.put(c,'geniusLive',dict(at=s.now(),summary={'performance':{'currentLevel':'EXPERT','currentQuarter':{'name':'2026-Q4'},'current':{'alphaCount':45,'pyramidCount':12}},'leaderboard':{'rank':88,'geniusLevel':'EXPERT'}},leader={'weightFactor':0.85,'valueFactor':0.62,'dailyOsmosisRank':14.5}))
        mat=self.client.get('/api/pyramids',params={'start':'2026-10-01','end':'2026-12-31'}).json()
        by_cat={r['category']:r for r in mat['rows']}
        self.assertEqual(by_cat['Super']['total'],1)
        self.assertEqual(by_cat['Regular']['total'],4)
        self.assertEqual(by_cat['无塔Regular']['total'],1)
        self.assertEqual(by_cat['超过2塔Regular']['total'],1)
        usa_pv=next(cell for cell in by_cat['PV']['cells'] if cell['region']=='USA' and cell['delay']==1)
        self.assertEqual(usa_pv['count'],3)
        self.assertEqual(usa_pv['useless'],1)
        self.assertEqual(usa_pv['effective'],2)
        self.assertEqual(usa_pv['lit'],2>=mat['threshold'])
        hm=self.client.get('/api/home').json()
        self.assertEqual(hm['genius']['level'],'EXPERT')
        self.assertTrue(hm['genius']['live'])
        self.assertEqual(hm['genius']['extras']['weightFactor'],0.85)

    def test_p0_ba_pure_ppa_and_zero_tower_alerts(self):
        from backend.platform import operator_ui as op
        from backend.platform.account_sync import platform_day
        op.init()
        with s.connect() as c:
            s.ingest(c,{'id':'PPA_PURE','route':'PPA','expression':'rank(close)','settings':{'region':'USA','delay':1},'is':{'sharpe':1.25,'fitness':0.8,'turnover':0.15}},'test')
            c.execute('insert into basket values(?,0)',('PPA_PURE',))
            details={'id':'PPA_PURE','type':'REGULAR','author':s.ACCOUNT,'status':'UNSUBMITTED',
                     'regular':{'code':'rank(close)'},'settings':{'region':'USA','delay':1},
                     'is':{'sharpe':1.25,'fitness':0.8,'turnover':0.15},'pyramids':[]}
            checks=[
                dict(name='LOW_SHARPE',result='FAIL',value=1.25,limit=1.58),
                dict(name='POWER_POOL_CORRELATION',result='PASS',value=0.32),
            ]
            for k,body in [('details',details),('check',{'checks':checks})]:
                env=dict(http_status=200,state='COMPLETE',observed_at=s.now(),body=body)
                c.execute('insert into evidence values(?,?,?,?,?,?)',('PPA_PURE',k,s.now(),'COMPLETE',None,s.js(env)))
            s.put(c,'decision:PPA_PURE',dict(at=s.now(),grade='B',verdicts=dict(platform='PASS',project='PASS',robustness='PASS'),
                  report=dict(route='PPA',ppa_grade='B',descriptions={'state':'PASS'},platform={'state':'PASS','items':[]},project={'state':'PASS','items':[]},robustness={'state':'PASS','items':[]})))
            s.put(c,'limits',{'REGULAR_SUBMISSION':dict(day=platform_day(),at=s.now(),remaining=3,result='PASS')})
        prev=self.client.post('/api/operator/preview',json={'id':'PPA_PURE','action':'submit'}).json()
        self.assertTrue(prev['can_proceed'])
        self.assertTrue(prev['pure_ppa'])
        codes={al['code'] for al in prev['alerts']}
        self.assertIn('PURE_PPA_LOCKOUT',codes)
        self.assertIn('ZERO_PYRAMID',codes)

    def test_p1_pnl_health_advanced_filters_catalog_draft_storage_and_sa_precheck(self):
        from backend.research import analytics as an
        from unittest.mock import Mock
        # 1. PnL curve health check
        flat_pts=[[f'2025-{(i//28)+1:02d}-{(i%28)+1:02d}',1000.0 if i>=10 else float(i*100)] for i in range(90)]
        h_flat=an.pnl_health(flat_pts)
        self.assertEqual(h_flat['status'],'FAIL')
        self.assertGreaterEqual(h_flat['max_zero_streak'],60)
        good_pts=[[f'{2020+(i//250):04d}-{((i%250)//22)+1:02d}-{((i%22))+1:02d}',float(i*123.4)] for i in range(1100)]
        h_good=an.pnl_health(good_pts)
        self.assertEqual(h_good['status'],'PASS')

        # 2. Alpha center advanced filters (unlit, max_ops, max_pc, max_sc, min_sh)
        with s.connect() as c:
            s.put(c,'inventory',{'quarter':a.coverage._quarter_bounds()[0],'complete':True,'pyramids':{'USA/D1/PV':5,'USA/D1/MODEL':1}})
            s.ingest(c,{'id':'FLT01','route':'RA','expression':'rank(ts_mean(close,5))','settings':{'region':'USA','delay':1},'is':{'sharpe':2.4,'fitness':1.5}},'test')
            s.ingest(c,{'id':'FLT02','route':'RA','expression':'rank(ts_mean(ts_rank(ts_std_dev(ts_delta(close,1),5),5),5))','settings':{'region':'USA','delay':1},'is':{'sharpe':1.8,'fitness':1.1}},'test')
            c.execute("update alpha set stage='ACTIVE',mult_info=?,meta=? where id='FLT01'",(s.js({'pyramids':[{'name':'USA/D1/MODEL'}]}),s.js({'metrics':{'prod_corr':0.42,'self_corr':0.31}})))
            c.execute("update alpha set stage='ACTIVE',mult_info=?,meta=? where id='FLT02'",(s.js({'pyramids':[{'name':'USA/D1/PV'}]}),s.js({'metrics':{'prod_corr':0.81,'self_corr':0.75}})))
            c.execute("update alpha set turn=.2,gate_pass=1 where id in ('FLT01','FLT02')")
            self.screen_fixture(c)
        q=lambda **kw: [x['id'] for x in self.client.get('/api/alphas',params={'tab':'研究池','group':'RA',**kw}).json()['items']]
        self.assertEqual(q(unlit='1'),['FLT01'])
        self.assertEqual(q(max_ops='3'),['FLT01'])
        self.assertEqual(q(max_pc='0.55'),['FLT01'])
        self.assertEqual(q(max_sc='0.5'),['FLT01'])
        self.assertEqual(q(min_sh='2.0'),['FLT01'])

        # 3. Catalog tables + PPA & SA description drafter
        with s.connect() as c:
            c.execute("insert into datasets values('mdl77','USA',1,'TOP3000','Model 77','model','ML alpha model',50,100,?)",(s.now(),))
            c.execute("insert into data_fields values('mdl77_score','USA',1,'TOP3000','mdl77','model','MATRIX','Composite earnings quality score',120,40,?)",(s.now(),))
            s.put(c,'operatorsCatalog',{'rank':{'description':'Cross-sectional rank'},'ts_mean':{'description':'Rolling time-series mean'}})
            s.ingest(c,{'id':'PPA_DR1','route':'PPA','expression':'rank(ts_mean(mdl77_score, 10))','settings':{'region':'USA','delay':1,'universe':'TOP3000','neutralization':'SUBINDUSTRY','decay':4}},'test')
            s.ingest(c,{'id':'SA_DR1','type':'SUPER','selection':{'code':'own && sharpe > 1.8'},'combo':{'code':'1'},'settings':{'region':'USA','delay':1,'selectionLimit':100,'selectionHandling':'POSITIVE'}},'test')
        cat=self.client.get('/api/catalog',params={'region':'USA','delay':'1','q':'mdl77'}).json()
        self.assertEqual(len(cat['datasets']),1)
        self.assertEqual(cat['fields'][0]['id'],'mdl77_score')
        d_ppa=self.client.get('/api/draft-description/PPA_DR1').json()
        self.assertTrue(d_ppa['valid'])
        self.assertGreaterEqual(d_ppa['length'],100)
        self.assertIn('mdl77_score',d_ppa['text'])
        d_sa=self.client.get('/api/draft-description/SA_DR1').json()
        self.assertTrue(d_sa['valid'])
        self.assertGreaterEqual(d_sa['selection_len'],100)
        self.assertGreaterEqual(d_sa['combo_len'],100)
        saved=self.client.post('/api/personal/description/SA_DR1',json=dict(d_sa,action='save',name='Edited',combo=d_sa['selection']))
        self.assertTrue(saved.json()['issues'])
        self.assertEqual(self.client.get('/api/draft-description/SA_DR1').json()['name'],'Edited')
        with patch('backend.platform.description_assist.config',return_value=dict(url='https://example.invalid',model='test')),patch('backend.platform.description_assist.requests.Session.post') as ask:
            ask.return_value.json.side_effect=[dict(choices=[dict(message=dict(content=s.js(dict(text=v))))]) for v in ('short',d_ppa['text'])]
            generated=self.client.post('/api/personal/description/PPA_DR1',json=dict(version=d_ppa['version'],action='generate'))
            self.assertEqual(generated.json()['text'],d_ppa['text'])
            self.assertEqual(ask.call_count,2)

        # 4. Storage stats, stale PnL cleanup (>90d), and VACUUM
        with s.connect() as c:
            c.execute("insert into evidence values('FLT02','pnl','2020-01-01T00:00:00+00:00','COMPLETE',null,?)",(s.js({'records':flat_pts}),))
            c.execute("insert into evidence values('FLT01','pnl',?,'COMPLETE',null,?)",(s.now(),s.js({'records':good_pts})))
        st0=self.client.get('/api/storage').json()
        self.assertEqual(st0['stale_pnl_count'],1)
        cln=self.client.post('/api/manage',json={'op':'cleanup_pnl','days':90}).json()
        self.assertEqual(cln['removed'],1)
        self.assertEqual(cln['storage']['stale_pnl_count'],0)
        vac=self.client.post('/api/manage',json={'op':'vacuum'}).json()
        self.assertIn('after_mb',vac)

        # 5. SA Selection read-only pre-check
        fake_resp=Mock(status_code=200,content=b'{"count":42,"results":["A1","A2"]}')
        fake_resp.json.return_value={'count':42,'results':['A1','A2']}
        with patch.object(a,'remote',return_value=fake_resp):
            chk=self.client.post('/api/sa-selection-check',json={'selection':'own','region':'USA','delay':1,'min_count':20}).json()
        self.assertTrue(chk['ok'])
        self.assertEqual(chk['count'],42)

    def test_batch_personal_tasks_and_live_resources(self):
        from backend.platform import account_sync as acc
        # 1. Batch personal flags / star / rating / nominate + agent boundary
        with s.connect() as c:
            s.ingest(c,{'id':'BP001','route':'UNCLASSIFIED','expression':'rank(close)','settings':{'region':'USA'}},'test')
            s.ingest(c,{'id':'BP002','route':'UNCLASSIFIED','expression':'rank(open)','settings':{'region':'USA'}},'test')
        self.assertEqual(self.client.post('/api/personal/batch',json={'ids':['BP001'],'star':1},headers={'x-agent-key':a.agentkey}).status_code,403)
        r_bp=self.client.post('/api/personal/batch',json={'ids':['BP001','BP002'],'star':1,'rating':'A','flag':'待优化','nominate':'PPA'}).json()
        self.assertEqual(r_bp['updated'],2)
        with s.connect() as c:
            rows=c.execute("select a.id,a.route,p.star,p.rating,p.flag from alpha a join personal p using(id) where a.id in ('BP001','BP002') order by a.id").fetchall()
            self.assertEqual([tuple(x) for x in rows],[('BP001','PPA',1,'A','待优化'),('BP002','PPA',1,'A','待优化')])

        # 2. Batch task claim / finish / delete (hub + mirror) + agent boundary
        t1=self.client.post('/api/task',json={'action':'create','title':'batch1','actor':'A'}).json()['id']
        t2=self.client.post('/api/task',json={'action':'create','title':'batch2','actor':'A'}).json()['id']
        with s.connect() as c:
            c.execute("insert into task values('m:batch','mirror batch','DONE','bot',1,'2026-12-24','{}',1)")
        self.assertEqual(self.client.post('/api/task/batch',json={'action':'delete','ids':[t1]},headers={'x-agent-key':a.agentkey}).status_code,403)
        c_res=self.client.post('/api/task/batch',json={'action':'claim','ids':[t1,t2,'m:batch'],'actor':'本人'}).json()
        self.assertEqual((c_res['ok'],c_res['skipped']),(2,1))
        f_res=self.client.post('/api/task/batch',json={'action':'finish','ids':[t1,t2],'actor':'本人'}).json()
        self.assertEqual(f_res['ok'],2)
        d_res=self.client.post('/api/task/batch',json={'action':'delete','ids':[t1,t2,'m:batch'],'actor':'本人'}).json()
        self.assertEqual((d_res['ok'],d_res['mirrors']),(3,1))
        with s.connect() as c:
            self.assertIn('m:batch',s.get(c,'hiddenTasks',[]))
            self.assertEqual(c.execute("select count(*) from task where id in (?,?,?)",(t1,t2,'m:batch')).fetchone()[0],0)

        # 3. Live resource bar derivation & accurate quarter SA own vs not_own classification
        day=acc.platform_day()
        with s.connect() as c:
            s.put(c,'daily',{'day':day,'at':s.now(),'submitted':2,'regular':1,'super':1,'simulations':1234})
            # Seed two Q4 submitted SUPER alphas whose stored route was generic 'SA' (1 own, 1 not(own))
            for sid,sel in [('SAQ01','own'),('SAQ02','not(own) && sharpe > 1.5')]:
                asset={'author':s.ACCOUNT,'id':sid,'type':'SUPER','status':'ACTIVE','dateSubmitted':s.now(),'settings':{'selectionHandling':'POSITIVE'},'selection':{'code':sel},'combo':{'code':'1'}}
                s.ingest(c,asset,'test',asset=True)
                c.execute("update alpha set route='SA' where id=?",(sid,))
            s.put(c,'limits',{
                'REGULAR_SUBMISSION':{'day':day,'at':'2020-01-01T00:00:00+00:00','used':0,'limit':4,'remaining':4,'result':'PASS'},
                'SUPER_SUBMISSION':{'day':day,'at':'2020-01-01T00:00:00+00:00','used':0,'limit':1,'remaining':1,'result':'PASS'},
                'NON_SELF_SUPER_ALPHA':{'day':day,'at':'2020-01-01T00:00:00+00:00','used':15,'limit':17,'remaining':2,'result':'PASS'},
            })
            res=acc.resources(c)
        self.assertEqual(res['limits']['REGULAR_SUBMISSION']['live_used'],1)
        self.assertEqual(res['limits']['REGULAR_SUBMISSION']['live_remaining'],3)
        self.assertEqual(res['limits']['REGULAR_SUBMISSION']['live_source'],'live')
        self.assertEqual(res['limits']['SUPER_SUBMISSION']['live_used'],1)
        self.assertEqual(res['limits']['SUPER_SUBMISSION']['live_remaining'],0)
        self.assertEqual(res['limits']['NON_SELF_SUPER_ALPHA']['live_used'],15)
        self.assertEqual(res['limits']['NON_SELF_SUPER_ALPHA']['live_remaining'],2)
        self.assertEqual((res['sa_quarter']['own'],res['sa_quarter']['not_own']),(1,1))
        self.assertEqual(res['sim_limit'],5000)

    def test_alpha_pyramids_abbr_and_lit_status(self):
        with s.connect() as c:
            s.put(c,'inventory',{'quarter':a.coverage._quarter_bounds()[0],'complete':True,'pyramids':{'USA/D1/MODEL':7,'USA/D1/SHORTINTEREST':1}})
            s.ingest(c,{'id':'PYV01','route':'RA','expression':'rank(close)','settings':{'region':'USA','delay':1},'is':{'sharpe':2.1,'fitness':1.4}},'test')
            s.ingest(c,{'id':'PYV02','route':'RA','expression':'rank(open)','settings':{'region':'USA','delay':1},'is':{'sharpe':1.9,'fitness':1.2}},'test')
            c.execute("update alpha set stage='ACTIVE',mult_info=? where id='PYV01'",(s.js({'pyramids':[{'name':'USA/D1/MODEL','multiplier':1.3}]}),))
            c.execute("update alpha set stage='ACTIVE',mult_info=? where id='PYV02'",(s.js({'pyramids':[{'name':'USA/D1/SHORTINTEREST','multiplier':1.1}]}),))
            c.execute("update alpha set turn=.2,gate_pass=1 where id in ('PYV01','PYV02')")
            self.screen_fixture(c)
        items={x['id']:x for x in self.client.get('/api/alphas',params={'tab':'研究池','group':'RA'}).json()['items']}
        self.assertEqual(items['PYV01']['pyramids'][0]['abbr'],'MDL')
        self.assertTrue(items['PYV01']['pyramids'][0]['lit'])
        self.assertEqual(items['PYV02']['pyramids'][0]['abbr'],'SI')
        self.assertFalse(items['PYV02']['pyramids'][0]['lit'])

    def test_genius_gate_and_priority(self):
        from backend.tasks import task_acceptance as ta
        from backend.research import analytics
        from backend.platform.verification import cfg
        row=dict(id='TEST0',submitted=None,stage='ACTIVE',flag=None,route='RA',
                 code='a(b(c(d(e(f(g(h(i(x)))))))))')
        result={}
        self.assertEqual(ta.match(None,row,dict(route='RA'),result),'Genius 算子超限')
        self.assertEqual(result['ops'],9)
        simple=dict(id='AAA',sh=2,operatorPenalty=0)
        complex_row=dict(id='BBB',sh=2.1,**s.complexity('a(b(c(d(e(f(x))))))',cfg['execution']))
        self.assertEqual(complex_row['operatorPenalty'],13)
        self.assertEqual(analytics.solve_mis([complex_row,simple],[('AAA','BBB',.9,90)])['selected'],['AAA'])

    def test_genius_operator_count_and_sorting(self):
        # Display, sorting and filtering use the same Genius distinct count.
        self.assertEqual(s.count_operators('rank(rank(group_backfill(x,g,10)))+add(x,y)'),2)
        self.assertEqual(s.complexity('rank(abs(log(sign(reverse(x)))))',s.policy()['execution'])['operatorPenalty'],3)
        self.assertEqual(s.count_operators('quantile(group_rank(ts_rank(ts_backfill(x, 120), 504), country))'),3)
        self.assertEqual(s.count_operators('-1*rank(ts_mean(ts_rank(x,126),3))'),4)
        self.assertEqual(s.count_operators('-group_rank(ts_decay_linear(x, 5), country)'),3)
        self.assertEqual(s.count_operators('3 * group_rank(a, sector) + 2 * group_rank(b, sector)'),3)
        self.assertEqual(s.count_operators('trade_when(ts_corr(close, volume, 5) < 0, rank(x), -1)'),4)
        with s.connect() as c:
            s.ingest(c,{'id':'OP001','route':'RA','expression':'-1*rank(ts_mean(x,5))','settings':{'region':'USA','delay':1},'is':{'sharpe':1.9,'fitness':1.1}},'test')
            s.ingest(c,{'id':'OP002','route':'RA','expression':'group_rank(ts_mean(ts_rank(ts_backfill(x,20),10),5),sector) + rank(y)','settings':{'region':'USA','delay':1},'is':{'sharpe':2.0,'fitness':1.2}},'test')
            c.execute("update alpha set stage='ACTIVE',turn=.2,gate_pass=1,ops_count=9,asset=? where id in ('OP001','OP002')",
                      (s.js(dict(regular=dict(operatorCount=9))),))
            s.put(c,'opsCountVer','platform_v1')
            self.screen_fixture(c)
        asc=self.client.get('/api/alphas',params={'tab':'研究池','group':'RA','sort':'ops','order':'asc'}).json()['items']
        self.assertEqual([(x['id'],x['ops']) for x in asc],[('OP001',3),('OP002',5)])
        from backend.api import hub
        with s.connect() as c:
            self.assertEqual(s.get(c,'opsCountVer'),'platform_v1')
            hub._backfill_ops_count(c)
            self.assertEqual(c.execute("select ops_count from alpha where id='OP002'").fetchone()[0],5)
        desc=self.client.get('/api/alphas',params={'tab':'研究池','group':'RA','sort':'ops','order':'desc'}).json()['items']
        self.assertEqual([x['id'] for x in desc],['OP002','OP001'])
        filt=self.client.get('/api/alphas',params={'tab':'研究池','group':'RA','max_ops':'4'}).json()['items']
        self.assertEqual([x['id'] for x in filt],['OP001'])
if __name__=='__main__':unittest.main()
