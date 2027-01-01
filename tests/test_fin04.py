"""FIN-04 synthetic acceptance; never derived from personal statements."""
import unittest
from decimal import Decimal
from email.message import EmailMessage
import test_fin01 as fixture
from treasury.balance_observations import summarize,after_snapshot,card_difference
from treasury.analytics import put_input,cash_state,inputs
from treasury.settlements import capture,reconcile
from treasury.receiver import policy
from treasury.sync_core import LedgerError
from adapters.finance.bank_mail import parts,original,pdf_status,identity,DAILY
from adapters.finance.esun_bank import parse

class BalanceTests(unittest.TestCase):
    def observation(self,key,amount,**kw):
        r=dict(observation_id=key,scope_key=key,owner_id='self',institution='合成銀行',label=key,source='synthetic',date='2030-01-10',time=None,revision=1,balance_kind='book',product='bank',currency='TWD',amount=amount,verified=False);r.update(kw);return r
    def test_zero_missing_aggregate_children_candidate_points(self):
        rows=[self.observation('group','900'),self.observation('child','900',aggregate_parents=['group']),self.observation('zero','0'),self.observation('candidate','80',product='candidate'),self.observation('wallet','20',product='emoney'),self.observation('points','999',product='points',currency='POINTS',balance_kind='points')]
        s=summarize(rows)['scenarios'];self.assertEqual(s,dict(bank_only='900',bank_candidate='980',bank_emoney='920',all_candidates='1000'))
        rows.append(self.observation('missing',None));self.assertIsNone(summarize(rows)['scenarios']['bank_only'])
    def test_revision_and_candidate_confirmation(self):
        r=self.observation('candidate','80',product='candidate');s=summarize([r,dict(r,revision=2,product='bank',verified=True,account_id='b',ownership='self',time='09:00')]);self.assertEqual(s['scenarios']['bank_only'],'80')
        with self.assertRaises(LedgerError):summarize([r,dict(r,amount='90')])
    def test_owner_confirmed_snapshot_replaces_candidate_without_inventing_time(self):
        r=self.observation('candidate','80',product='candidate')
        confirmed=dict(r,revision=2,product='bank',ownership='self',user_confirmed=True)
        for records in ([r,confirmed],[r,confirmed,confirmed]):
            s=summarize(records)
            self.assertEqual(s['scenarios']['bank_only'],'80')
            self.assertIsNone(s['candidate'])
            self.assertEqual(s['pending'],0)
            self.assertFalse(s['rows'][0]['verified'])
            self.assertIsNone(s['rows'][0]['time'])
            self.assertEqual(s['rows'][0]['date'],r['date'])
        with self.assertRaises(LedgerError):summarize([dict(confirmed,ownership='pending')])
        with self.assertRaises(LedgerError):summarize([dict(confirmed,amount=None)])
    def test_old_interest_and_same_day_order(self):
        r=self.observation('b','700');s=after_snapshot(r,[dict(date='2030-01-09',amount='3'),dict(date='2030-01-10',amount='4'),dict(date='2030-01-11',amount='5')]);self.assertEqual(s['balance'],'705');self.assertEqual(len(s['pending']),1)
    def test_card_overlap_unknown_is_not_zero(self):
        self.assertIsNone(card_difference('90',[{'amount':'70'}]));self.assertEqual(card_difference('90',[{'amount':'70'}],True),'20')
    def test_pdf_octet_header_and_encrypted_status(self):
        self.assertEqual(pdf_status(b'not pdf')['header'],'invalid')
        self.assertEqual(pdf_status(b'%PDF-1.7\n/Encrypt')['header'],'valid')
    def test_depth_bound_and_original_headers(self):
        m=EmailMessage();m['From']='service@info.esunbank.com';m['Subject']=DAILY;m['Message-ID']='<synthetic@example.test>';m.set_content('類別|通知訊息\n帳務|2030/01/05 ***1234 轉入 TWD 300 元\n共1筆')
        base=identity(m)
        for i in range(12):
            o=EmailMessage();o.set_type('message/rfc822');o.set_payload([m]);m=o
        with self.assertRaises(Exception):list(parts(m))
        bad=EmailMessage();bad['Subject']=DAILY;bad['From']='outsider@example.test';bad.set_content('test')
        with self.assertRaises(Exception):original(bad.as_bytes())
    def test_forward_replay_uses_original_not_outer(self):
        m=EmailMessage();m['From']='service@info.esunbank.com';m['Subject']=DAILY;m['Message-ID']='<synthetic@example.test>';m.set_content('類別|通知訊息\n帳務|2030/01/05 ***1234 轉入 TWD 300 元\n共1筆')
        a=parse(m.as_bytes(),{});o=EmailMessage();o['Subject']='Fwd: '+DAILY;o.set_type('message/rfc822');o.set_payload([m]);b=parse(o.as_bytes(),{})
        self.assertEqual(a['source_id'],b['source_id']);self.assertEqual(len(b['rows']),1)

