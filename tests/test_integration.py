"""Public synthetic-only integration and read-boundary regression checks."""
import ast,json,os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from datetime import date,timedelta
from unittest.mock import patch
from adapters.fubon_stream import FubonStream
from adapters.fubon import BrokerError
from tests.test_broker import FakeSDK,fill,result
from tests.test_v03 import setup_records
from treasury.paths import Paths
from treasury.storage import initialize,open_store
from treasury.model import apply_batch
from treasury.analytics import import_inputs
from treasury.live import PortfolioEngine,intraday
from treasury.receiver import policy,ingest_fill
from treasury.performance import monthly
from treasury.workflows import atomic_json
from treasury.web import ReportViewer
from treasury.sync_core import LedgerError

class StreamSDK(FakeSDK):
    def set_on_filled(self,callback):self.calls.append('register_fill');self.callback=callback
    def apikey_login(self,*args):
        self.callback(0,fill(filled_time='09:01:02.123456'))
        return super().apikey_login(*args)
    def init_realtime(self):
        self.calls.append('init_market');self.marketdata=Obj(websocket_client=Obj(stock=self),rest_client=Obj(stock=Obj(historical=Obj(candles=self.candles))))
    def on(self,event,callback):setattr(self,'on_'+event,callback)
    def connect(self):self.calls.append('connect')
    def subscribe(self,item):self.calls.append(('subscribe',item))
    def disconnect(self):self.calls.append('disconnect')
    def candles(self,**kw):return {'symbol':kw['symbol'],'timeframe':'D','data':[dict(date=kw['from'],open=100,high=104,low=97,close=102,change=3)]}

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')});initialize(self.paths);self.db=open_store(self.paths)
    def tearDown(self):self.db.close();self.temp.cleanup();os.umask(self.mask)
    def credentials(self):
        root=self.root/'credentials';root.mkdir(mode=0o700)
        values={'fixture.pfx':'SYNTHETIC','FB_ID':'SYNTHETIC','FB_KEY':'SYNTHETIC','FB_CERT':str(root/'fixture.pfx'),'FB_PASS':'SYNTHETIC','FB_ACCOUNT':'000002','FB_BRANCH':'0001','IDENTITY_SALT':'SYNTHETIC-SALT-AT-LEAST-32-BYTES-LONG','QUERY_ONLY_CONFIRMED':'accounting-and-history-only','MARKET_QUERY_CONFIRMED':'market-data-only'}
        for k,v in values.items():(root/k).write_text(v)
        return root
    def test_stream_registers_before_login_and_retains_callback(self):
        sdk=StreamSDK()
        with FubonStream(self.credentials(),sdk_factory=lambda:sdk,allow_live=True) as b:
            rows=b.drain();self.assertEqual(sdk.calls[:2],['register_fill','login']);self.assertEqual(rows[0][0],'fill');self.assertTrue(rows[0][1]['event_time'].endswith('09:01:02.123456+08:00'))
            self.assertIsNone(rows[0][1]['fee']);self.assertEqual(b.history(date(2026,12,1),date(2026,12,1))[0]['filled_no'],'000001')
    def test_market_permission_and_fixed_daily_reference(self):
        sdk=StreamSDK();creds=self.credentials()
        with FubonStream(creds,sdk_factory=lambda:sdk,allow_live=True) as b:
            (creds/'MARKET_QUERY_CONFIRMED').unlink()
            with self.assertRaises(BrokerError):b.start_market({'0050'})
            (creds/'MARKET_QUERY_CONFIRMED').write_text('market-data-only');b.start_market({'0050'});records=b.daily('0050',date(2026,12,1),date(2026,12,1))
            import_inputs(self.db,records,True);self.assertEqual(import_inputs(self.db,records,True)['duplicate'],1)
            row=json.loads(self.db.execute("SELECT payload FROM analytical_inputs WHERE kind='market_daily'").fetchone()[0]);self.assertEqual(row['reference_price'],'99')
    def test_market_microseconds_are_quotes_not_personal_fills(self):
        sdk=StreamSDK()
        with FubonStream(self.credentials(),sdk_factory=lambda:sdk,allow_live=True) as b:
            b.drain();b.start_market({'0050'});sdk.on_message(json.dumps({'event':'data','channel':'trades','data':{'symbol':'0050','price':'75','time':1796086862123456,'serial':3}}));out=b.drain()
            self.assertEqual(out[0][0],'quote');self.assertIn('.123456',out[0][1]['exchange_at']);self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],0)
    def test_stream_boundary_has_no_trading_operations(self):
        tree=ast.parse(Path('adapters/fubon_stream.py').read_text());attrs={n.attr.lower() for n in ast.walk(tree) if isinstance(n,ast.Attribute)}
        self.assertFalse(attrs&{'place_order','modify_order','cancel_order','order','transfer','withdraw','deposit'})
    def test_read_models_scope_permissions_traversal_and_no_database(self):
        atomic_json(self.paths,'all','live.json',{'scope':'all','revision':2,'total_value':'123'})
        v=ReportViewer(self.paths,scope='all')
        with patch('sqlite3.connect',side_effect=AssertionError('viewer opens no DB')):
            self.assertEqual(v.response('/v1/live')[0],200)
            self.assertEqual(v.response('/v1/intraday?date=../../ledger')[0],400)
            self.assertEqual(v.response('/v1/intraday?date=2025-02-31')[0],400)
            self.assertEqual(v.response('/v1/live?scope=other')[0],400)
            self.assertEqual(v.response('/v1/live','POST')[0],405)
        atomic_json(self.paths,'all','live.json',{'scope':'other','total_value':'PRIVATE_SENTINEL'})
        status,_,body=v.response('/v1/live');self.assertEqual(status,503);self.assertNotIn(b'PRIVATE_SENTINEL',body)
    def test_read_model_symlink_rejected(self):
        atomic_json(self.paths,'all','live.json',{'scope':'all'});v=ReportViewer(self.paths,scope='all')
        from treasury.workflows import export_root
        file=export_root(self.paths,'all')/'live.json';file.unlink();file.symlink_to(self.paths.db);self.assertEqual(v.response('/v1/live')[0],503)
    def test_late_buffer_event_revises_closed_minute(self):
        e=PortfolioEngine(self.db,'all',{'SIM':'1'},cash='0');e.market_connected=True
        e.accept(dict(kind='quote',event_id='1',symbol='SIM',price='100',exchange_at='2025-01-02T09:00:01+08:00'));e.advance('2025-01-02T09:01:00+08:00')
        e.accept(dict(kind='quote',event_id='2',symbol='SIM',price='120',exchange_at='2025-01-02T09:00:30+08:00',received_at='2025-01-02T09:00:31+08:00'))
        row=next(b for b in intraday(self.db,'all','2025-01-02') if b['series']=='stock_value');self.assertEqual(row['high'],'120');self.assertEqual(row['revision'],2)
    def test_older_fill_not_lost_on_subsequent_quote(self):
        e=PortfolioEngine(self.db,'all',{'SIM':'1'},prices={'SIM':'100'},cash='1000')
        e.accept(dict(kind='quote',event_id='1',symbol='SIM',price='100',exchange_at='2025-01-02T09:05:00+08:00'))
        e.accept(dict(kind='fill',event_id='old',symbol='SIM',quantity='1',price='100',side='B',fee='0',tax='0',exchange_at='2025-01-02T09:00:00+08:00'))
        e.accept(dict(kind='quote',event_id='2',symbol='SIM',price='101',exchange_at='2025-01-02T09:05:01+08:00'));self.assertEqual(e.snapshot()['stock_value'],'202')
    def test_valid_unmapped_sale_retains_fact_without_changing_book(self):
        r=setup_records('100','5000','listed_stock',symbol='SIM');apply_batch(self.db,r,True);policy(self.db,'a','2025-01-02',baseline_confirmed=True)
        with self.assertRaises(LedgerError):ingest_fill(self.db,'a',dict(day='2025-01-02',symbol='SIM',side='S',order_no='o',filled_no='1',shares=10,price='50',fee='0',tax='0',source='synthetic'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],1);self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],1);self.assertEqual(self.db.execute('SELECT booked FROM fill_receipts').fetchone()[0],0)
    def test_numeric_input_retry_is_canonical(self):
        r=dict(record_id='cash',kind='cash',effective_at='2025-01-01T00:00:00+08:00',category='opening',amount=100)
        import_inputs(self.db,[r],True);self.assertEqual(import_inputs(self.db,[dict(r,amount='100.00')],True)['duplicate'],1)
    def test_missing_calendar_tail_not_called_complete_month(self):
        records=[]
        for d,v in [('2024-12-31','100'),('2025-01-29','110')]:
            records.extend([dict(record_id='cal'+d,kind='calendar',effective_at=d+'T00:00:00+08:00',is_open=True),dict(record_id='val'+d,kind='performance_endpoint',effective_at=d+'T13:30:00+08:00',value=v,official_close=True,quality='verified'),dict(record_id='idx'+d,kind='benchmark_daily',effective_at=d+'T13:30:00+08:00',benchmark='TAIEX_TR',basis='total_return',value=v,source='synthetic')])
        import_inputs(self.db,records,True);r=monthly(self.db,as_of='2025-02-01');self.assertEqual(r['complete_months'],0);self.assertIsNone(r['months'][-1]['twr'])
    def test_upgrade_v3_preserves_holdings_and_full_backup(self):
        import re
        from treasury.recovery import upgrade_v3
        from treasury.portfolio import build_report
        apply_batch(self.db,setup_records(),True);before=build_report(self.db,scope='all')
        tables=re.findall(r'CREATE TABLE (\w+)',Path('migrations/004_analytics.sql').read_text()+Path('migrations/005_email_finance.sql').read_text())
        for table in reversed(tables):self.db.execute('DROP TABLE '+table)
        self.db.execute('DELETE FROM schema_migrations WHERE version>=4');self.db.execute('PRAGMA user_version=3');self.db.commit();self.db.execute('PRAGMA journal_mode=WAL');self.db.close()
        result=upgrade_v3(self.paths);self.db=open_store(self.paths)
        self.assertTrue(result['projection_identical']);self.assertEqual(before,build_report(self.db,scope='all'));self.assertTrue(Path(result['backup']).with_name('manifest.json').is_file())
        from treasury.recovery import restore
        target=Paths(str(self.root/'restored'),{'XDG_CONFIG_HOME':str(self.root/'restore-config'),'XDG_STATE_HOME':str(self.root/'restore-state')});restored=restore(Path(result['backup']).parent,target);self.assertTrue(restored['upgrade_required']);self.assertTrue(upgrade_v3(target)['projection_identical'])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(),[])
    def test_ranges_do_not_double_cash_or_invent_subportfolio(self):
        from treasury.analytics import cash_state
        inputs=[dict(record_id='overall',kind='cash',effective_at='2025-01-01T00:00:00+08:00',category='opening',amount='100'),dict(record_id='subset',kind='cash',portfolio_range='listed',effective_at='2025-01-01T00:00:00+08:00',category='opening',amount='80')]
        import_inputs(self.db,inputs,True);self.assertEqual(cash_state(self.db,'all','2025-01-01')['cash'],100);self.assertEqual(monthly(self.db,portfolio_range='listed')['months'],[])
    def test_mark_groups_uses_decimal_and_preserves_reference_source(self):
        from decimal import Decimal
        from treasury.workflows import mark_groups
        g={'asset_class':'listed_stock','currency':'TWD','symbol':'SIM','quantity':'3','cost':'0.2','value':'0.3','daily_pnl':'0.1','reference_price':'0.1'}
        r=mark_groups([g],{'SIM':Decimal('0.2')})[0];self.assertEqual((r['value'],r['unrealized'],r['daily_pnl']),('0.6','0.4','0.4'));self.assertEqual(g['reference_price'],'0.1')
    def test_day_rollover_requires_new_daily_baseline(self):
        e=PortfolioEngine(self.db,'all',{'SIM':'1'},cash='0',previous_close='100')
        e.accept(dict(kind='quote',event_id='one',symbol='SIM',price='100',exchange_at='2025-01-02T13:30:00+08:00'));e.advance('2025-01-02T13:31:00+08:00')
        with self.assertRaises(LedgerError):e.accept(dict(kind='quote',event_id='two',symbol='SIM',price='101',exchange_at='2025-01-03T09:00:00+08:00'))
        self.assertEqual(len([r for r in intraday(self.db,'all','2025-01-02') if r['series']=='stock_value']),1)
    def test_late_dividend_rebuilds_month_and_is_idempotent(self):
        from treasury.analytics import snapshot,active_snapshots
        r=setup_records('100','5000','listed_stock',symbol='SIM');r[-2]['acquired_on']='2024-12-31';r[-1].update(effective_date='2024-12-31',fee='0',tax='0');apply_batch(self.db,r,True)
        records=[dict(record_id='coverage',kind='coverage',effective_at='2024-12-31T00:00:00+08:00',cash_complete=True,fees_complete=True,holdings_complete=True),dict(record_id='cash',kind='cash',effective_at='2024-12-31T00:00:00+08:00',category='opening',amount='0')]
        from tests.test_analytics import market
        for day,price,index in [('2024-12-31','50','100'),('2025-01-31','55','110')]:
            records.extend([dict(record_id='cal'+day,kind='calendar',effective_at=day+'T00:00:00+08:00',is_open=True),market(day,price),dict(record_id='idx'+day,kind='benchmark_daily',effective_at=day+'T13:30:00+08:00',benchmark='TAIEX_TR',basis='total_return',value=index,source='synthetic')])
        import_inputs(self.db,records,True);snapshot(self.db,'2024-12-31');snapshot(self.db,'2025-01-31');self.db.commit();self.assertEqual(monthly(self.db,as_of='2025-02-01')['months'][-1]['twr'],'0.1')
        dividend=dict(record_id='late-dividend',kind='cash',effective_at='2025-01-20T09:00:00+08:00',category='dividend',amount='100')
        result=import_inputs(self.db,[dividend],True);self.assertEqual(result['rebuilt_snapshots'],1);m=monthly(self.db,as_of='2025-02-01',persist=True)['months'][-1];self.db.commit();self.assertEqual(m['twr'],'0.12');self.assertEqual(m['benchmarks']['TAIEX_TR']['return'],'0.1')
        self.assertEqual(import_inputs(self.db,[dividend],True)['rebuilt_snapshots'],0);self.assertEqual(len(active_snapshots(self.db,'all')),2)
