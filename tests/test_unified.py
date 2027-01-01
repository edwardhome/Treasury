import os
import tempfile
import unittest
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize, connect
from treasury.model import apply_batch
from treasury.unified import build_unified, market_symbols
from treasury.portfolio import build_report
from tests.test_v03 import setup_records, quote
from tests import test_quotes
from tests.test_quotes import quote as api_quote, NOW
from decimal import Decimal
from treasury.receiver import policy
from treasury.model import positions
from scripts.query_portfolio import update_trades
from types import SimpleNamespace


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mask = os.umask(0o077)
        root = Path(self.tmp.name)
        self.paths = Paths(str(root/'data'), {'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')})
        initialize(self.paths)
        self.db = connect(self.paths.db)
        records = setup_records('70', '700', 'listed_stock', symbol='0050')
        # Same security at another custodian, plus a manual nonlisted holding.
        records += [dict(entity='lot',lot_id='other-lot',instrument_id='i',original_quantity='30',original_cost='300',acquired_on='2025-01-01'),
                    dict(entity='event',event_id='other-open',account_id='b',instrument_id='i',lot_id='other-lot',kind='opening',effective_date='2025-01-01',quantity='30',amount='300'),
                    dict(entity='instrument',instrument_id='private',name='Synthetic equity',asset_class='unlisted_equity',currency='TWD',unit='股'),
                    dict(entity='lot',lot_id='private-lot',instrument_id='private',original_quantity='5',original_cost='500',acquired_on='2025-01-01'),
                    dict(entity='event',event_id='private-open',account_id='b',instrument_id='private',lot_id='private-lot',kind='opening',effective_date='2025-01-01',quantity='5',amount='500'),
                    quote('old-reference','10',True,True,method='market',verification='user_supplied')]
        apply_batch(self.db, records, True)
        self.market = {'scope':'all','revision':1,'status':'ok','as_of':'2025-02-01T14:00:00+08:00',
                       'holdings':[{'symbol':'0050','quantity':'70'}],
                       'quotes':{'0050':dict(symbol='0050',price='12',price_day='2025-02-01',price_at='2025-02-01T13:30:00+08:00',reference_price='11',price_change_ratio=str(Decimal(1)/11),source='synthetic')}}

    def tearDown(self):
        self.db.close();self.tmp.cleanup();os.umask(self.mask)

    def test_one_total_uses_all_custodians_never_adds_broker_snapshot(self):
        before = self.paths.db.read_bytes()
        result = build_unified(self.db, self.market, '2025-02-01')['report']
        self.assertEqual(result['totals']['priced_assets'], '1700')
        groups = result['analytics']['holdings']
        stock = next(g for g in groups if g['symbol']=='0050')
        self.assertEqual((stock['quantity'],stock['value'],stock['unrealized']),('100','1200','200'))
        self.assertEqual(result['analytics']['unified']['price_change_estimate'],'100')
        self.assertIsNone(result['analytics']['unified']['daily_pnl'])
        self.assertEqual(self.paths.db.read_bytes(), before)

    def test_account_filter_costs_and_manual_reference_preserved(self):
        result = build_unified(self.db,self.market,'2025-02-01')['report']
        groups = result['analytics']['holdings_by_account']
        self.assertEqual(groups['a'][0]['value'],'840')
        self.assertEqual(next(g['value'] for g in groups['b'] if g['symbol']=='0050'),'360')
        self.assertEqual(self.db.execute('SELECT price FROM valuations').fetchone()[0],'10')
        self.assertTrue(all(a['manual_reference_price']=='10' for a in result['assets'] if a['symbol']=='0050'))

    def test_missing_quote_uses_reference_and_does_not_fabricate_daily_return(self):
        self.market['quotes'] = {}
        result = build_unified(self.db,self.market,'2025-02-01')['report']
        self.assertEqual(result['totals']['priced_assets'],'1500')
        self.assertIsNone(result['analytics']['unified']['price_change_estimate'])

    def test_latest_session_survives_midnight_and_weekend(self):
        for day in ('2025-02-02', '2025-02-03'):
            report = build_unified(self.db, self.market, day)['report']
            self.assertFalse(any(w['reason'].startswith('行情截至') for w in report['warnings']))
            self.assertTrue(any(w['reason']=='部分歸屬待確認' for w in report['warnings']))
            result = report['analytics']
            self.assertEqual(result['unified']['market_notices'], [])
            self.assertEqual(result['unified']['price_day'], '2025-02-01')
            self.assertEqual(result['unified']['price_change_estimate'], '100')
            self.assertEqual(result['holdings'][0]['price_change_estimate'], '100')

    def test_mixed_quote_dates_do_not_combine_different_sessions(self):
        apply_batch(self.db, [
            dict(entity='instrument', instrument_id='second', name='Synthetic stock', asset_class='listed_stock', currency='TWD', unit='股', symbol='2330'),
            dict(entity='lot', lot_id='second-lot', instrument_id='second', original_quantity='1', original_cost='10', acquired_on='2025-01-01'),
            dict(entity='event', event_id='second-open', account_id='a', instrument_id='second', lot_id='second-lot', kind='opening', effective_date='2025-01-01', quantity='1', amount='10'),
        ], True)
        self.market['quotes']['2330'] = dict(self.market['quotes']['0050'], symbol='2330', price_day='2025-02-02', price_at='2025-02-02T13:30:00+08:00')
        result = build_unified(self.db, self.market, '2025-02-03')['report']['analytics']
        self.assertEqual(result['unified']['price_day'], '2025-02-02')
        self.assertIsNone(result['unified']['price_change_estimate'])
        self.assertIn('0050', result['unified']['missing_symbols'])
        self.assertEqual(result['unified']['market_notices'], [dict(symbol='0050',price_day='2025-02-01',reason='行情尚未更新至最近交易日')])
        self.assertIsNone(next(g for g in result['holdings'] if g['symbol']=='0050')['price_change_estimate'])

    def test_ro_database_is_sufficient(self):
        self.db.close();self.db=connect(self.paths.db,readonly=True)
        self.assertEqual(build_unified(self.db,self.market,'2025-02-01')['scope'],'all')

    def test_market_universe_includes_other_custodian_symbol(self):
        self.assertEqual(market_symbols(build_report(self.db,'2025-02-01',scope='all')), {'0050'})
        fixture = test_quotes.SnapshotTests()
        broker = fixture.make_broker()
        seen=[]
        def get_quote(**kw):
            seen.append(kw['symbol'])
            return api_quote(symbol=kw['symbol'])
        broker._sdk.marketdata.rest_client.stock.intraday.quote=get_quote
        data=broker.snapshot(NOW,symbols={'0050','2330'})
        self.assertEqual(set(seen),{'0050','2330'})
        self.assertEqual(set(data['quotes']),{'0050','2330'})
        self.assertEqual(len(data['holdings']),1)

    def test_duplicate_broker_sale_changes_only_mapped_account(self):
        with self.db:
            self.db.execute("UPDATE accounts SET broker='fubon' WHERE account_id='a'")
        policy(self.db,'a','2025-02-01',cost_method='fifo',baseline_confirmed=True)
        fill=dict(day='2025-02-01',symbol='0050',side='S',order_no='synthetic-order',filled_no='synthetic-fill',shares=10,price='12',fee='1',tax='1',net=None,source='synthetic')
        broker=SimpleNamespace(identity_hash='synthetic-identity',history=lambda start,end:[fill])
        data={'holdings':[{'symbol':'0050','quantity':'60','quantity_verified':True}]}
        first=update_trades(self.paths,'a',broker,data,'2025-02-01')
        second=update_trades(self.paths,'a',broker,data,'2025-02-01')
        self.assertEqual((first['booked'],second['booked']),(1,0))
        actual=positions(self.db,'2025-02-01')
        self.assertEqual(actual[('a','lot')]['quantity'],60)
        self.assertEqual(actual[('b','other-lot')]['quantity'],30)
        self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],1)

    def test_cutover_excludes_opening_day_trades(self):
        with self.db:self.db.execute("UPDATE accounts SET broker='fubon' WHERE account_id='a'")
        policy(self.db,'a','2025-02-02',cost_method='fifo',baseline_confirmed=True)
        fill=dict(day='2025-02-01',symbol='0050',side='B',order_no='synthetic-order',filled_no='synthetic-fill',shares=10,price='12',fee=None,tax=None,net=None,source='synthetic')
        broker=SimpleNamespace(identity_hash='synthetic-identity',history=lambda start,end:[fill])
        data={'holdings':[{'symbol':'0050','quantity':'70','quantity_verified':True}]}
        result=update_trades(self.paths,'a',broker,data,'2025-02-01')
        self.assertEqual(result['booked'],0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],0)