class SettlementTests(unittest.TestCase):
    setUp=fixture.FINTests.setUp;tearDown=fixture.FINTests.tearDown
    post=fixture.FINTests.post;r=fixture.FINTests.r
    def start(self):
        policy(self.db,'bank','2030-01-01','self',baseline_confirmed=True)
    def evidence(self,**kw):
        r=dict(source_date='2030-01-02',due_date='2030-01-04',currency='TWD',source='fubon_settlement_query',sell_value='1000',buy_value='0',total_fee='2',total_tax='3',total_settlement_amount='995');r.update(kw);return r
    def cap(self,**kw):return capture(self.db,'bank',[self.evidence(**kw)],'2030-01-03T09:00:00+08:00')
    def receipt(self,key,amount,on='2030-01-05'):
        flow=self.r('bank_in',account_id='bank',date=on,amount=amount,bank_id=key);self.post(flow)
        from treasury.analytics import fingerprint
        group=fingerprint(['bank','2030-01-02','TWD'])
        r=dict(record_id=key,kind='settlement_receipt',scope='self',account_id='bank',bank_account_id='bank',bank_event_id=flow['event_id'],effective_at=on+'T09:00:00+08:00',amount=amount,currency='TWD',group_key=group,verified=True,source_date='2030-01-02',due_date='2030-01-04')
        with self.db:put_input(self.db,r)
        return r
    def test_receivable_replaces_fill_once_and_date_never_clears(self):
        self.start()
        with self.db:put_input(self.db,dict(record_id='old',kind='settlement',scope='self',account_id='bank',effective_at='2030-01-02T12:00:00+08:00',amount='1000',fees_known=False))
        self.assertEqual(self.cap(),1)
        for _ in range(5):self.assertEqual(self.cap(),0)
        c=cash_state(self.db,'self','2030-01-30');self.assertEqual(c['receivable'],Decimal('995'));self.assertEqual(c['cash'],0)
        self.assertEqual(len(inputs(self.db,'broker_settlement')),1)
    def test_split_late_bank_receipts_conserve_assets(self):
        self.start();self.cap();before=cash_state(self.db,'self','2030-01-04')
        self.receipt('partial','400');middle=cash_state(self.db,'self','2030-01-05');self.assertEqual(middle['receivable'],Decimal('595'))
        self.receipt('final','595','2030-01-08');after=cash_state(self.db,'self','2030-01-08')
        self.assertEqual(before['cash']+before['receivable'],after['cash']+after['receivable']);self.assertEqual(after['receivable'],0)
    def test_bank_first_and_duplicate_allocation_rejected(self):
        self.start();r=self.receipt('bank-first','995');self.cap();self.assertEqual(cash_state(self.db,'self','2030-01-05')['receivable'],0)
        with self.assertRaises(LedgerError):put_input(self.db,dict(r,record_id='duplicate'))
    def test_mismatch_preserves_receivable_and_no_fee_allocation(self):
        self.start();self.cap();self.receipt('overshoot','999');groups,_=reconcile(self.db,'self','2030-01-05');self.assertIn('差額',groups[0]['status']);self.assertEqual(groups[0]['remaining'],'995')
        with self.assertRaises(LedgerError):self.cap(total_tax='4')
    def test_revision_can_return_to_prior_value(self):
        self.start();self.cap();self.cap(total_fee='3',total_settlement_amount='994');self.cap()
        self.assertEqual(len(inputs(self.db,'broker_settlement')),1)
        self.assertEqual(cash_state(self.db,'self','2030-01-05')['receivable'],Decimal('995'))
    def test_scope_does_not_leak(self):
        self.start();self.cap();self.assertEqual(reconcile(self.db,'other','2030-01-05')[0],[])
    def test_due_date_changes_label_not_cash_or_receivable(self):
        from treasury.settlements import report
        self.start();self.cap()
        due=report(self.db,'self','2030-01-04')
        self.assertEqual(due['groups'][0]['status'],'預計交割')
        self.assertEqual(due['bank_verification_count'],0)
        after=report(self.db,'self','2030-01-05')
        self.assertEqual(after['bank_verification_count'],1)
        self.assertEqual(after['groups'][0]['status'],'交割日已過，銀行入帳待核')
        self.assertEqual(after['receivable'],due['receivable'])
        # An empty current query cannot prove that a historical amount reached the bank.
        self.assertEqual(capture(self.db,'bank',[], '2030-01-06T09:00:00+08:00'),0)
        self.assertEqual(report(self.db,'self','2030-01-06')['receivable'],'995')
        self.receipt('verified-receipt','995','2030-01-06')
        cleared=report(self.db,'self','2030-01-06')
        self.assertEqual(cleared['bank_verification_count'],0)
        self.assertEqual(cleared['groups'][0]['status'],'已核對入帳')
        self.assertEqual(cleared['receivable'],'0')

