"""Synthetic source replacement and reference-only review acceptance."""
import json,os,tempfile,unittest
from pathlib import Path
from treasury.storage import initialize,connect
from treasury.paths import Paths
from treasury.model import apply_batch,positions,active_events
from treasury.finance import record
from treasury.portfolio import build_report
from treasury.source_policy import email_history
from treasury.sync_core import LedgerError
from tests.test_v03 import setup_records,allocation

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.mask=os.umask(0o077);p=Path(self.tmp.name)
        self.paths=Paths(str(p/'data'),{'XDG_CONFIG_HOME':str(p/'config'),'XDG_STATE_HOME':str(p/'state')});initialize(self.paths);self.db=connect(self.paths.db)
        records=setup_records('40','200');records[-1]['kind']='opening';records[-2]['needs_review']=True
        apply_batch(self.db,records,True)
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def policy(self,**kw):
        value=dict(reason='synthetic source replacement',**kw)
        with self.db:return record(self.db,dict(kind='settings',record_id='source-policy',effective_date='2025-03-01',holding_source_policy=value),True)
    def test_dated_retirement_preserves_journal_without_sale(self):
        before=[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')]
        self.policy(retired_lots=['lot'])
        self.assertEqual(positions(self.db,'2025-03-01'),{});self.assertTrue(positions(self.db,'2025-02-28'))
        self.assertEqual(before,[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')])
        self.assertFalse(active_events(self.db,'2025-03-01'))
        from treasury.analytics import snapshot
        snap=snapshot(self.db,'2025-03-01',commit=False)
        self.assertIsNone(snap['daily_pnl']);self.assertIn('持倉來源切換日，不計投資損益',snap['reasons'])
        with self.assertRaisesRegex(LedgerError,'retired_baseline'):
            apply_batch(self.db,[dict(entity='event',event_id='later',account_id='a',instrument_id='i',lot_id='lot',kind='sell',quantity='1',amount='6',effective_date='2025-04-01')],True)
    def test_real_transactions_cannot_be_retired(self):
        self.db.execute("UPDATE asset_events SET kind='acquire'");self.db.commit()
        with self.assertRaisesRegex(LedgerError,'baseline_only'):self.policy(retired_lots=['lot'])
    def test_allocations_cannot_be_discarded(self):
        apply_batch(self.db,[allocation('40')],True)
        with self.assertRaisesRegex(LedgerError,'allocated_lot'):self.policy(retired_lots=['lot'])
    def test_source_confirmation_does_not_claim_complete_history(self):
        apply_batch(self.db,[allocation('40')],True)
        self.policy(accepted_lots={'lot':dict(label='synthetic inventory',observed_on='2025-02-27')})
        report=build_report(self.db,'2025-03-01',scope='all')
        self.assertNotIn('歷史批次待核',report['assets'][0]['warnings']);self.assertNotIn('部分歸屬待確認',report['assets'][0]['warnings'])
        self.assertFalse(report['assets'][0]['history_complete']);self.assertIsNone(report['totals']['cumulative_pnl'])
        self.assertIn('歷史批次待核',build_report(self.db,'2025-02-28',scope='all')['assets'][0]['warnings'])
    def test_old_email_reference_keeps_conflicts_and_new_requires_review(self):
        for tid,day in [('old','2025-02-25'),('new','2025-03-01')]:
            self.db.execute('INSERT INTO email_transactions(transaction_id,payload,status,updated_at) VALUES(?,?,?,?)',(tid,json.dumps(dict(date=day,reasons=['execution_key_conflict'])),'review','2025-03-01'))
        self.db.commit();self.policy(email_history_before='2025-03-01')
        self.assertEqual(email_history(self.db,'2025-03-02'),{'old'})
        self.assertEqual(self.db.execute("SELECT status FROM email_transactions WHERE transaction_id='old'").fetchone()[0],'review')
        self.assertEqual(email_history(self.db,'2025-02-28'),set())
