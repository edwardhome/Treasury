import unittest,copy
from datetime import datetime
from adapters.fubon_ticks import quote_event
from treasury.analytics import TW,active_snapshots
from treasury.daily_job import collect
from treasury.market_capture import Recorder
from treasury.live import intraday
from tests.test_analytics import AnalyticsTests,market

class MarketJobsTests(unittest.TestCase):
    setUp=AnalyticsTests.setUp
    tearDown=AnalyticsTests.tearDown
    base=AnalyticsTests.base
    add=AnalyticsTests.add
    feed=AnalyticsTests.feed
    def test_daily_replay_does_not_change_shares_or_duplicate_snapshots(self):
        self.base();q=dict(status='ok',quotes={'SIM':dict(symbol='SIM',price_day='2025-01-01',price='51',is_close=True)})
        first=collect(self.db,q,'2025-01-01');second=collect(self.db,q,'2025-01-01')
        self.assertEqual(first['revision'],second['revision']);self.assertEqual(len(active_snapshots(self.db,'all')),1)
        self.assertEqual(active_snapshots(self.db,'all')[0]['stock_value'],'5100')
    def test_stale_or_trial_close_not_adopted(self):
        self.base();q=dict(status='ok',quotes={'SIM':dict(symbol='SIM',price_day='2024-12-31',price='999',is_close=True)})
        r=collect(self.db,q,'2025-01-01');self.assertEqual(r['close_quotes'],0);self.assertEqual(r['quality'],'partial')
    def test_actual_trades_only(self):
        t=datetime(2025,1,1,9,0,5,tzinfo=TW);data=dict(event='data',channel='trades',data=dict(symbol='0050',price=50,time=int(t.timestamp()*1000000),serial=1))
        self.assertEqual(quote_event(data,{'0050'})['price'],'50')
        data['data']['isTrial']=True;self.assertIsNone(quote_event(data,{'0050'}))
    def test_minute_capture_no_position_or_pnl_invention(self):
        self.base();before=self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0];r=Recorder(self.paths)
        p=dict(as_of='2025-01-01T09:00:00+08:00',report=dict(assets=[dict(asset_class='listed_stock',symbol='SIM',quantity='100',currency='TWD',reference_price='50')]))
        try:
            r.refresh(p);e=dict(kind='quote',symbol='SIM',price='51',event_id='q1',exchange_at='2025-01-01T09:00:05+08:00',received_at='2025-01-01T09:00:05+08:00',session='regular')
            r.pump([e,e],True,'2025-01-01T09:01:01+08:00');bars=intraday(self.db,'all','2025-01-01');bar=next(b for b in bars if b['series']=='stock_value');self.assertEqual(bar['close'],'5100');self.assertEqual(bar['observations'],1)
            self.assertTrue(all(b['close'] is None for b in bars if b['series']=='daily_pnl'));self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],before)
        finally:r.close()

del AnalyticsTests
