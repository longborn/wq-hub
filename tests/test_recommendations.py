import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from backend.api import actions as api
from backend.research import recommendations as rec
from backend.storage import storehub as st
from tests.test_release import seed_verified


def seed(c, aid='DEMO01'):
    st.ingest(c,dict(id=aid,route='RA',expression='rank(close)',settings={}), 'test')
    c.execute("update alpha set stage='ACTIVE',sh=2.3,fit=1.6,turn=.15,dd=.05,ret=.1,region='USA' where id=?", (aid,))
    seed_verified(c,aid)
    c.execute("update evidence set val=.3 where id=? and kind='pc'",(aid,))
    from datetime import date,timedelta
    records=[[(date(2019,1,1)+timedelta(days=k)).isoformat(),k+k%3] for k in range(1100)]
    c.execute("insert into evidence values(?, 'pnl',?,'COMPLETE',null,?)",
              (aid,st.now(),st.js(dict(body=dict(records=records)))))
    vals=dict(platform='PASS',project='PASS',robustness='PASS')
    report=dict(route='RA',ra_grade='A',**{k:dict(state=v,items=[]) for k,v in vals.items()})
    st.put(c,'decision:'+aid,dict(at=st.now(),verdicts=vals,report=report,pc=.25))
    st.put(c,'poolAt',st.now())
    st.put(c,'limits',{rec.REG:dict(day=rec.account.platform_day(),at=st.now(),remaining=2,result='PASS')})


