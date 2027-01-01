import unittest,tempfile,sqlite3
from unittest.mock import patch,Mock
from pathlib import Path
from backend.storage import storehub as st
from backend.api import actions as a
from backend.storage import snapshots as snap
from backend.platform import operator_ui as op
from backend.platform import verification as v
from backend.platform import account_sync as acc
from fastapi.testclient import TestClient

def seed_verified(c,i):
    details=dict(author=st.ACCOUNT,id=i,status='UNSUBMITTED',type='REGULAR',regular={'code':'rank(close)'},settings={})
    checks=[dict(name=k,result='PASS',value=.3) for k in ('PROD_CORRELATION','POWER_POOL_CORRELATION')]
    for k,body in [('check',dict(checks=checks)),('details',details),('pc',{'max':.3})]:
        env=dict(http_status=200,state='COMPLETE',observed_at=st.now(),body=body)
        c.execute('insert into evidence values(?,?,?,?,?,?)',(i,k,st.now(),'COMPLETE',None,st.js(env)))

class Release(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        for obj,key,value in [(st,'DB',self.base/'sandbox.sqlite'),(st,'DATA',self.base),(snap,'DATA',self.base)]:
            p=patch.object(obj,key,value);p.start();self.addCleanup(p.stop)
        st.setup();op.init()
        self.x={'author':st.ACCOUNT,'type':'REGULAR','id':'DEMO1','tags':['study'],
                'status':'ACTIVE','dateSubmitted':st.now(),'classifications':[{'id':'POWER_POOL_ELIGIBLE'}]}
        with st.connect() as c:st.ingest(c,self.x,'test',asset=True)
    def test_cancel_timeout_and_replay(self):
        s=Mock()
        with patch.object(op,'current',return_value=self.x),patch.object(v.client.local,'session',s,create=True),patch.object(op,'prompt',return_value=False) as prompt:
            p=op.preview('DEMO1','add')
            def dispatch(ref):
                with st.connect() as c:c.execute("insert into intents values(?,?,?,?,?,?,?)",(ref,'DEMO1','add',st.now(),'PREVIEW',st.js(p),''))
                self.assertTrue(op.gate.acquire(False))
                op.operate(p,ref)
            dispatch('a')
            s.patch.assert_not_called()
            prompt.return_value=True
            s.patch.side_effect=TimeoutError()
            dispatch('b')
            with st.connect() as c:self.assertEqual(c.execute("select state from intents where ref='b'").fetchone()[0],'UNCERTAIN')
            with self.assertRaises(ValueError):op.request_prompt('DEMO1','add')
            self.assertEqual(s.patch.call_count,1)
            self.assertEqual(s.patch.call_args.kwargs['json'],{'tags':['study',op.TAG]})
            self.x['tags'].append(op.TAG)
            op.verify('b')
            with st.connect() as c:self.assertEqual(c.execute("select state from intents where ref='b'").fetchone()[0],'VERIFIED')
            s.post.assert_not_called()
    def test_limits_are_scoped_to_the_endpoint(self):
        limited=Mock(status_code=429,headers={'Retry-After':'90'})
        detail=Mock(status_code=200)
        detail.json.return_value=self.x
        with patch.object(v,'_ensure_auth',return_value={}),patch.object(v.client,'request',side_effect=[limited,limited,detail]) as send:
            v.remote('/alphas/DEMO1/correlations/prod')
            v.remote('/users/self/alphas?limit=1')
            with self.assertRaises(RuntimeError):v.remote('/alphas/DEMO2/correlations/prod')
            with self.assertRaises(RuntimeError):v.remote('/users/self/alphas?limit=20')
            self.assertIsNone(op.cooldown_message())
            self.assertEqual(op.current('DEMO1'),self.x)
            self.assertEqual(send.call_count,3)
        v.note_rate_limit('/alphas/DEMO1/submit',limited,'POST')
        self.assertIn('提交接口冷却',op.cooldown_message())
        with st.connect() as c:
            self.assertEqual(v.cooldown_until(c,'check'),0)
            self.assertEqual(v.cooldown_until(c,'details'),0)
        v.note_rate_limit('/alphas/DEMO1/check',Mock(headers={'X-RateLimit-Scope':'account'}))
        with st.connect() as c:self.assertGreater(v.cooldown_until(c,'details'),st.time.time())

    def test_sc_receipt_removes_candidate_and_preserves_pc(self):
        from backend.api import hub
        i='MOCKSC'
        with st.connect() as c:
            st.ingest(c,dict(id=i,route='SA_NOT_OWN',metrics={},settings={}), 'test')
            c.execute("insert into basket values(?,1)",(i,))
            c.execute("insert into pc_outcome values(?,'SA_NOT_OWN',.31,?,null,null,0)",(i,st.now()))
            c.execute("insert into intents values('mock',?,'submit',?,'DISPATCHING','{}','')",(i,st.now()))
        res=Mock(status_code=403)
        res.json.return_value={'is':dict(checks=[dict(name='SELF_CORRELATION',result='FAIL',value=.75,limit=.7)],
                                         selfCorrelated=dict(records=[['OTHER1']]))}
        with patch.object(op,'remote',return_value=res):op.check_receipt('mock',i)
        with st.connect() as c:
            v.sync_pc_outcomes(c)
            self.assertFalse(c.execute('select 1 from basket where id=?',(i,)).fetchone())
            self.assertNotIn(i,v.platform_candidates(c))
            item=hub.view(c,c.execute(hub.prefix+' where a.id=?',(i,)).fetchone())
            self.assertEqual((item['stage'],item['pc'],item['sc'],item['ready']),('SC_DISCARDED',.31,.75,False))
            self.assertIn('OTHER1',item['rejection']['reason'])

    def test_submission_polling(self):
        from backend.tasks import work_queue as queue
        def seed(ref):
            with st.connect() as c:
                c.execute('insert into intents values(?,?,?,?,?,?,?)',(ref,'POLL1','submit',st.now(),'DISPATCHING',st.js(dict(id='POLL1',action='submit')),''))
        def row(ref):
            return next(x for x in queue.submissions('' if ref=='timeout' else st.datetime.now(queue.BEIJING).date().isoformat()) if x['key']=='submit:'+ref)
        seed('reject')
        fail=Mock(status_code=403,headers={})
        fail.json.return_value={'is':dict(checks=[dict(name='SELF_CORRELATION',result='FAIL',value=.707,limit=.7)],selfCorrelated=dict(records=[['OTHER1']]))}
        clock=[0]
        def wait(n):
            clock[0]+=n
            self.assertEqual(row('reject')['state'],'running')
        with patch.object(op,'time') as t,patch.object(op,'remote',side_effect=[Mock(status_code=202,headers={'Retry-After':'17'}),fail]) as read:
            t.monotonic.side_effect=lambda:clock[0]
            t.time.side_effect=lambda:st.time.time()
            t.sleep.side_effect=wait
            op.poll_receipt('reject','POLL1',Mock(headers={'Retry-After':'4'}))
            self.assertEqual(clock[0],21)
            self.assertEqual(read.call_count,2)
        r=row('reject')
        self.assertEqual((r['state'],r['tries']),('rejected',2))
        for part in ['0.707','0.7','OTHER1']:self.assertIn(part,r['note'])
        with st.connect() as c:
            st.ingest(c,dict(id='POLL1',route='RA',expression='rank(close)'), 'test')
            c.execute("insert into basket values('POLL1',1)")
        seed('pc_reject')
        fail.json.return_value['is']['checks'].append(dict(name='PROD_CORRELATION',result='FAIL',value=.8768))
        with patch.object(op,'remote',return_value=fail):
            op.check_receipt('pc_reject','POLL1')
        with st.connect() as c:
            v.route_pc(c,'POLL1')
            self.assertEqual(tuple(c.execute("select pc,discarded from pc_outcome where id='POLL1'").fetchone()),(.8768,1))
            self.assertFalse(c.execute("select 1 from basket where id='POLL1'").fetchone())
        seed('timeout')
        with patch.object(op,'time') as t,patch.object(op,'remote') as read:
            t.monotonic.side_effect=lambda:clock[0]
            t.time.return_value=st.time.time()
            t.sleep.side_effect=lambda n:clock.__setitem__(0,clock[0]+n)
            op.poll_receipt('timeout','POLL1',Mock(headers={'Retry-After':'4000'}))
            self.assertEqual(clock[0],3621)
            read.assert_not_called()
        self.assertEqual(row('timeout')['state'],'attention')

    def test_basket_batch_order_and_stop(self):
        ids=['WEB03','WEB01','WEB02','WEB04','WEB05']
        with st.connect() as c:
            for n,i in enumerate(ids):
                st.ingest(c,dict(id=i,route='RA',expression='rank(close)',settings={}), 'test')
                c.execute('insert into basket values(?,?)',(i,n))
                if n==1:continue
                seed_verified(c,i)
                vals=dict(platform='PASS',project='PASS',robustness='PASS')
                report=dict(route='RA',ra_grade='A',**{k:dict(state=v,items=[]) for k,v in vals.items()})
                st.put(c,'decision:'+i,dict(at=st.now(),verdicts=vals,report=report))
        client=TestClient(a.app,headers={'x-hub':a.token})
        path='/api/operator/batch'
        data=dict(basket=ids,ids=ids[:-1])
        def prepare():return client.post(path+'/preview',json=data).json()
        result=prepare()
        self.assertEqual(result['ids'],['WEB03','WEB02','WEB04'])
        self.assertEqual(client.post(path,json=dict(ids=ids,confirmation=result['confirmation'])).status_code,409)
        result=prepare()
        session=Mock()
        session.post.side_effect=iter([Mock(status_code=201,text='',headers={}),Mock(status_code=422,text='',json=Mock(return_value={'is':{'checks':[dict(name='PROD_CORRELATION',result='FAIL',value=.81)]}}))])
        def current(i):
            active=i=='WEB03' and session.post.called
            return dict(id=i,author=st.ACCOUNT,type='REGULAR',status='ACTIVE' if active else 'UNSUBMITTED',
                        dateSubmitted=st.now() if active else None,regular={'code':'rank(close)'},settings={})
        with patch.object(op,'current',side_effect=current),patch.object(op,'threading') as threads,patch.object(v.client.local,'session',session,create=True),patch.object(op,'refresh_pool'),patch.object(acc,'submission_changed'):
            body=dict(ids=result['ids'],confirmation=result['confirmation'])
            with st.connect() as c:c.execute("update basket set pos=pos+100 where id='WEB01'")
            with patch.object(op,'time') as clock:
                clock.monotonic.return_value=float('inf')
                batch=client.post(path,json=body).json()['batch']
            args=threads.Thread.call_args.kwargs
            with patch.object(op,'remote',return_value=Mock(status_code=200,headers={})) as read,patch.object(op.time,'sleep'):
                args['target'](*args['args'])
                read.assert_called_once_with('/alphas/WEB03/submit')
            rows=client.get(path+'/'+batch).json()['items']
            self.assertEqual([r['state'] for r in rows],['VERIFIED','REJECTED','NOT_SENT'],rows)
            with st.connect() as c:
                self.assertEqual(c.execute("select discarded from pc_outcome where id='WEB02'").fetchone()[0],1)
            self.assertEqual([r.args[0].split('/')[-2] for r in session.post.call_args_list],['WEB03','WEB02'])
            self.assertEqual(client.post(path,json=body).status_code,409)

    def test_web_submit_is_single_use_without_content_or_time_limit(self):
        i='WEB01'
        client=TestClient(a.app,headers={'x-hub':a.token})
        payload=dict(id=i,action='submit')
        with st.connect() as c:
            st.ingest(c,dict(id=i,route='RA',expression='rank(close)',settings={}), 'test')
            c.execute('insert into basket values(?,0)',(i,))
            seed_verified(c,i)
            vals=dict(platform='PASS',project='PASS',robustness='PASS')
            report=dict(route='RA',ra_grade='A',**{k:dict(state=v,items=[]) for k,v in vals.items()})
            st.put(c,'decision:'+i,dict(at=st.now(),verdicts=vals,report=report))
            st.put(c,'limits',{'REGULAR_SUBMISSION':dict(day=acc.platform_day(),at=st.now(),remaining=2,result='PASS')})
        def prepare():return client.post('/api/operator/preview',json=payload).json()['confirmation']
        def submit(token):return client.post('/api/operator',json=dict(**payload,confirmation=token))
        token=prepare()
        with st.connect() as c:st.put(c,'cooldown:details',st.time.time()+300)
        self.assertIn('接口冷却',submit(token).json()['detail'])
        cooling=client.post('/api/operator/preview',json=payload).json()
        self.assertIn('北京时间',cooling['cooling'])
        self.assertNotIn('confirmation',cooling)
        with st.connect() as c:
            self.assertFalse(c.execute('select 1 from intents').fetchone())
            st.put(c,'cooldown:details',0)
        remote=dict(id=i,type='REGULAR',status='UNSUBMITTED',regular={'code':'rank(close)'},settings={})
        session=Mock()
        session.post.return_value.status_code=422
        session.post.return_value.json.return_value={'detail':'SELF_CORRELATION above limit'}
        with patch.object(op,'prompt') as prompt,patch.object(op,'current',return_value=remote) as current,patch.object(op,'threading') as threads,patch.object(v.client.local,'session',session,create=True):
            self.assertEqual(submit(None).status_code,409)
            token=prepare()
            with st.connect() as c:
                c.execute("update alpha set code='rank(open)',settings=? where id=?",(st.js(dict(delay=1)),i))
            remote.update(regular={'code':'rank(high)'},settings=dict(delay=0))
            with st.connect() as c:c.execute("insert into basket values('OTHER',1)")
            with st.connect() as c:
                c.execute("insert into intents values('other','OTHER','submit',?,'UNCERTAIN','{}','pending')",(st.now(),))
            threads.Thread.assert_not_called()
            with st.connect() as c:st.put(c,'limits',{})
            with patch.object(op,'time') as clock:
                clock.monotonic.return_value=float('inf')
                result=submit(token)
            self.assertEqual(result.status_code,200,result.text)
            self.assertNotIn('Windows',result.json()['message'])
            op.operate(*threads.Thread.call_args.kwargs['args'])
            self.assertEqual(submit(token).status_code,409)
            prompt.assert_not_called()
            current.assert_called_once_with(i)
            session.post.assert_called_once()
            self.assertTrue(session.post.call_args.args[0].endswith('/alphas/WEB01/submit'))
            with st.connect() as c:
                self.assertTrue(c.execute('select 1 from basket where id=?',(i,)).fetchone())
                self.assertIn(i,v.platform_candidates(c))
                self.assertNotIn(i,v.platform_candidates(c,review=True))
            rows=client.get('/api/work-queue').json()['items']
            rejected=next(x for x in rows if x['kind']=='submit' and x['alpha']==i)
            self.assertEqual(rejected['state'],'rejected')
            self.assertIn('SELF_CORRELATION above limit',rejected['note'])
    def test_automatic_description_on_confirm(self):
        from backend.platform import description_assist as ai
        import copy
        ppa='Idea: '+('Research '*12)+'\nRationale for data used: Price.\nRationale for operators used: Rank.'
        for route in ['PPA','SA_OWN','SA_NOT_OWN']:
            i='AUTO_'+route
            sa=route!='PPA'
            doc=dict(id=i,author=st.ACCOUNT,status='UNSUBMITTED',settings={},type='SUPER' if sa else 'REGULAR')
            if sa:doc.update(name='Original',selection=dict(code='own',description='S'*110+'.'),combo=dict(code='1'))
            else:doc.update(regular=dict(code='rank(close)'))
            with st.connect() as c:
                st.ingest(c,doc,'test')
                c.execute('update alpha set route=? where id=?',(route,i))
                c.execute("insert into screen_result values(?,?,1,'CORRELATED')",(i,i))
                if sa:
                    c.execute("insert into pc_outcome values(?,?,.4,?,'A',null,0)",(i,route,st.now()))
                    c.execute("update alpha set region='USA' where id=?",(i,))
                    records=[[f'2020-{1+k//25:02}-{1+k%25:02}',k*k] for k in range(40)]
                    c.execute("insert into evidence values(?,'pnl',?,'COMPLETE',null,?)",(i,st.now(),st.js(dict(records=records))))
                else:st.put(c,'ppaPPC:'+i,dict(value=.3))
                c.execute('insert into basket values(?,?)',(i,len(i)))
            session=Mock()
            session.post.return_value=Mock(status_code=422)
            def write(url,json,**kwargs):
                self.assertEqual(set(json),{'combo'} if sa else {'regular'})
                if route!='SA_NOT_OWN':
                    for k,change in json.items():doc[k].update(change)
                return Mock(status_code=200)
            session.patch.side_effect=write
            draft=dict(name='new',selection='X'*110+'.',combo='C'*420+'.') if sa else dict(text=ppa)
            with patch.object(op,'current',side_effect=lambda _:copy.deepcopy(doc)),patch.object(ai,'generate',return_value=draft) as gen,patch.object(v.client.local,'session',session,create=True),patch.object(op,'threading') as threads,patch.object(op.time,'sleep'):
                if sa:
                    with st.connect() as c:order=[r[0] for r in c.execute('select id from basket order by pos')]
                    view=op.batch_preview(order,[i])
                else:view=op.prepare_preview(i,'submit')
                gen.assert_not_called()
                session.patch.assert_not_called()
                if sa:op.start_batch([i],view['confirmation'])
                else:op.request_prompt(i,'submit',view['confirmation'])
                args=threads.Thread.call_args.kwargs
                args['target'](*args['args'])
                gen.assert_called_once()
                session.patch.assert_called_once()
                if route=='SA_NOT_OWN':
                    session.post.assert_not_called()
                    with st.connect() as c:self.assertEqual(c.execute('select state from intents where id=?',(i,)).fetchone()[0],'NOT_SENT')
                else:
                    session.post.assert_called_once()
                    self.assertEqual(ai.fill_missing(route,doc),{})
                    gen.assert_called_once()

    def test_direct_sa_without_details_or_check(self):
        i='DIRECT1'
        doc=dict(id=i,author=st.ACCOUNT,type='SUPER',settings={'region':'USA'},status='UNSUBMITTED',
                 selection=dict(code='own'),combo=dict(code='1'))
        with st.connect() as c:
            st.ingest(c,doc,'test')
            c.execute("update alpha set route='SA_OWN' where id=?",(i,))
            c.execute("insert into screen_result values(?,?,1,'CORRELATED')",(i,i))
            c.execute("insert into pc_outcome values(?,'SA_OWN',.4,?,'A',null,0)",(i,st.now()))
        doc.update(name='Example')
        doc['selection']['description']='S'*120+'.'
        doc['combo']['description']='C'*120+'.'
        with patch.object(op,'current',return_value=doc), patch('backend.api.actions.returns',return_value={k:k for k in range(40)}):
            ready=op.prepare_preview(i,'submit')
            self.assertTrue(ready.get('confirmation'),ready)
            self.assertEqual(op.preview(i,'submit')['id'],i)
            with st.connect() as c:c.execute('update pc_outcome set pc=.8 where id=?',(i,))
            with self.assertRaises(ValueError):op.consume_confirmation(i,ready['confirmation'])

    def test_sa_preparation_and_manual_confirmation(self):
        for route,expr in [('SA_OWN','own'),('SA_NOT_OWN','not(own)')]:
            i=route
            body=dict(id=i,type='SUPER',author=st.ACCOUNT,status='UNSUBMITTED',name='Example',
                      settings=dict(simulationMode='FULL',selectionHandling='POSITIVE'),
                      selection=dict(code=expr),combo=dict(code='1'))
            body['is']=dict(sharpe=2,fitness=1.2)
            checks=[dict(name=k,result='PASS') for k in ('LOW_SHARPE','LOW_FITNESS','LOW_TURNOVER',
                'HIGH_TURNOVER','LOW_SUB_UNIVERSE_SHARPE','CONCENTRATED_WEIGHT','SELF_CORRELATION',
                'IS_LADDER_SHARPE','PROD_CORRELATION','SELECTION_DESCRIPTION_LENGTH')]
            checks.append(dict(name='SUPER_SUBMISSION',result='PASS',value=0,limit=1))
            if route=='SA_NOT_OWN':
                checks.append(dict(name='NON_SELF_SUPER_ALPHA',result='PASS',value=1,limit=2))
            checks.append(dict(name='COMBO_DESCRIPTION_LENGTH',result='FAIL',value=0,limit=100))
            def assess():
                with st.connect() as c:
                    for k,b in [('details',body),('check',dict(checks=checks))]:
                        env=dict(body=b,observed_at=st.now(),state='COMPLETE',http_status=200)
                        c.execute('insert or replace into evidence values(?,?,?,?,?,?)',(i,k,st.now(),'COMPLETE',None,st.js(env)))
                    v.assess(c,i)
            with st.connect() as c:
                st.ingest(c,body,'test')
                if route=='SA_OWN':c.execute("update alpha set route='SA' where id=?",(i,))
                c.execute('insert into basket values(?,?)',(i,len(i)))
            assess()
            with patch.object(op,'current',return_value=body):prev=op.prepare_preview(i,'submit')
            self.assertEqual(prev['verdicts']['platform'],'PASS')
            self.assertFalse(prev['blockers'])
            self.assertIn('combo',' '.join(prev['materials']).lower())
            self.assertIn('confirmation',prev)
            body['selection']['description']='S'*110+'.'
            body['combo']['description']='C'*110+'.'
            checks[-1].update(result='PASS',value=112)
            assess()
            with patch.object(op,'current',return_value=body):ok=op.prepare_preview(i,'submit')
            self.assertTrue(ok.get('confirmation'),ok)
            self.assertEqual(ok['route'],route)
            self.assertEqual(ok['verdicts']['project'],'FAIL')
            with patch.object(op,'current',return_value=body):
                self.assertEqual(op.preview(i,'submit')['id'],i)
                body['combo']['code']='2'
                body['settings']['decay']=7
                self.assertEqual(op.preview(i,'submit')['id'],i)
                body['combo']['code']='1'
            if route=='SA_NOT_OWN':
                with st.connect() as c:
                    limits=st.get(c,'limits',{})
                    limits['NON_SELF_SUPER_ALPHA'].update(remaining=0,result='FAIL')
                    st.put(c,'limits',limits)
                self.assertTrue(op.inspect_preview(i,'submit')['can_proceed'])
            checks[8]['result']='FAIL'
            assess()
            self.assertEqual(op.inspect_preview(i,'submit')['verdicts']['platform'],'FAIL')

    def test_real_confirmation_unreachable_from_mcp(self):
        client=TestClient(a.app)
        for p in ['/api/operator','/api/manage']:
            self.assertEqual(client.post(p,headers={'x-agent-key':a.agentkey},json={'action':'submit'}).status_code,403)
    def test_history_resume(self):
        def row(i):return {**self.x,'id':i,'dateCreated':'2026-01-01T00:00:00+00:00','is':{'sharpe':1},'regular':{'code':'rank(open)'}}
        pages=[dict(count=3,results=[row('one'),row('two')]),dict(count=3,results=[row('three')])]
        with patch.object(acc,'by_user',side_effect=pages) as read:
            self.assertTrue(acc.import_page());self.assertFalse(acc.import_page())
            self.assertEqual(read.call_args.args[0]['offset'],2)
            with st.connect() as c:self.assertEqual(st.get(c,'history')['read'],3)
    def test_snapshot_corruption(self):
        st.stash(b'original research')
        f=snap.snapshot()
        self.assertEqual(snap.restore(f,self.base/'fresh'),1)
        with self.assertRaises(FileExistsError):snap.restore(f,self.base/'fresh')
        key=st.read(f)['db'][0]
        (f.parent/'chunks'/key[:2]/key).write_bytes(b'broken')
        with self.assertRaises(ValueError):snap.restore(f,self.base/'bad')
    def test_quota_history(self):
        i='HIST1'
        with st.connect() as c:
            st.ingest(c,dict(id=i,route='RA',expression='rank(close)'),'test')
            st.put(c,'passed:'+i,dict(route='RA',at='2026-01-01T00:00:00Z'))
            c.execute('insert into evidence values(?,?,?,?,?,?)',(i,'check',st.now(),'COMPLETE',None,'{}'))
            items=[dict(name='REGULAR_SUBMISSION',state='FAIL'),dict(name='SELF_CORRELATION',state='UNKNOWN')]
            def visible():
                st.put(c,'decision:'+i,dict(at=st.now(),report=dict(route='RA',platform=dict(state='FAIL',items=items))))
                return a.listing(c)['total']
            self.assertEqual(visible(),1)
            self.assertEqual(a.listing(c,tab='待复查')['total'],0)
            items[1]['state']='FAIL'
            self.assertEqual(visible(),1)

    def test_submission_evidence(self):
        i='DUMMY'
        with st.connect() as c:
            st.ingest(c,dict(id=i,route='RA',expression='rank(close)'),'test')
            c.execute('insert into basket values(?,0)',(i,))
            row=a.single(c,i)
            with self.assertRaises(ValueError):op.submission_evidence(c,i,row)
            seed_verified(c,i)
            vals=dict(platform='PASS',project='UNKNOWN',robustness='UNKNOWN')
            report=dict(route='RA',ra_grade='A',**{k:dict(state=v,items=[]) for k,v in vals.items()})
            report['project']['items']=[dict(name='ra_bank_rate',state='UNKNOWN')]
            def save():st.put(c,'decision:'+i,dict(at=st.now(),verdicts=vals,report=report))
            save()
            c.commit()
            self.assertTrue(op.basket_readiness(c,row)['ok'])
            with patch.object(acc,'submission_limits') as refresh:
                self.assertTrue(op.prepare_preview(i,'submit')['ok'])
                refresh.assert_not_called()
            st.put(c,'limits',{'REGULAR_SUBMISSION':dict(day=acc.platform_day(),at=(st.datetime.now(st.timezone.utc)-acc.timedelta(hours=1)).isoformat(),remaining=4,result='PASS')})
            st.put(c,'cooldown:details',st.time.time()+60)
            c.commit()
            with patch.object(acc,'submission_limits') as refresh:
                blocked=op.prepare_preview(i,'submit')
                refresh.assert_not_called()
                self.assertTrue(blocked['can_proceed'])
                self.assertEqual(blocked['remaining'],4)
            st.put(c,'cooldown:details',0)
            st.put(c,'limits',{'REGULAR_SUBMISSION':dict(day=acc.platform_day(),at=st.now(),remaining=2,result='PASS')})
            self.assertEqual(op.submission_evidence(c,i,row)['remaining'],2)
            c.commit()
            self.assertTrue(op.inspect_preview(i,'submit')['can_proceed'])
            vals['project']=report['project']['state']='FAIL'
            report['project']['items'][0]['state']='FAIL'
            report['ra_grade']='B'
            save()
            self.assertTrue(op.submission_evidence(c,i,row)['warnings'])
            report['project']['items'][0]['name']='maxTrade_sharpe'
            report['ra_grade']=None
            vals['robustness']=report['robustness']['state']='FAIL'
            save()
            self.assertEqual(len(op.submission_evidence(c,i,row)['warnings']),2)
            row['route']=report['route']='PPA'
            report['descriptions']={'state':'PASS'}
            save()
            self.assertTrue(op.submission_evidence(c,i,row)['warnings'])
            vals['platform']=report['platform']['state']='FAIL'
            save()
            with self.assertRaises(ValueError):op.submission_evidence(c,i,row)
            vals['platform']=report['platform']['state']='PASS'
            row['route']=report['route']='RA'
            save()
            c.execute("update evidence set at='2020-01-01T00:00:00Z' where kind='check'")
            self.assertEqual(op.submission_evidence(c,i,row)['remaining'],2)
    def test_pool_and_basket_reuse_same_check_across_pool_changes(self):
        i='VALID1'
        with st.connect() as c:
            st.ingest(c,dict(id=i,route='RA',expression='rank(close)',settings={}), 'test')
            seed_verified(c,i)
            verdicts=dict(platform='PASS',project='UNKNOWN',robustness='UNKNOWN')
            report=dict(route='RA',**{k:dict(state=x,items=[]) for k,x in verdicts.items()})
            st.put(c,'decision:'+i,dict(at=st.now(),verdicts=verdicts,report=report))
            c.execute('insert into basket values(?,0)',(i,))
            self.assertIn(i,a.platform_candidates(c))
            self.assertTrue(op.basket_readiness(c,a.single(c,i))['ok'])
            st.put(c,'poolChange',st.now())
            self.assertIn(i,a.platform_candidates(c))
            self.assertNotIn(i,a.platform_candidates(c,review=True))
            self.assertTrue(op.basket_readiness(c,a.single(c,i))['ok'])
            v.enqueue(c,i)
            self.assertEqual([r[0] for r in c.execute('select kind from jobs')],['check'])

    def test_comparison_from_raw_row(self):
        with st.connect() as c:
            st.ingest(c,dict(id='trial',route='RA',expression='rank(close)',settings={'region':'USA'}),'test')
        with patch.object(a,'returns',side_effect=lambda c,i:{n:float(n) for n in range(50)}):
            data=a.compare({'ids':['trial'],'pool':True})
        self.assertEqual(data['external'][0][2],1)
        self.assertEqual(data['items'][0]['id'],'trial')
    def test_correlation(self):
        x={n:float(n) for n in range(60)}
        self.assertEqual(a.paired(x,{i:-v for i,v in x.items()}),[-1.,60])
        self.assertIsNone(a.paired(x,dict.fromkeys(x,2)))
if __name__=='__main__':unittest.main()
