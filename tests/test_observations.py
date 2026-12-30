import copy,os,tempfile,unittest
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize,open_store
from treasury.observations import capture,daily
from treasury.analytics import active_snapshots,source_revision

class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(self.paths);self.db=open_store(self.paths)
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def portfolio(self,value='1200',scope='all',at='2025-02-03T10:01:00+08:00'):
        return dict(status='ok',scope=scope,as_of=at,report=dict(assets=[dict(asset_class='listed_stock',converted_value=value)],totals=dict(priced_assets=value or '0',excluded_asset_count=int(value is None)),analytics=dict(unified=dict(price_day='2025-02-03'))))
    def test_idempotent_latest_observation_not_pnl_or_ledger(self):
        before=self.db.execute('SELECT count(*) FROM ledger_events').fetchone()[0]
        p=self.portfolio();self.assertEqual(capture(self.db,p),'new');self.assertEqual(capture(self.db,p),'duplicate')
        self.assertEqual(capture(self.db,self.portfolio('1300',at='2025-02-03T10:02:00+08:00')),'new')
        rows=daily(self.db,'all','2025-02-03');self.assertEqual(len(rows),1);self.assertEqual(rows[0]['stock_value'],'1300');self.assertIsNone(rows[0]['daily_pnl'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM ledger_events').fetchone()[0],before)
        self.assertEqual(active_snapshots(self.db,'all'),[])
        self.assertEqual(self.db.execute('SELECT count(*) FROM recalculation_queue').fetchone()[0],0)
    def test_scope_and_date_do_not_leak(self):
        capture(self.db,self.portfolio('1200'));capture(self.db,self.portfolio('200',scope='alice'))
        self.assertEqual(daily(self.db,'all','2025-02-03')[0]['stock_value'],'1200')
        self.assertEqual(daily(self.db,'alice','2025-02-03')[0]['stock_value'],'200')
        self.assertEqual(daily(self.db,'bob','2025-02-03'),[]);self.assertEqual(daily(self.db,'all','2025-02-02'),[])
    def test_missing_prices_and_failed_query_not_zero(self):
        p=self.portfolio(None);capture(self.db,p);r=daily(self.db,'all','2025-02-03')[0]
        self.assertIsNone(r['stock_value']);self.assertIsNone(r['priced_assets']);self.assertEqual(r['unpriced_count'],1)
        self.assertEqual(capture(self.db,dict(status='error')),'skipped')
