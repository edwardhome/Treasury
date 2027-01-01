"""Synthetic FIN-06 acceptance. No production data or identifiers."""
import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from treasury import account_reconciliation as R
from treasury.reconciliation_sources import definition,canonical,match_atm
from treasury.paths import Paths
from treasury.storage import initialize

A=definition('self','bank','book','測試銀行')
B=definition('self','card','card_debt','測試信用卡')
D1='2020-01-01T12:00:00+08:00'
D2='2020-02-01T12:00:00+08:00'
D3='2020-02-02T12:00:00+08:00'

def confirmation(cid,at,value,difference=None,action='hold',account=A):
    return dict(confirmation_id=cid,account_key=account['id'],cutoff=at,actual=value,
                initial_difference=difference,original_estimate=None,action=action,revoked=False,
                actor='test',recorded_at=at,source='manual_actual',version=1)

def flow(i,delta,at='2020-01-20T12:00:00+08:00',**extra):
    return dict(identity=i,delta=delta,at=at,date=at[:10] if at else '2020-01-20',effective=True,**extra)

class EngineTests(unittest.TestCase):
    def view(self,versions,flows=(),at=D3):
        return R.project(A,versions,list(flows),at,R.DEFAULT_POLICY)
    def test_opening_small_close_and_later_flow(self):
        rows=[confirmation('one',D1,'80000')]
        self.assertIsNone(self.view(rows)['history'][0]['remaining'])
        rows.append(confirmation('two',D2,'79997','-3','close'))
        v=self.view(rows,[flow('credit','100',D3)])
        self.assertEqual(v['estimate'],'80097')
        self.assertEqual(v['history'][1]['difference_state'],'closed')
        self.assertEqual(v['history'][1]['remaining'],'-3')
    def test_late_expenses_reduce_difference_without_drifting_anchor(self):
        rows=[confirmation('one',D1,'80000'),confirmation('two',D2,'75000','-5000')]
        flows=[flow('after','500',D3)]
        for delta,remaining in [(None,'-5000'),('-2000','-3000'),('-3000','0')]:
            if delta:flows.append(flow(delta,delta))
            v=self.view(rows,flows)
            self.assertEqual(v['estimate'],'75500');self.assertEqual(v['history'][1]['remaining'],remaining)
            self.assertEqual(v['history'][1]['initial_difference'],'-5000')
        self.assertEqual(v['history'][1]['difference_state'],'balanced')
    def test_threshold_boundaries_both_signs(self):
        for n,expected in [(0,'balanced'),(50,'small'),(51,'warning'),(500,'warning'),(501,'investigate'),(3000,'investigate'),(3001,'priority')]:
            for sign in [-1,1]:self.assertEqual(R.severity(R.amount(str(n*sign)),R.DEFAULT_POLICY),expected)
    def test_unknown_same_day_and_left_open_right_closed(self):
        events=[flow('same-day','50',None),flow('at-start','20',D1),flow('at-end','30',D2)]
        events[0]['date']=D1[:10]
        v=self.view([confirmation('one',D1,'0')],events,D2)
        self.assertEqual(v['estimate'],'30');self.assertEqual(len(v['pending']),1)
    def test_ambiguous_and_authorization_not_added(self):
        events=[flow('a','10',ambiguous=True),flow('b','10')];events[1]['effective']=False
        v=self.view([confirmation('one',D1,'0')],events)
        self.assertEqual(v['estimate'],'0');self.assertEqual(len(v['pending']),2)
    def test_revision_recalculates_adjacent_and_preserves_later(self):
        rows=[confirmation('one',D1,'80000'),confirmation('two',D2,'75000','-5000')]
        rows.append(confirmation('one',D1,'79000'))
        v=self.view(rows,[flow('later','500',D3)])
        self.assertEqual(v['history'][1]['remaining'],'-4000');self.assertEqual(v['estimate'],'75500')
        rows.append(dict(rows[-1],revoked=True))
        v=self.view(rows);self.assertIsNone(v['history'][0]['remaining']);self.assertEqual(v['estimate'],'75000')
    def test_cross_zero_requires_review(self):
        rows=[confirmation('one',D1,'80000'),confirmation('two',D2,'79997','-3','close')]
        h=self.view(rows,[flow('late','-10')])['history'][1]
        self.assertEqual(h['remaining'],'7');self.assertTrue(h['review_required']);self.assertEqual(h['difference_state'],'pending')
    def test_gap_not_spread_over_months(self):
        v=self.view([confirmation('one','2019-10-01T12:00:00+08:00','80000'),confirmation('two',D2,'75000','-5000')])
        self.assertGreater(v['history'][1]['gap_days'],90);self.assertEqual(len(v['history']),2)
    def test_policy_ratio_zero_and_same_sign_cumulative(self):
        p=R.policy(dict(ratio='0.05',same_sign=3,cumulative='30'))
        self.assertEqual(R.warnings(R.amount('10'),R.amount('0'),[],p),[])
        self.assertEqual(set(R.warnings(R.amount('10'),R.amount('100'),[dict(remaining='10'),dict(remaining='10')],p)),{'ratio','same_sign','cumulative'})
    def test_owner_kind_aggregate_no_double_count(self):
        parent=dict(A,level='aggregate',group='g')
        child=definition('self','child','book','分戶','g','child')
        avail=definition('self','bank','available','可用')
        other=definition('other','bank','book','另一人')
        s=R.empty();s['versions']=[confirmation('p',D1,'100',account=parent),confirmation('c',D1,'100',account=child),confirmation('a',D1,'90',account=avail),confirmation('b',D1,'20',account=B),confirmation('o',D1,'900',account=other)]
        v=R.model(s,dict(accounts=[parent,child,avail,other,B]),D3,scope='self')
        self.assertEqual(v['summary']['cash'],'100');self.assertEqual(v['summary']['debt'],'20');self.assertEqual(v['summary']['net'],'80')
        self.assertNotIn('另一人',json.dumps(v,ensure_ascii=False))
    def test_same_amount_distinct_and_explicit_duplicates(self):
        self.assertEqual(len(canonical([flow('one','10'),flow('one','10'),flow('two','10')])),2)
        r=canonical([flow('one','10'),flow('one','11')])[0]
        self.assertFalse(r['effective']);self.assertTrue(r['ambiguous'])
    def test_atm_requires_unique_setup_success_validity(self):
        setup=dict(kind='atm_setup',account='bank',reference='atm-one',amount='100',valid_from=D1,valid_until=D3)
        success=dict(kind='atm_success',account='bank',reference='atm-one',at=D2)
        self.assertEqual(match_atm([setup]),[])
        self.assertFalse(match_atm([success])[0]['effective'])
        self.assertEqual(match_atm([setup,success,success])[0]['delta'],'-100')
        self.assertFalse(match_atm([setup,dict(setup,amount='200'),success])[0]['effective'])
        self.assertFalse(match_atm([setup,dict(success,at='2020-03-01T12:00:00+08:00')])[0]['effective'])

