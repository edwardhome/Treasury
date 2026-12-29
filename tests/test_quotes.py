import json
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import patch
from adapters.fubon import BrokerError, TW
from adapters.fubon_quotes import FubonQuotes, normalize_quote
from tests.test_broker import FakeSDK, position, result
from tests import test_web
from treasury.workflows import atomic_json
from treasury.web import ReportViewer

NOW = datetime(2026, 12, 1, 14, tzinfo=TW)


def quote(symbol='0050', **changes):
    raw = dict(symbol=symbol, name='Synthetic ETF', date='2026-12-01',
               closePrice=12.5, closeTime=int(NOW.replace(hour=13, minute=30).timestamp()*1000000),
               referencePrice=12, isClose=True, lastPrice=999, isTrial=True)
    raw.update(changes)
    return raw


class QuoteTests(unittest.TestCase):
    def test_trial_price_not_used(self):
        q = normalize_quote(quote(), '0050', NOW)
        self.assertEqual(q['price'], '12.5')
        self.assertTrue(q['is_close'])

    def test_missing_actual_trade_is_not_zero_or_trial(self):
        with self.assertRaises(BrokerError):
            normalize_quote(quote(closePrice=None), '0050', NOW)

    def test_wrong_symbol_future_and_wrong_timestamp_rejected(self):
        for raw in (quote(symbol='9999'), quote(date='2026-12-02'),
                    quote(closeTime=int((NOW+timedelta(days=1)).timestamp()*1000000))):
            with self.assertRaises(BrokerError): normalize_quote(raw, '0050', NOW)


class SnapshotTests(unittest.TestCase):
    def make_broker(self, odd=7, check_qty=1007):
        sdk = FakeSDK()
        sdk.positions = [position(today_qty=1000, odd={'today_qty': odd})]
        sdk.accounting.unrealized_gains_and_loses = lambda a: result([position(today_qty=check_qty)])
        sdk.marketdata = Obj(rest_client=Obj(stock=Obj(intraday=Obj(quote=lambda **kw: quote()))))
        broker = FubonQuotes('/unused', allow_live=True)
        broker._sdk = sdk; broker._account = sdk.accounts[0]
        broker._account_number = '000002'; broker._branch = '0001'
        return broker

    def test_regular_and_odd_crosscheck_exact_value(self):
        data = self.make_broker().snapshot(NOW)
        self.assertEqual(data['holdings'][0]['quantity'], '1007')
        self.assertEqual(data['stock_value'], '12587.5')
        self.assertNotIn('account', json.dumps(data))
        self.assertNotIn('branch_no', json.dumps(data))

    def test_quantity_disagreement_excluded(self):
        data = self.make_broker(check_qty=1000).snapshot(NOW)
        self.assertIsNone(data['holdings'][0]['quantity'])
        self.assertIsNone(data['stock_value'])
        self.assertEqual(data['unpriced_count'], 1)

    def test_odd_only_position(self):
        broker = self.make_broker(odd=7, check_qty=7)
        broker._sdk.positions[0]['today_qty'] = 0
        self.assertEqual(broker.snapshot(NOW)['stock_value'], '87.5')

    def test_empty_inventory_and_wrong_identity(self):
        broker = self.make_broker()
        broker._sdk.positions = []
        with self.assertRaises(BrokerError): broker.snapshot(NOW)
        broker = self.make_broker()
        broker._sdk.positions[0]['account'] = 'other'
        with self.assertRaises(BrokerError): broker.snapshot(NOW)

    def test_missing_quote_keeps_holding_and_marks_partial(self):
        broker = self.make_broker()
        broker._sdk.marketdata.rest_client.stock.intraday.quote = lambda **kw: quote(closePrice=None)
        data = broker.snapshot(NOW)
        self.assertEqual(data['holdings'][0]['quantity'], '1007')
        self.assertIsNone(data['holdings'][0]['value'])
        self.assertEqual(data['quality'], 'partial')


class BrokerEndpointTests(unittest.TestCase):
    def test_private_scope_and_no_database_access(self):
        fixture = test_web.ViewerTests(); fixture.setUp()
        try:
            paths = fixture.paths
            with patch('sqlite3.connect', side_effect=AssertionError('no ledger access')):
                atomic_json(paths, 'all', 'broker.json', {'scope':'all','holdings':[]})
                self.assertEqual(fixture.viewer.response('/v1/broker')[0], 200)
                self.assertEqual(fixture.viewer.response('/v1/broker?scope=all')[0], 400)
                self.assertEqual(fixture.viewer.response('/v1/broker', 'POST')[0], 405)
                other = ReportViewer(paths, owner='synthetic-owner')
                self.assertEqual(other.response('/v1/broker')[0], 404)
                atomic_json(paths, 'all', 'portfolio.json', {'scope':'all','report':{'scope_id':'all'}})
                self.assertEqual(fixture.viewer.response('/v1/portfolio')[0], 200)
                self.assertEqual(other.response('/v1/portfolio')[0], 404)
                self.assertEqual(fixture.viewer.response('/v1/portfolio?scope=all')[0], 400)
        finally: fixture.tearDown()