class OverviewBalanceTests(unittest.TestCase):
    setUp=fixture.FINTests.setUp;tearDown=fixture.FINTests.tearDown
    post=fixture.FINTests.post;r=fixture.FINTests.r
    def setup_preview(self,missing=False):
        import json
        rows=[BalanceTests().observation('bank',None if missing else '100.25'),BalanceTests().observation('wallet','20.50',product='emoney'),BalanceTests().observation('candidate','80',product='candidate'),BalanceTests().observation('points','500',currency='POINTS',product='points',balance_kind='points')]
        path=self.paths.imports/'balance-preview.json';path.write_text(json.dumps(dict(observations=rows,include_in_overview=True)));path.chmod(0o600)
        return dict(scope_id='self',as_of='2030-01-10',assets=[],analytics=dict(finance=dict(total_assets=None,priced_assets='1000.50',net_assets=None),unified=dict(available_cash=None),settlements=dict(receivable='70.25')))
    def test_confirmed_display_adds_snapshot_once_and_keeps_cash_unknown(self):
        from treasury.balance_observations import apply_overview
        r=self.setup_preview();before=self.db.total_changes
        for _ in range(5):apply_overview(self.paths,r)
        self.assertEqual(r['analytics']['finance']['display_total_assets'],'1191.50')
        self.assertIsNone(r['analytics']['finance']['total_assets'])
        self.assertIsNone(r['analytics']['unified']['available_cash'])
        self.assertEqual(r['analytics']['bank_overview']['snapshot_dates'],['2030-01-10'])
        self.assertEqual(self.db.total_changes,before)
    def test_missing_scope_and_future_balances_are_not_zero(self):
        from treasury.balance_observations import apply_overview
        r=self.setup_preview(missing=True);apply_overview(self.paths,r);self.assertNotIn('display_total_assets',r['analytics']['finance'])
        r=self.setup_preview();r['scope_id']='other';apply_overview(self.paths,r);self.assertEqual(r['analytics']['bank_overview']['rows'],[]);self.assertNotIn('display_total_assets',r['analytics']['finance'])
        r=self.setup_preview();r['as_of']='2030-01-09';apply_overview(self.paths,r);self.assertNotIn('display_total_assets',r['analytics']['finance'])
    def test_existing_total_or_cash_never_receives_duplicate_balance(self):
        from treasury.balance_observations import apply_overview
        r=self.setup_preview();r['analytics']['finance']['total_assets']='2000';apply_overview(self.paths,r);self.assertEqual(r['analytics']['finance']['total_assets'],'2000');self.assertNotIn('display_total_assets',r['analytics']['finance'])
        r=self.setup_preview();r['analytics']['unified']['available_cash']='120.75';apply_overview(self.paths,r);self.assertNotIn('display_total_assets',r['analytics']['finance'])

    def test_wallet_opt_out_preserves_sources_and_bank_only_total(self):
        import json
        from treasury.balance_observations import apply_overview,load_preview
        for missing_wallet in (False,True):
            r=self.setup_preview()
            path=self.paths.imports/'balance-preview.json'
            raw=json.loads(path.read_text());raw['include_emoney']=False
            if missing_wallet:raw['observations'][1]['amount']=None
            path.write_text(json.dumps(raw));before=path.read_bytes()
            for _ in range(2):apply_overview(self.paths,r)
            a=r['analytics'];p=load_preview(self.paths,'self')
            self.assertEqual(a['finance']['display_total_assets'],'1171.00')
            self.assertFalse(p['include_emoney'])
            self.assertFalse(any(row['product']=='emoney' for row in p['rows']))
            self.assertEqual(p['pending'],3)
            self.assertEqual(p['scenarios']['all_candidates'],'180.25')
            self.assertEqual(path.read_bytes(),before)
            self.assertNotIn('電支',a['finance']['display_total_note'])