class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.mask=os.umask(0o077);root=Path(self.tmp.name)
        self.paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')})
        initialize(self.paths);(self.paths.config/'editor.key').write_text('synthetic-editor-key-'*3)
        self.source=dict(accounts=[A,B],owners=['self'],flows={},freshness={})
        self.mock=patch('treasury.reconciliation_sources.load',side_effect=lambda _:copy.deepcopy(self.source));self.mock.start()
        self.original=hashlib.sha256(self.paths.db.read_bytes()).hexdigest();self.n=0
    def tearDown(self):
        self.mock.stop();os.umask(self.mask);self.tmp.cleanup()
    def call(self,**body):
        return R.handle(self.paths,'PUT',json.dumps(body).encode())
    def request(self):
        self.n+=1;return 'synthetic-request-'+str(self.n)
    def row(self,value='80000',cutoff=D1,**kw):
        return dict(account_key=A['id'],actual=value,cutoff=cutoff,**kw)
    def commit(self,rows):
        p=R.preview(R.read(self.paths),self.source,rows)
        b=dict(action='confirm',rows=rows,token=p['token'],request_id=self.request())
        self.call(**b);return b
    def test_empty_get_does_not_create_or_mutate(self):
        self.assertEqual(R.handle(self.paths,'GET')['items'][0]['estimate'],None)
        self.assertFalse(R.dbpath(self.paths).exists())
    def test_idempotent_atomic_backup_formal_unchanged(self):
        body=self.commit([self.row()]);self.assertEqual(self.call(**body)['version'],1)
        self.commit([self.row('79997',D2,action='close')])
        self.assertEqual(len(R.read(self.paths)['versions']),2)
        self.assertTrue(list(self.paths.backups.glob('reconciliation-*')))
        self.assertEqual(R.dbpath(self.paths).stat().st_mode&0o777,0o600)
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
    def test_blank_skipped_zero_recorded_and_large_close_rejected(self):
        p=R.preview(R.empty(),self.source,[self.row('')]);self.assertEqual(p['count'],0)
        self.commit([self.row('0')]);self.assertEqual(R.handle(self.paths,'GET')['items'][0]['confirmed'],'0')
        with self.assertRaisesRegex(Exception,''):
            self.commit([self.row('3001',D2,action='close')])
        self.assertEqual(len(R.read(self.paths)['versions']),1)
    def test_source_change_requires_new_preview_and_idempotency_mismatch(self):
        self.commit([self.row()]);rows=[self.row('75000',D2)]
        p=R.preview(R.read(self.paths),self.source,rows)
        self.source['flows']={A['id']:[flow('late','-2000')]}
        with self.assertRaises(R.ReviewError) as ctx:self.call(action='confirm',rows=rows,token=p['token'],request_id=self.request())
        self.assertEqual(ctx.exception.code,'reconciliation_conflict')
        body=self.commit(rows)
        with self.assertRaises(R.ReviewError):self.call(**dict(body,rows=[self.row('74000',D2)]))
    def test_parallel_version_drafts_and_atomic_bad_batch(self):
        self.call(action='draft',version=0,rows=[self.row('')],request_id=self.request())
        with self.assertRaises(R.ReviewError):self.call(action='draft',version=0,rows=[],request_id=self.request())
        self.assertEqual(R.read(self.paths)['draft'][0]['actual'],'')
        with self.assertRaises(R.ReviewError):self.commit([self.row(),dict(self.row(),account_key='missing')])
        self.assertEqual(R.read(self.paths)['versions'],[])
    def test_revision_and_revoke_preserve_audit(self):
        self.commit([self.row()]);self.commit([self.row('75000',D2)])
        first=R.read(self.paths)['versions'][0]['confirmation_id']
        self.commit([self.row('79000',revise=first,note='correction')])
        v=R.handle(self.paths,'GET')['items'][0];self.assertEqual(v['history'][1]['remaining'],'-4000')
        self.commit([self.row('',revise=first,revoke=True,note='withdraw incorrect baseline')])
        v=R.handle(self.paths,'GET')['items'][0];self.assertEqual(v['estimate'],'75000');self.assertEqual(len(v['audit']),4)
    def test_auth_and_scope(self):
        self.assertEqual(R.response(self.paths,'all','GET','wrong')[0],401)
        self.assertEqual(R.response(self.paths,'other','GET','Bearer '+'synthetic-editor-key-'*3)[0],404)
    def test_policy_change_invalidates_preview(self):
        p=R.preview(R.empty(),self.source,[self.row()])
        self.call(action='policy',version=0,policy=dict(small='5'),request_id=self.request())
        with self.assertRaises(R.ReviewError):self.call(action='confirm',rows=[self.row()],token=p['token'],request_id=self.request())

