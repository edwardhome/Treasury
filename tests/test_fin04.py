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