class DailyPlan(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key,value in [('DB',Path(tmp.name)/'db.sqlite'),('DATA',Path(tmp.name))]:
            p=patch.object(st,key,value);p.start();self.addCleanup(p.stop)
        st.setup();api.operator_ui.init()
        with st.connect() as c:seed(c)
        self.client=TestClient(api.app,headers={'x-hub':api.token})

    def plan(self):
        return self.client.get('/api/recommendations').raise_for_status().json()

    def test_plan_reuses_unchanged_inputs(self):
        with patch.object(rec,'build',wraps=rec.build) as build:
            self.plan()
            with st.connect() as c:st.put(c,'statusPoll',dict(at=st.now(),errors={}))
            self.plan()
            self.assertEqual(build.call_count,1)
            with st.connect() as c:c.execute("update alpha set mult=3 where id='DEMO01'")
            self.plan()
            self.assertEqual(build.call_count,2)

    def test_first_queries_are_not_repeat_reviews(self):
        with st.connect() as c:
            for aid,phase in [('WAIT1','SCREEN'),('WAIT2','CORRELATED'),('WAIT3','PLATFORM')]:
                st.ingest(c,dict(id=aid,route='RA',expression='rank(open)'), 'test')
                c.execute('insert into screen_result values(?,?,1,?)',(aid,aid,phase))
        self.assertEqual([x['id'] for x in self.plan()['review']],['WAIT3'])

    def test_daily_skip_restore_basket(self):
        self.assertEqual(self.plan()['main'][0]['id'],'DEMO01')
        for op, expected in [('recommendSkip',0),('recommendRestore',1)]:
            self.client.post('/api/manage',json=dict(op=op,id='DEMO01')).raise_for_status()
            self.assertEqual(len(self.plan()['main']),expected)
        api.manage(dict(op='basket',prev=[],ids=['DEMO01']))
        self.assertFalse(self.plan()['main'])
        with st.connect() as c:self.assertFalse(c.execute('select 1 from intents').fetchone())

    def test_pool_changed_and_expired_quotas(self):
        with st.connect() as c:st.put(c,'limits',{})
        self.assertEqual(self.plan()['counts']['blocked'],1)
        with st.connect() as c:st.put(c,'poolChange',st.now())
        self.assertEqual(self.plan()['counts']['review'],0)
        self.assertEqual(self.plan()['counts']['blocked'],1)
        self.assertFalse(self.plan()['main'])

    def test_total_multiplier_not_lighting_progress(self):
        base=self.plan()['main'][0]
        self.assertIsNone(base['mult'])
        self.assertEqual(base['parts'][3],0)
        with st.connect() as c:
            info=dict(source='calc',pyramid_mult=2,theme_mult=1,pyramids=[{'name':'abc'}])
            c.execute('update alpha set mult=2,mult_info=?',(st.js(info),))
            st.put(c,'inventory',{'pyramids':{'abc':2}})
        plan=self.plan()
        item=plan['main'][0]
        self.assertEqual(item['mult'],2)
        self.assertEqual(item['multSource'],'calc')
        self.assertEqual(item['parts'][3],0)
        self.assertEqual(item['score'],base['score'])
        with st.connect() as c:st.put(c,'inventory',{'pyramids':{'abc':3}})
        self.assertEqual(item,self.plan()['main'][0])

    def test_ra_score_drives_ranking_and_multiplier_is_context(self):
        with st.connect() as c:
            seed(c,'DEMO02')
            c.execute("update alpha set sh=2.5 where id='DEMO02'")
            c.execute("update alpha set mult=1 where id='DEMO01'")
            c.execute("update alpha set mult=3.5,mult_info=? where id='DEMO02'",(st.js({'source':'check'}),))
        plan=self.plan()
        self.assertEqual(plan['main'][0]['id'],'DEMO02')
        self.assertEqual(plan['main'][0]['multSource'],'check')
        self.assertAlmostEqual(sum(plan['main'][0]['parts']),plan['main'][0]['score'])
        self.assertEqual(plan['alternatives'][0]['parts'][3],0)

    def test_below_line_is_an_alternative(self):
        with st.connect() as c:
            c.execute("update alpha set sh=1.3,fit=1.0")
            c.execute("update evidence set val=.69 where kind='pc'")
        plan=self.plan()
        self.assertFalse(plan['main'])
        self.assertFalse(plan['alternatives'][0]['raScorePass'])

    def test_is_only_and_multiple_theme_receipts(self):
        from backend.research import ra_score
        checks=[dict(name='MATCHES_THEMES',result='PASS',themes=[dict(name='Example')]),
                dict(name='MATCHES_THEMES',result='WARNING',themes=[dict(name='Other')])]
        self.assertEqual(ra_score.bonuses({},checks),(True,False))
        with st.connect() as c:
            c.execute('update alpha set settings=?',(st.js(dict(endDate='2020-12-31')),))
            row=c.execute('select * from alpha').fetchone()
            self.assertIsNone(ra_score.for_row(c,row,st.policy())['raScorePass'])

    def test_ra_score_boundary_before_display_rounding(self):
        with st.connect() as c:
            from backend.research import ra_score
            c.execute("update evidence set val=.2 where kind='pc'")
            row=dict(c.execute('select * from alpha').fetchone())
            row.update(sh=1,fit=.9,turn=.2)
            exact=ra_score.for_row(c,row,st.policy())
            self.assertEqual(exact['raScore'],65)
            self.assertTrue(exact['raScorePass'])
            row['sh']=.9999
            near=ra_score.for_row(c,row,st.policy())
            self.assertEqual(round(near['raScore'],2),65)
            self.assertFalse(near['raScorePass'])

    def test_no_research_gate(self):
        with st.connect() as c:
            d=st.get(c,'decision:DEMO01')
            d['verdicts'].update(project='FAIL',robustness='UNKNOWN')
            d['report'].pop('ra_grade')
            st.put(c,'decision:DEMO01',d)
        self.assertFalse(self.plan()['main'][0]['priority'])

    def test_time_and_once(self):
        self.assertIsNone(rec.due_day(datetime(2026,12,25,13,59,tzinfo=timezone.utc)))
        self.assertEqual(rec.due_day(datetime(2026,12,25,14,tzinfo=timezone.utc)),'2026-12-25')
        with st.connect() as c:st.put(c,'recommendSync',dict(scheduled='2026-12-25'))
        with patch.dict(os.environ,WQ_OFFLINE='0'),patch.object(rec,'due_day',return_value='2026-12-25'), \
             patch.object(rec.verify,'refresh_pool') as pool,patch.object(rec.account,'daily_account'), \
             patch.object(rec.account,'refresh_genius'),patch.object(rec.coverage,'rebuild'), \
             patch.object(rec.operator_ui,'current',return_value=dict(status='UNSUBMITTED')), \
             patch.object(rec.account,'submission_limits') as probe:
            self.assertTrue(rec.refresh(api.recommendation_plan))
            self.assertFalse(rec.refresh(api.recommendation_plan))
            pool.assert_called_once()
            probe.assert_not_called()
        with st.connect() as c:self.assertTrue(st.get(c,'recommendSnapshot:'+rec.account.platform_day())['main'])

    def test_external_submission_and_stale_basket(self):
        with st.connect() as c:
            seed(c,'DEMO02')
            seed(c,'DEMO03')
            c.execute("update alpha set submitted=? where id='DEMO02'",(st.now(),))
            c.executemany('insert into basket values(?,?)',[('DEMO01',0),('DEMO02',1)])
        def detail(i):
            if i=='DEMO03':return dict(status='PENDING')
            return dict(id=i,author=st.ACCOUNT,type='REGULAR',status='ACTIVE',dateSubmitted=st.now())
        with patch.object(rec.verify,'refresh_pool'),patch.object(rec.account,'daily_account'),patch.object(rec.operator_ui,'current',side_effect=detail):
            audit=rec.reconcile_candidates()
        self.assertEqual(audit,dict(checked=3,submitted=['DEMO01','DEMO02'],pending=['DEMO03']))
        with st.connect() as c:
            self.assertFalse(c.execute('select 1 from basket').fetchone())
            self.assertNotIn('DEMO01',rec.verify.platform_candidates(c))
            st.put(c,'recommendSync',dict(audit=audit))
        self.assertFalse(self.plan()['main'])
        self.assertEqual(self.plan()['review'][0]['id'],'DEMO03')

    def test_combination_quota_and_missing_pairs(self):
        def item(i,score,cost):
            return dict(id=i,score=score,cost=cost,sa=rec.SUPER in cost,priority=True,pure=False,
                        fp=i,parts=[score,0,0,0],fields={'shared'},ops=set(),simpler=0)
        items=[item('A',85,[rec.REG]),item('B',76,[rec.REG]),item('C',70,[rec.REG]),
               item('D',80,[rec.SUPER,rec.NON_SELF]),item('E',67,[rec.SUPER])]
        pairs={frozenset(p):.2 for p in ['BC','BE','CE','DE','AE']}
        same=[dict(x,family='same') for x in items[1:3]]
        picked,_=rec.allocate(same,{rec.REG:2,rec.SUPER:0},(set(),set()),0,pairs,[])
        self.assertEqual([x['id'] for x in picked],['B'])
        pairs[frozenset('AB')]=.8
        q={rec.REG:2,rec.SUPER:1,rec.NON_SELF:0}
        main,_=rec.allocate(items,q,(set(),set()),15,pairs,[])
        self.assertEqual([x['id'] for x in main],['B','C','E'])
        self.assertEqual(sum(x['newFields'] for x in main),1)
        self.assertEqual(len(rec.allocate(items,q,(set(),set()),15,{},[])[0]),1)

    def test_missing_quota_only_blocks_affected_route(self):
        with st.connect() as c:
            st.put(c,'recommendSync',dict(missing=[rec.SUPER],quotaAttempt=st.now()))
        self.assertEqual(len(self.plan()['main']),1)
        with st.connect() as c:
            st.put(c,'recommendSync',dict(missing=[rec.REG],quotaAttempt=st.now()))
        plan=self.plan()
        self.assertIsNone(plan['quotas'][rec.REG])
        self.assertEqual(plan['counts']['blocked'],1)
        self.assertFalse(plan['main'])

    def test_planning_estimate_does_not_authorize_submission(self):
        with st.connect() as c:
            day=rec.account.platform_day()
            st.put(c,'limits',{rec.REG:dict(at='2020-01-01T00:00:00+00:00',limit=4,day=day,result='PASS')})
            st.put(c,'daily',dict(day=day,at=st.now(),regular=1))
        plan=self.plan()
        self.assertEqual(plan['estimates'],[rec.REG])
        self.assertEqual(plan['quotas'][rec.REG],3)
        self.assertEqual(len(plan['main']),1)
        with st.connect() as c:
            r=api.operator_ui.basket_readiness(c,api.single(c,'DEMO01'),check_quota=True)
            self.assertTrue(r['ok'])

    def test_external_submit_preserves_check_and_updates_pool_once(self):
        asset=dict(id='EXT01',type='REGULAR',dateSubmitted=st.now(),status='ACTIVE')
        with patch.object(rec.account,'by_user',return_value=dict(count=1,results=[asset])), \
             patch.object(rec.account,'get_json',return_value={}):
            rec.account.daily_account()
            self.assertEqual(self.plan()['counts']['review'],0)
            with st.connect() as c:
                self.assertTrue(st.get(c,'poolChange'))
                self.assertTrue(api.operator_ui.basket_readiness(c,api.single(c,'DEMO01'))['ok'])
            with st.connect() as c:st.put(c,'poolChange','already_seen')
            rec.account.daily_account()
            with st.connect() as c:self.assertEqual(st.get(c,'poolChange'),'already_seen')

    def test_basket_coverage_before_shortlist(self):
        with st.connect() as c:
            seed(c,'LATER01')
            c.execute("insert into basket values('LATER01',0)")
            st.put(c,'inventory',dict(complete=True,quarter=rec.coverage._quarter_bounds()[0],observed_at=st.get(c,'poolAt')))
        with patch.object(rec.coverage,'features',return_value=({'volume'},{'rank'})):
            plan=self.plan()
        self.assertTrue(plan['coverage'])
        self.assertEqual(plan['alternatives'][0]['newFields'],0)
        self.assertEqual(plan['alternatives'][0]['newOps'],0)

    def test_master_reference_only(self):
        strategy=dict(global_active_ranks={'fieldAvg':dict(rank=2023,population=11533)},
                      priorities={'fieldAvg':dict(previous_master_mean=2.06)},
                      master_reference_ranks={'fieldAvg':dict(value=1.33,rank=131,population=564)})
        live=dict(summary={'leaderboard':dict(rank=4692,fieldAvg=1.33)})
        def card():
            data=rec.analytics.genius_overview(live,strategy)
            self.assertEqual(data['rank'],4692)
            return next(x for x in data['cards'] if x['key']=='fieldAvg')
        x=card()
        self.assertEqual((x['rank'],x['population'],x['met'],x['gap']),(131,564,True,-.73))
        live['summary']['leaderboard']['fieldAvg']=2.5
        self.assertIsNone(card()['rank'])
        self.assertEqual(card()['gap'],.44)
        strategy.pop('master_reference_ranks')
        self.assertIsNone(card()['population'])

    def test_coverage_is_context_only_for_ra(self):
        with st.connect() as c:
            st.put(c,'inventory',dict(complete=True,quarter=rec.coverage._quarter_bounds()[0],observed_at=st.get(c,'poolAt'),used_fields=['a','b','c'],used_operators=['x','y','z']))
            st.put(c,'geniusLive',dict(at=st.now(),summary={'leaderboard':dict(operatorAvg=2,fieldAvg=2)}))
        priorities={k:dict(previous_master_mean=2.5) for k in ('operatorAvg','fieldAvg')}
        with patch.object(rec,'read',return_value=dict(priorities=priorities)),patch.object(rec.coverage,'features') as features:
            features.return_value=({'a'},{'x'})
            plan=self.plan()
            self.assertFalse(plan['gaps'])
            self.assertEqual(plan['main'][0]['parts'][2],0)
            # A different expression has a different fingerprint in the daily plan cache.
            with st.connect() as c:
                c.execute("update alpha set code='x(a)+y(b)+z(c)',fp='new-expression' where id='DEMO01'")
            features.return_value=({'a','b','c'},{'x','y','z'})
            self.assertEqual(self.plan()['main'][0]['score'],plan['main'][0]['score'])

    def test_protection_mode(self):
        with st.connect() as c:
            st.put(c,'geniusLive',dict(at=st.now(),summary={'performance':{'current':{'combinedAlphaPerformance':.5}}}))
        self.assertEqual(self.plan()['strategy'],'保护组合绩效')
