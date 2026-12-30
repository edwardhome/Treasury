import json,uuid,unittest
from tests.test_fin01 import FINTests
from treasury.maintenance import handle,model
from treasury.liability_editor import records
from treasury.fin_core import facts
from treasury.fin_report import report
from treasury.model import today
from treasury.liabilities import apply
from treasury.review_editor import ReviewError

class LiabilityEditorTests(unittest.TestCase):
    _setup=FINTests.setUp
    def setUp(self):
        self._setup();(self.paths.data/'reviews').mkdir(mode=0o700)
    tearDown=FINTests.tearDown
    r=FINTests.r
    post=FINTests.post
    def body(self,old=None,**kw):
        values=dict(owner_id='self',debt_id='manual-loan',label='合成貸款',liability_category='personal',currency='TWD',principal='500',rate=None,regular_payment=None,maturity=None,closed=False)
        if old:values.update({k:old.get(k) for k in values})
        values.update(kw)
        return dict(kind='liability',base_id=old['record_id'] if old else '',values=values,effective_date=today(),note='合成核對資料',request_id=uuid.uuid4().hex,version=model(self.db,self.paths)['version'])
    def save(self,p):return handle(self.paths,'PUT',json.dumps(p).encode())
    def test_preview_replay_update_same_day_preserves_cash_and_shares(self):
        p=self.body();before=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        self.assertTrue(handle(self.paths,'POST',json.dumps(p).encode())['preview']);self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],before)
        self.save(p)
        with self.assertRaises(ReviewError):self.save(p)
        old=records(self.db)[0];self.save(self.body(old,principal='400',label='更新名稱',liability_category='mortgage'))
        r=records(self.db)[0];self.assertEqual(r['principal'],'400');self.assertEqual(r['label'],'更新名稱');self.assertEqual(r['liability_category'],'mortgage')
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_entries').fetchone()[0],0);self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        self.assertEqual(len(list(self.paths.backups.glob('before-web-liability-*'))),2)
        self.assertEqual(len([r for r in facts(self.db) if r['kind']=='debt_balance']),2)
    def test_close_is_zero_balance_and_no_bank_payment(self):
        self.save(self.body());old=records(self.db)[0];self.save(self.body(old,principal='0',closed=True))
        r=records(self.db)[0];self.assertTrue(r['closed']);self.assertEqual(r['principal'],'0')
        self.assertEqual(report(self.db,'self',today())['debts'][0]['status'],'已結清')
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_entries').fetchone()[0],0)
    def test_card_snapshot_does_not_duplicate_prior_charges(self):
        self.post(self.r('card_charge',date=today(),card_id='c',card_bucket='regular',amount='100'))
        self.save(self.body(debt_id='c',liability_category='card',principal='100'))
        cards=[r for r in report(self.db,'self',today())['debts'] if r['debt_id'].startswith('card:')];self.assertEqual(len(cards),1);self.assertEqual(cards[0]['principal'],'100')
        old=next(r for r in records(self.db) if r['debt_id']=='card:c');self.save(self.body(old,principal='90'))
        self.assertEqual(report(self.db,'self',today())['debts'][0]['principal'],'90')
    def test_card_later_charge_payment_and_owner_scope(self):
        from datetime import date,timedelta
        yesterday=(date.fromisoformat(today())-timedelta(days=1)).isoformat()
        p=self.body(debt_id='c',liability_category='card',principal='100');p['effective_date']=yesterday;self.save(p)
        self.post(self.r('card_charge',date=today(),card_id='c',amount='50'),self.r('card_payment',date=today(),card_id='c',account_id='bank',amount='10'))
        self.assertEqual(report(self.db,'self',today())['debts'][0]['principal'],'140')
        self.assertEqual(report(self.db,'other',today())['debts'],[])
    def test_invalid_closure_and_changed_identity_do_not_write(self):
        from treasury.sync_core import LedgerError
        self.save(self.body());old=records(self.db)[0];before=len(facts(self.db))
        for changed in ({'closed':True},{'currency':'USD'},{'principal':'-1'}):
            with self.assertRaises(LedgerError):self.save(self.body(old,**changed))
        self.assertEqual(len(facts(self.db)),before)
    def test_net_assets_uses_display_assets_and_pending_card_excluded(self):
        r=dict(as_of=today(),base_currency='TWD',analytics=dict(finance=dict(display_total_assets='9000',liabilities_complete=True,contracts=[]),personal_finance=dict(owners=[dict(owner_id='self',owner_label='合成人',debts=[dict(debt_id='a',label='貸款',currency='TWD',principal='500')])]),bank_overview=dict(card_observations=[dict(amount='100')])));apply(r)
        self.assertEqual(r['analytics']['finance']['display_net_assets'],'8500');self.assertIn('信用卡待核',r['analytics']['finance']['display_net_basis'])
    def test_unknown_or_foreign_balance_does_not_fake_complete_net(self):
        r=dict(base_currency='TWD',analytics=dict(finance=dict(display_total_assets='9000',liabilities_complete=True,contracts=[]),personal_finance=dict(owners=[dict(owner_id='self',owner_label='合成人',debts=[dict(debt_id='a',label='貸款',currency='USD',principal='500')])])));apply(r);self.assertIsNone(r['analytics']['finance']['display_net_assets'])

del FINTests