if __name__=='__main__':unittest.main()

class SourceBridgeTests(unittest.TestCase):
    from tests.test_fin01 import FINTests as _fixture
    setUp=_fixture.setUp;tearDown=_fixture.tearDown;r=_fixture.r;post=_fixture.post
    def test_formal_transfer_card_payment_and_settlement_are_cash_only_once(self):
        from treasury.reconciliation_sources import load,key
        self.post(self.r('account',account_id='bank2',alias='其他測試銀行',ownership='self'))
        self.post(self.r('transfer_out',account_id='bank',amount='100',transfer_id='move',date='2030-01-02'),
                  self.r('transfer_in',account_id='bank2',amount='100',transfer_id='move',date='2030-01-02'),
                  self.r('card_charge',card_id='sample-card',amount='30',date='2030-01-02'),
                  self.r('card_payment',account_id='bank',card_id='sample-card',amount='30',date='2030-01-03'))
        before=self.db.total_changes;s=load(self.paths)
        self.assertEqual(sum(R.amount(f['delta']) for f in s['flows'][key('self','bank','book')]),-130)
        self.assertEqual(sum(R.amount(f['delta']) for f in s['flows'][key('self','bank2','book')]),100)
        self.assertEqual(sum(R.amount(f['delta']) for f in s['flows'][key('self','card:sample-card','card_debt')]),0)
        self.assertEqual(self.db.total_changes,before)
    def test_manual_binding_reusable_without_financial_writes(self):
        from treasury.bank_history import load as bank_load,root,write
        from treasury.reconciliation_sources import load
        i=bank_load(self.paths)
        i['sources']={'s1':dict(source_id='s1',bank='taishin',kind='notification',product='bank',content_hash='samplehash',parser_version='v1',status='parsed',
             rows=[dict(candidate_id='r1',date='2020-01-20',amount='20',direction='out',currency='TWD',event_type='bank_transfer_notification',masked_account='**1234',reference='reference-one')])}
        write(root(self.paths)/'index.json',i)
        before=self.db.total_changes;s=load(self.paths);self.assertEqual(s['coverage']['effective'],0)
        bid=s['binding_candidates'][0]['id']
        R.handle(self.paths,'PUT',json.dumps(dict(action='bind',binding_id=bid,account_key=A['id'],version=0,request_id='synthetic-bind-request')).encode())
        s=load(self.paths);self.assertEqual(s['coverage']['effective'],1)
        self.assertEqual(s['flows'][A['id']][0]['delta'],'-20')
        self.assertEqual(self.db.total_changes,before)
        self.assertEqual(bank_load(self.paths).get('bindings',{}),{})
        # A unique source row is usable provisionally without a broker-style ID.
        i['sources']['s1']['rows'][0]['reference']=None
        write(root(self.paths)/'index.json',i)
        self.assertEqual(load(self.paths)['coverage']['effective'],1)
        # Ambiguous same-day equal-amount notices remain pending, never merged.
        i['sources']['s1']['rows'][0]['match_status']='possible_overlap'
        write(root(self.paths)/'index.json',i)
        self.assertEqual(load(self.paths)['coverage']['effective'],0)
    def test_candidate_snapshot_never_becomes_anchor(self):
        from treasury.reconciliation_sources import load
        p=self.paths.imports/'balance-preview.json'
        p.write_text(json.dumps(dict(observations=[dict(product='bank',currency='TWD',owner_id='self',scope_key='sample',label='截圖候選',amount='500',user_confirmed=True)])))
        s=load(self.paths);m=R.model(R.empty(),s)
        self.assertTrue(all(r['confirmed'] is None for r in m['items']))
        self.assertIsNone(m['summary']['cash'])

