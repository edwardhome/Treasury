"""Synthetic historical backfill and timeline invariants; no private fixtures."""
import unittest,json
from datetime import date,timedelta
from tests import test_editor
from treasury.trade_history import connect_history,bind_account,windows,save_window,summary,report_history
from treasury.model import positions
from treasury.portfolio import build_report
from treasury.sync_core import LedgerError

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_editor.EditorTests();self.fixture.setUp();self.db=self.fixture.db;self.p=self.fixture.p
        with self.db:self.db.execute("UPDATE accounts SET broker='fubon' WHERE account_id='a'");self.db.execute("UPDATE accounts SET broker='esun' WHERE account_id='b'")
        self.h=connect_history(self.p.data,True);bind_account(self.h,'a','synthetic-hash')
    def tearDown(self):self.h.close();self.fixture.tearDown()
    def row(self,**kw):
        r=dict(day='2025-02-03',symbol='0042',side='B',order_no='synthetic-order',filled_no='1',shares=20,price='10.50',fee=None,tax=None,net=None,order_type='Stock',source='fubon_sdk');r.update(kw);return r
    def put(self,rows):save_window(self.h,'a','2025-02-01','2025-02-28',rows)
    def view(self):return report_history(self.db,build_report(self.db,'2025-02-28',scope='all'))
    def test_windows_cover_leap_day_and_empty_history_without_gaps(self):
        a=date(2024,1,1);b=date(2024,3,31);rs=list(windows(a,b));days=[]
        for start,end in rs:
            self.assertLessEqual((end-start).days,29);days.extend(start+timedelta(days=i) for i in range((end-start).days+1))
        self.assertEqual(len(days),len(set(days)));self.assertEqual(len(days),(b-a).days+1)
        self.put([]);self.assertEqual(summary(self.h)['windows'],1)
    def test_five_replays_one_trade_no_position_or_cost_change(self):
        before=positions(self.db);lots=[tuple(r) for r in self.db.execute('SELECT * FROM lots')]
        for _ in range(5):self.put([self.row()])
        self.assertEqual(summary(self.h)['trades'],1);self.assertEqual(summary(self.h)['conflicts'],0)
        self.assertEqual(positions(self.db),before);self.assertEqual([tuple(r) for r in self.db.execute('SELECT * FROM lots')],lots)
    def test_conflict_preserves_versions(self):
        self.put([self.row()]);self.put([self.row(price='11')])
        self.assertEqual(summary(self.h)['conflicts'],1);self.assertEqual(next(r for r in self.view()['rows'] if r['broker']=='fubon')['status'],'conflict')
    def test_cross_broker_equal_trade_not_collapsed_missing_fees_not_zero(self):
        self.put([self.row()]);rows=self.view()['rows'];self.assertEqual(len(rows),2)
        f=next(r for r in rows if r['broker']=='fubon');e=next(r for r in rows if r['broker']=='esun')
        self.assertIsNone(f['fee']);self.assertIsNone(f['tax']);self.assertIsNone(f['total']);self.assertEqual(e['total'],'212')
        self.assertEqual(f['account_id'],'a');self.assertEqual(e['account_id'],'b')
    def test_other_scope_never_contains_full_history(self):
        self.put([self.row()]);report=build_report(self.db,'2025-02-28',owner='alice')
        self.assertIsNone(report_history(self.db,report))
    def test_source_identity_and_window_out_of_range_rejected(self):
        with self.assertRaises(LedgerError):bind_account(self.h,'a','different-account')
        with self.assertRaises(LedgerError):self.put([self.row(day='2024-01-01')])
        self.assertEqual(summary(self.h)['trades'],0)
    def test_api_poll_duplicate_numeric_precision_single_timeline_row(self):
        from treasury.sync_core import insert_fill
        r=self.row();self.put([r])
        with self.db:insert_fill(self.db,'a',dict(r,price='10.5'))
        rows=[r for r in self.view()['rows'] if r['broker']=='fubon']
        self.assertEqual(len(rows),1);self.assertNotEqual(rows[0]['status'],'conflict');self.assertEqual(len(rows[0]['sources']),2)
    def test_multiple_partial_fills_and_other_account_keep_identity(self):
        self.put([self.row(filled_no='1'),self.row(filled_no='2')])
        save_window(self.h,'b','2025-02-01','2025-02-28',[self.row()])
        self.assertEqual(summary(self.h)['trades'],3)
    def test_manual_review_only_applied_if_source_version_matches(self):
        from treasury.review_editor import listing,save
        r=listing(self.p)['items'][0]
        body=dict(id=r['id'],source_version=r['source_version'],revision=r['revision'],values=dict(r['values'],strategy='MANUAL'),note='Synthetic verification',status='reviewed')
        save(self.p,body)
        self.assertEqual(self.view()['rows'][0]['status'],'reviewed')
        with self.db:self.db.execute("UPDATE email_transactions SET status='review'")
        self.assertEqual(self.view()['rows'][0]['status'],'mail_review')
    def test_excluded_email_hidden_without_ledger_change(self):
        from treasury.review_editor import listing,save
        r=listing(self.p)['items'][0];before=positions(self.db)
        save(self.p,dict(id=r['id'],source_version=r['source_version'],revision=r['revision'],values=r['values'],note='Synthetic duplicate excluded',status='excluded'))
        self.assertEqual(self.view()['rows'],[]);self.assertEqual(positions(self.db),before)
    def test_history_endpoint_scope_and_readonly_projection(self):
        from treasury.web import ReportViewer
        self.put([self.row()]);v=ReportViewer(self.p,scope='all');before=positions(self.db)
        self.assertEqual(v.response('/v1/history')[0],200)
        self.assertEqual(v.response('/v1/history','PUT')[0],405)
        self.assertEqual(ReportViewer(self.p,owner='alice').response('/v1/history')[0],404)
        self.assertEqual(positions(self.db),before)
    def test_multiple_fubon_accounts_do_not_share_one_broker_snapshot(self):
        from treasury.trade_history import mark_broker
        h=dict(accounts={'one':{'broker':'fubon'},'two':{'broker':'fubon'}},reconciliation=[dict(account_id='one',symbol='0042')])
        mark_broker(h,dict(status='ok',holdings=[dict(symbol='0042',quantity='100',quantity_verified=True)],as_of='2025-02-28'))
        self.assertIsNone(h['reconciliation'][0]['broker_quantity'])
