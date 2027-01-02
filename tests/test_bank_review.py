"""Synthetic one-click bank review, sidecar only; no production identifiers."""
import copy
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from treasury import account_reconciliation as R, bank_review as B
from treasury.balance_observations import load_preview,apply_overview
from treasury.reconciliation_sources import definition
from treasury.paths import Paths
from treasury.storage import initialize

NOW='2020-03-03T12:00:00+08:00'
A=definition('self','bank-a','book','範例甲銀行')
C=definition('self','bank-b','book','範例乙銀行')

def settlement():
    g=dict(record_id='synthetic-settlement',group_key='synthetic-group',amount='200',scope='self',account_id='broker',currency='TWD',
           evidence=dict(source_date='2020-03-01',due_date='2020-03-03',sell_value='205',total_fee='2',total_tax='3'),
           status='待核',remaining='200',received='0',active=True,bank_verification_due=True,bank_account=None,checked_at=NOW)
    return dict(groups=[g],receivable='200',bank_verification_count=1,as_of=NOW[:10])

class BankReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.mask=os.umask(0o077);root=Path(self.tmp.name)
        self.paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(self.paths)
        self.source=dict(accounts=[A,C],owners=['self'],flows={},freshness={});self.settlement=settlement();self.n=0
        self.patches=[patch('treasury.reconciliation_sources.load',side_effect=lambda _:copy.deepcopy(self.source)),
                      patch('treasury.settlements.report',side_effect=lambda *_:copy.deepcopy(self.settlement)),patch.object(R,'now',return_value=NOW)]
        for p in self.patches:p.start()
        self.observations=[dict(observation_id=a['id'],scope_key=a['account_id'],account_id=a['account_id'],owner_id='self',institution=a['label'],label=a['label'],source='synthetic',date='2020-03-01',time=None,revision=1,balance_kind='book',product='bank',currency='TWD',amount=amount,ownership='self',verified=False) for a,amount in [(A,'1000'),(C,'0')]]
        self.write_preview();self.original=hashlib.sha256(self.paths.db.read_bytes()).hexdigest()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        os.umask(self.mask);self.tmp.cleanup()
    def write_preview(self):
        (self.paths.imports/'balance-preview.json').write_text(json.dumps(dict(observations=self.observations,include_in_overview=True,include_emoney=False)))
    def view(self):return B.listing(self.paths)
    def body(self,**fields):
        self.n+=1;return dict(token=self.view()['token'],request_id='synthetic-bank-request-'+str(self.n),**fields)
    def call(self,body):return R.handle(self.paths,'PUT',json.dumps(body).encode())
    def approve(self,accounts):return self.call(self.body(action='bank_approve',accounts=accounts))
    def receive(self,status='received'):return self.call(self.body(action='bank_settlement',group_key='synthetic-group',status=status))
    def test_usage_profiles_do_not_create_accounts_or_change_money(self):
        path=self.paths.imports/'bank-profiles.json'
        profiles=[dict(owner_id='self',institution='範例甲銀行',usage='active',note='日常使用'),
                  dict(owner_id='self',institution='範例甲銀行',usage='inactive',account_key=A['id'],settlement_broker='範例證券'),
                  dict(owner_id='self',institution='範例乙銀行',usage='card_payment',note='通常保持低餘額'),
                  dict(owner_id='other',institution='私人機構',usage='unused')]
        before=self.view();path.write_text(json.dumps(dict(version=1,profiles=profiles)))
        after=self.view()
        self.assertEqual([(r['id'],r['amount']) for r in before['balances']],[(r['id'],r['amount']) for r in after['balances']])
        self.assertEqual(after['balances'][0]['profile']['settlement_broker'],'範例證券')
        self.assertNotEqual(before['token'],after['token'])
        preview=load_preview(self.paths,'self')
        self.assertEqual(len(preview['account_directory']),3)
        self.assertNotIn('私人機構',json.dumps(preview,ensure_ascii=False))
        self.assertEqual(preview['scenarios']['bank_only'],'1000')
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
        self.assertFalse(R.dbpath(self.paths).exists())
        from treasury.bank_profiles import load
        for bad in [dict(profiles=profiles),dict(version=1,profiles=[dict(profiles[0],amount='0')]),dict(version=1,profiles=profiles+profiles[:1])]:
            path.write_text(json.dumps(bad))
            with self.assertRaises(R.LedgerError):load(self.paths)

    def test_batch_zero_idempotent_atomic_and_formal_unchanged(self):
        self.assertFalse(R.dbpath(self.paths).exists());self.view();self.assertFalse(R.dbpath(self.paths).exists())
        body=self.body(action='bank_approve',accounts=[{'id':A['id']},{'id':C['id']}]);self.call(body);self.call(body)
        self.assertEqual([v['actual'] for v in R.read(self.paths)['versions']],['1000','0'])
        self.assertEqual(self.view()['version'],1);self.assertTrue(all(a['reviewed'] for a in self.view()['balances']))
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
    def test_edit_replaces_snapshot_once_and_preserves_other_account(self):
        self.approve([dict(id=A['id'],actual='1200')])
        for _ in range(3):self.assertEqual(load_preview(self.paths,'all')['scenarios']['bank_only'],'1200')
        self.assertEqual(self.view()['balances'][1]['amount'],'0')
        self.assertEqual(load_preview(self.paths,'all',on='2020-03-02')['scenarios']['bank_only'],'1000')
        self.assertEqual(load_preview(self.paths,'other')['rows'],[])
    def test_same_second_correction_preserves_versions(self):
        self.approve([dict(id=A['id'])]);self.approve([dict(id=A['id'],actual='900')])
        self.assertEqual(self.view()['balances'][0]['amount'],'900')
        self.assertEqual(len(R.read(self.paths)['versions']),2)
        self.assertEqual(len(R.active_versions(R.read(self.paths)['versions'])),1)

    def test_unknown_blank_and_invalid_batch_never_partially_approve(self):
        self.observations[1]['amount']=None;self.write_preview()
        for row in [dict(id=C['id']),dict(id=C['id'],actual=''),dict(id='unknown',actual='0')]:
            with self.assertRaises(R.ReviewError):self.approve([dict(id=A['id']),row])
            self.assertFalse(R.read(self.paths)['versions'])
        self.approve([dict(id=C['id'],actual='0')]);self.assertEqual(self.view()['balances'][1]['amount'],'0')
    def test_stale_source_snapshot_and_idempotency_conflict(self):
        body=self.body(action='bank_approve',accounts=[dict(id=A['id'])]);self.observations[0]['amount']='1001';self.write_preview()
        with self.assertRaises(R.ReviewError) as err:self.call(body)
        self.assertEqual(err.exception.code,'reconciliation_conflict');self.assertEqual(R.read(self.paths)['versions'],[])
        body=self.body(action='bank_approve',accounts=[dict(id=A['id'])]);self.call(body)
        with self.assertRaises(R.ReviewError):self.call(dict(body,accounts=[dict(id=A['id'],actual='7')]))
    def test_received_undo_cached_overlay_and_no_bank_addition(self):
        body=self.body(action='bank_settlement',group_key='synthetic-group',status='received');self.call(body);self.call(body)
        cached=copy.deepcopy(self.settlement)
        for _ in range(3):B.apply_settlements(R.read(self.paths),cached);self.assertEqual(cached['receivable'],'0')
        self.assertEqual(load_preview(self.paths,'all')['scenarios']['bank_only'],'1000')
        self.receive('pending');B.apply_settlements(R.read(self.paths),cached);self.assertEqual(cached['receivable'],'200')
        self.assertFalse(cached['groups'][0].get('manually_received'))
        self.assertEqual(len(R.read(self.paths)['settlements']),2)
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
    def test_evidence_revision_reopens_but_formal_receipt_remains_authority(self):
        self.receive();self.settlement['groups'][0]['record_id']='new-evidence'
        self.assertEqual(self.view()['settlements']['receivable'],'200');self.assertTrue(self.view()['settlements']['groups'][0]['manual_conflict'])
        self.settlement['groups'][0].update(remaining='0',received='200',bank_verification_due=False,status='已核對入帳')
        self.assertEqual(self.view()['settlements']['receivable'],'0')
    def test_balances_and_receivable_total_no_double_count(self):
        report=dict(scope_id='all',as_of=NOW[:10],assets=[],analytics=dict(finance=dict(total_assets=None,priced_assets='5000'),settlements=copy.deepcopy(self.settlement)))
        apply_overview(self.paths,report);self.assertEqual(report['analytics']['finance']['display_total_assets'],'6200')
        self.approve([dict(id=A['id'],actual='1200')]);self.receive()
        for _ in range(3):apply_overview(self.paths,report);self.assertEqual(report['analytics']['finance']['display_total_assets'],'6200')
        self.receive('pending');apply_overview(self.paths,report);self.assertEqual(report['analytics']['finance']['display_total_assets'],'6400')
    def test_aggregate_child_and_reference_excluded(self):
        self.source['accounts'][0]=dict(A,level='aggregate',group='g');self.source['accounts'][1]=dict(C,level='child',group='g')
        ref=definition('self','ref','book','參考','ref','reference');self.source['accounts'].append(ref)
        self.approve([dict(id=A['id'],actual='100'),dict(id=C['id'],actual='100')])
        self.assertEqual(load_preview(self.paths,'all')['scenarios']['bank_only'],'100')
        self.assertNotIn(ref['id'],[r['id'] for r in self.view()['balances']])
    def test_old_schema_readonly_then_backed_up_migration(self):
        root=R.dbpath(self.paths).parent;root.mkdir(mode=0o700)
        db=sqlite3.connect(str(R.dbpath(self.paths)));db.executescript((Path(__file__).resolve().parents[1]/'migrations/reconciliation_001.sql').read_text());db.close()
        self.assertEqual(R.read(self.paths)['settlements'],[]);self.view()
        db=sqlite3.connect(str(R.dbpath(self.paths)));self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],1);db.close()
        self.receive();db=sqlite3.connect(str(R.dbpath(self.paths)));self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2);db.close()
        backups=list(self.paths.backups.glob('reconciliation-*.sqlite3'));self.assertEqual(len(backups),1)
        db=sqlite3.connect(str(backups[0]));self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],1);db.close()
        from treasury.reconciliation_store import verify
        self.assertEqual(verify(R.dbpath(self.paths))['integrity'],'ok')
    def test_linked_receipt_updates_bank_and_total_atomically_once(self):
        body=self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='1200'))
        self.call(body);self.call(body)
        view=self.view();self.assertEqual(view['balances'][0]['amount'],'1200');self.assertTrue(view['balances'][0]['reviewed'])
        self.assertEqual(view['settlements']['receivable'],'0');self.assertEqual(len(R.read(self.paths)['versions']),1)
        self.assertEqual(load_preview(self.paths,'all')['scenarios']['bank_only'],'1200')
        self.assertEqual(hashlib.sha256(self.paths.db.read_bytes()).hexdigest(),self.original)
        self.receive('pending');self.assertEqual(self.view()['balances'][0]['amount'],'1200')
        self.assertEqual(self.view()['settlements']['receivable'],'200')

    def test_status_only_receipt_can_be_linked_later_without_adding_again(self):
        self.receive();self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='1200')))
        self.assertEqual(self.view()['balances'][0]['amount'],'1200')
        with self.assertRaises(R.ReviewError):self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='1400')))
        self.assertEqual(len(R.read(self.paths)['versions']),1)

    def test_invalid_bank_update_rolls_back_receipt_and_owner(self):
        other=definition('other','another','book','另一歸屬');self.source['accounts'].append(other)
        for actual,key in [('',A['id']),('10',other['id']),('10','unknown'),(12,A['id'])]:
            with self.assertRaises(R.ReviewError):self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=key,actual=actual)))
            self.assertEqual(R.read(self.paths)['settlements'],[]);self.assertEqual(R.read(self.paths)['versions'],[])
        self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='0')))
        self.assertEqual(self.view()['balances'][0]['amount'],'0')

    def test_settlement_suggestion_requires_older_baseline_and_no_formal_receipt(self):
        choices=self.view()['settlements']['groups'][0]['bank_choices'];self.assertEqual(choices[0]['suggested'],'1200')
        self.observations[0]['date']=NOW[:10];self.write_preview();self.assertIsNone(self.view()['settlements']['groups'][0]['bank_choices'][0]['suggested'])
        self.observations[0]['date']='2020-03-01';self.write_preview();self.settlement['groups'][0]['received']='50'
        self.assertIsNone(self.view()['settlements']['groups'][0]['bank_choices'][0]['suggested'])

    def test_broker_revision_after_linked_balance_only_reopens_difference(self):
        self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='1200')))
        self.settlement['groups'][0].update(record_id='revised',amount='210',remaining='210')
        v=self.view();self.assertEqual(v['settlements']['receivable'],'10');self.assertEqual(v['balances'][0]['amount'],'1200')
        self.call(self.body(action='bank_settlement',group_key='synthetic-group',status='received',balance_update=dict(account_key=A['id'],actual='1210')))
        self.assertEqual(self.view()['settlements']['receivable'],'0');self.assertEqual(self.view()['balances'][0]['amount'],'1210')

    def test_auth_scope_and_readonly_access(self):
        key='synthetic-bank-editor-key-123456789';(self.paths.config/'editor.key').write_text(key)
        self.assertEqual(B.response(self.paths,'all','GET','wrong')[0],401)
        self.assertEqual(B.response(self.paths,'other','GET','Bearer '+key)[0],404)
        self.assertEqual(B.response(self.paths,'all','GET','Bearer '+key)[0],200)
        self.assertFalse(R.dbpath(self.paths).exists())

if __name__=='__main__':unittest.main()