class ATMAdapterTests(unittest.TestCase):
    def test_setup_and_unknown_success_never_create_postings(self):
        from adapters.banks.taishin import Taishin
        p=Taishin()
        for subject,kind in [('台新無卡提款設定成功','atm_setup'),('台新無卡提款成功','atm_success'),('台新無卡提款失敗','atm_failed')]:
            r=p.parse(dict(subject=subject,text='交易時間：2020/01/20 12:00:00\n交易金額：TWD 100\n提款帳號：****1234',sent_at=None),{})
            self.assertEqual(r['rows'],[]);self.assertEqual(r['atm_evidence'][0]['kind'],kind)
        r=p.parse(dict(subject='台新無卡提款成功',text='交易時間：2020/01/20 12:00:00',sent_at=None),{})
        self.assertIsNone(r['atm_evidence'][0]['amount'])

class RestoreTests(unittest.TestCase):
    setUp=PersistenceTests.setUp;tearDown=PersistenceTests.tearDown
    commit=PersistenceTests.commit;row=PersistenceTests.row;request=PersistenceTests.request;call=PersistenceTests.call
    def test_isolated_restore_equal_and_no_overwrite(self):
        from treasury.reconciliation_store import copy_store,verify
        self.commit([self.row()]);before=verify(R.dbpath(self.paths))
        destination=self.paths.backups/'isolated-review.sqlite3'
        self.assertEqual(copy_store(R.dbpath(self.paths),destination),before)
        with self.assertRaises(ValueError):copy_store(R.dbpath(self.paths),destination)
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
