import json,os,tempfile,unittest
from datetime import date,timedelta
from decimal import Decimal as D
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize,open_store
from treasury.model import apply_batch,positions
from treasury.analytics import import_inputs,snapshot,backfill,active_snapshots
from treasury.performance import monthly,geometric,max_drawdown
from treasury.comparison import create_case,evaluate_case,corporate_value,cases
from treasury.receiver import policy,ingest_fill
from treasury.live import PortfolioEngine,intraday,minute_key
from treasury.sync_core import LedgerError,day_windows
from tests.test_v03 import setup_records,event

DAY='2025-01-01'
def at(day,time='13:30:00'):return day+'T'+time+'+08:00'
def market(day,price,symbol='SIM',**kw):
    p=str(price);r=dict(record_id='price-'+symbol+'-'+day+'-'+p,kind='market_daily',effective_at=at(day),symbol=symbol,open=p,high=p,low=p,close=p,change='0',adjusted=False,source='synthetic-only');r.update(kw);return r
class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')});initialize(self.paths);self.db=open_store(self.paths)
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def add(self,rs):return apply_batch(self.db,rs,True)
    def feed(self,*rs):return import_inputs(self.db,list(rs),True)
    def base(self,q='100',cost='5000'):
        rs=setup_records(q,cost,kind='listed_stock',symbol='SIM');rs[-1]['kind']='opening';rs[-1]['fee']='0';rs[-1]['tax']='0';rs[-2]['history_complete']=True;self.add(rs)
        self.feed(dict(record_id='coverage',kind='coverage',effective_at=at(DAY,'00:00:00'),cash_complete=True,fees_complete=True,holdings_complete=True),dict(record_id='cash-opening',kind='cash',effective_at=at(DAY,'00:00:00'),category='opening',amount='0',account_id='a'))
    def calendar(self,*days,closed=()):
        self.feed(*[dict(record_id='cal-'+d,kind='calendar',effective_at=at(d,'00:00:00'),is_open=d not in closed) for d in days])
    def test_S1_price_only_gain_and_deposit_idempotent_snapshot(self):
        self.base();self.calendar(DAY,'2025-01-02');self.feed(market(DAY,50),market('2025-01-02',52))
        first=snapshot(self.db,DAY);self.feed(dict(record_id='deposit',kind='cash',effective_at=at('2025-01-02','10:00:00'),category='deposit',amount='1000',account_id='a'))
        second=snapshot(self.db,'2025-01-02');self.assertEqual((first['total_value'],second['total_value'],second['daily_pnl']),('5000','6200','200'))
        self.assertEqual(snapshot(self.db,'2025-01-02'),second);self.assertEqual(len(active_snapshots(self.db,'all')),2)
    def test_S2_sale_receivable_and_settlement_no_double_pnl(self):
        self.base();self.calendar(DAY,'2025-01-02','2025-01-03');self.feed(market(DAY,50));snapshot(self.db,DAY)
        self.add([dict(event('sold','sell','100','5000',fee='20',tax='0'),effective_date='2025-01-02')])
        claim=dict(record_id='claim',kind='settlement',effective_at=at('2025-01-02','10:00:00'),amount='4980',fees_known=True,account_id='a')
        self.feed(claim);s=snapshot(self.db,'2025-01-02');self.assertEqual((s['total_value'],s['receivable'],s['daily_pnl']),('4980','4980','-20'))
        self.feed(dict(claim,record_id='settled',supersedes='claim',settled_at=at('2025-01-03','09:00:00')))
        end=snapshot(self.db,'2025-01-03');self.assertEqual((end['total_value'],end['cash'],end['receivable'],end['daily_pnl']),('4980','4980','0','0'))
    def test_S3_31_day_reconstruction_gap_and_repair(self):
        self.base();days=[(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(31)];self.calendar(*days)
        self.feed(*[market(d,50) for d in days if d!='2025-01-15'])
        result=backfill(self.db,days[0],days[-1]);self.assertEqual(result[14]['quality'],'partial');self.assertIsNone(result[14]['total_value']);self.assertEqual(result[0]['quality'],'estimated')
        self.feed(market('2025-01-15',51));backfill(self.db,'2025-01-15',days[-1]);backfill(self.db,'2025-01-15',days[-1])
        self.assertEqual(len(active_snapshots(self.db,'all')),31);self.assertEqual([((b-a).days+1) for a,b in day_windows(days[0],days[-1])],[30,1])
    def test_S4_holiday_carry_and_verified_revision_protection(self):
        self.base();self.calendar(DAY,'2025-01-02',closed=('2025-01-02',));self.feed(market(DAY,50));snapshot(self.db,DAY)
        s=snapshot(self.db,'2025-01-02');self.assertEqual(s['items'][0]['valuation_date'],DAY);self.assertEqual(s['daily_pnl'],'0')
        with self.assertRaises(LedgerError):snapshot(self.db,DAY,quality='estimated',reason='rebuild')
        self.assertEqual(active_snapshots(self.db,'all')[0]['quality'],'verified')
    def sale_case(self,allocated=True):
        self.base('150','7500');self.calendar('2025-01-02','2025-01-03','2025-01-04')
        self.add([dict(event('sale','sell','100','5000',fee='20',tax='0'),effective_date='2025-01-02')])
        self.feed(market('2025-01-03',40,'0050'),market('2025-01-04',42,'0050'),market('2025-01-04',53),dict(record_id='div',kind='corporate_action',effective_at=at('2025-01-04','09:00:00'),symbol='SIM',action='dividend',per_share='2',paid_at=at('2025-01-04','10:00:00')))
        link={'event_id':'sale','quantity':'100','available_at':at('2025-01-03','09:00:00')}
        if allocated:link['destinations']=[{'paid':'4000','paid_at':at('2025-01-03','10:00:00'),'reference':'4400','valuation_date':'2025-01-04','verified':True,'comparable':True,'adopted':True}]
        r={'case_id':'case','scope':'all','links':[link],'buy_fee_rate':'0','minimum_buy_fee':'0','benchmark':'0050'};create_case(self.db,r,True);return r
    def test_C1_three_paths_partial_sale(self):
        self.sale_case();r=evaluate_case(self.db,'case','2025-01-04',persist=True)
        self.assertEqual([r['plans'][k]['value'] for k in ('actual','hold','benchmark')],['5380','5500','5228'])
        self.assertEqual(r['differences'],{'hold':'-120','benchmark':'152'});self.assertEqual(positions(self.db,'2025-01-04')[('a','lot')]['quantity'],50)
    def test_C2_unassigned_overallocation_and_ledger_unchanged(self):
        record=self.sale_case(False);before=[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')]
        self.assertIsNone(evaluate_case(self.db,'case','2025-01-04')['plans']['actual']['value'])
        bad=dict(record,case_id='over');self.assertRaises(LedgerError,create_case,self.db,bad,True)
        self.assertEqual(before,[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')])
    def test_C3_split_and_dividend_receivable_cash_conservation(self):
        self.feed(dict(record_id='split',kind='corporate_action',effective_at=at('2025-01-03'),symbol='SIM',action='split',ratio='2'),dict(record_id='distribution',kind='corporate_action',effective_at=at('2025-01-04'),symbol='SIM',action='dividend',per_share='1',paid_at=at('2025-01-05')))
        a=corporate_value(self.db,'SIM',D(100),'2025-01-02','2025-01-03',D(30));b=corporate_value(self.db,'SIM',D(100),'2025-01-02','2025-01-04',D(29));c=corporate_value(self.db,'SIM',D(100),'2025-01-02','2025-01-05',D(29))
        self.assertEqual([x['value'] for x in (a,b,c)],['6000','6000','6000']);self.assertEqual((b['receivable'],c['cash']),('200','200'))
    def test_C4_unverified_funding_price_does_not_inflate_actual(self):
        r=self.sale_case();r['links'][0]['destinations'][0].update(verified=False,reference='9000');r['revision_reason']='scenario only';create_case(self.db,r,True)
        self.assertEqual(evaluate_case(self.db,'case','2025-01-04')['plans']['actual']['value'],'4980')
    def test_C5_missing_intended_price_old_rules_and_owner_filter(self):
        r=self.sale_case();self.db.execute("DELETE FROM analytical_inputs WHERE kind='market_daily' AND record_id LIKE 'price-0050-2025-01-03%'");self.db.commit()
        self.assertIsNone(evaluate_case(self.db,'case','2025-01-04')['plans']['benchmark']['value'])
        self.assertEqual(cases(self.db,'alice'),[]);r.update(status='archived',end='2025-01-04',revision_reason='finished');create_case(self.db,r,True)
        self.assertEqual(evaluate_case(self.db,'case','2025-01-04',revision=1)['status'],'active');self.assertEqual(len(cases(self.db)),1)
    def fill(self,filled='1',q=20,**kw):
        r=dict(day='2025-01-02',symbol='SIM',side='B',order_no='order',filled_no=filled,shares=q,price='50',fee='0',tax='0',source='synthetic');r.update(kw);return r
    def test_F1_cutover_old_fills_not_counted(self):
        self.base('100','5000');policy(self.db,'a','2025-01-02',cost_method='fifo',baseline_confirmed=True)
        self.assertEqual(ingest_fill(self.db,'a',self.fill(day=DAY,q=100))['status'],'before_cutover')
        ingest_fill(self.db,'a',self.fill());self.assertEqual(sum(p['quantity'] for (a,l),p in positions(self.db,'2025-01-03').items() if a=='a'),120)
    def test_F2_callback_poll_duplicate_conflict_and_other_account(self):
        self.base();policy(self.db,'a','2025-01-02',baseline_confirmed=True)
        for _ in range(3):
            for q,n in ((7,'one'),(13,'two')):
                ingest_fill(self.db,'a',self.fill(n,q),'callback');ingest_fill(self.db,'a',self.fill(n,q),'polling')
        self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],2)
        with self.assertRaises(LedgerError):ingest_fill(self.db,'a',self.fill('one',7,price='51'))
        with self.assertRaises(LedgerError):ingest_fill(self.db,'a',self.fill(account_id='b'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM receiver_quarantine').fetchone()[0],2)
    def test_F3_market_cannot_create_personal_trade_and_poll_fallback(self):
        self.base();policy(self.db,'a','2025-01-02',baseline_confirmed=True)
        with self.assertRaises(LedgerError):ingest_fill(self.db,'a',self.fill(),channel='market')
        ingest_fill(self.db,'a',self.fill());ingest_fill(self.db,'a',self.fill())
        self.assertEqual(self.db.execute('SELECT count(*) FROM fills').fetchone()[0],1)
    def test_F4_daily_reference_is_close_minus_change(self):
        self.feed(market(DAY,102,open='100',high='104',low='97',change='3'))
        r=json.loads(self.db.execute("SELECT payload FROM analytical_inputs WHERE kind='market_daily'").fetchone()[0])
        self.assertEqual(r['reference_price'],'99');self.assertAlmostEqual(float(r['change_ratio'])*100,3.030303,places=5)
        with self.assertRaises(LedgerError):self.feed(dict(market(DAY,102),day='2024-12-31'))
    def engine(self,holdings=None,**kw):
        e=PortfolioEngine(self.db,'all',holdings or {'SIM':'1'},**kw);e.market_connected=True;return e
    def quote(self,e,n,price,when='09:00:00',symbol='SIM'):
        return e.accept({'kind':'quote','event_id':str(n),'symbol':symbol,'price':str(price),'exchange_at':at('2025-01-02',when)})
    def test_K1_all_events_same_second_extremes(self):
        e=self.engine(cash='0',previous_close='1000')
        for n,p in enumerate((1000,1080,960,1010)):self.quote(e,n,p,'09:00:00.'+str(n)+'00000')
        e.advance(at('2025-01-02','09:01:00'));b=next(r for r in intraday(self.db,'all','2025-01-02') if r['series']=='total_value')
        self.assertEqual([b[k] for k in ('open','high','low','close')],['1000','1080','960','1010']);self.assertEqual(b['observations'],4)
        self.assertIsNotNone(e.publication(at('2025-01-02','09:01:00')));self.assertIsNone(e.publication(at('2025-01-02','09:01:00.100000')))
    def test_K2_not_sum_of_individual_highs(self):
        e=self.engine({'A':'1','B':'1'},prices={'A':'50','B':'50'},cash='0',previous_close='100')
        for n,s,p in ((1,'A',60),(2,'A',50),(3,'B',60)):self.quote(e,n,p,'09:00:0'+str(n),s)
        e.advance(at('2025-01-02','09:01:00'));self.assertEqual(next(r for r in intraday(self.db,'all','2025-01-02') if r['series']=='total_value')['high'],'110')
    def test_K3_deposit_then_buy_preserves_pnl_and_return(self):
        e=self.engine({'SIM':'0'},prices={'SIM':'10'},cash='1000',previous_close='1000')
        e.accept({'kind':'cash','event_id':'cash','amount':'200','external':True,'exchange_at':at('2025-01-02','09:00:00')})
        v=e.snapshot();self.assertEqual((v['total_value'],v['daily_pnl'],v['daily_return']),('1200','0','0'))
        e.accept({'kind':'fill','event_id':'buy','symbol':'SIM','quantity':'10','price':'10','side':'B','fee':'0','tax':'0','exchange_at':at('2025-01-02','09:00:10')})
        self.assertEqual(e.snapshot()['total_value'],'1200')
    def test_K4_carry_disconnect_and_closing_auction(self):
        e=self.engine(cash='0');self.quote(e,1,100);e.advance(at('2025-01-02','09:02:00'))
        e.market_connected=False;e.advance(at('2025-01-02','09:04:00'));bars=[r for r in intraday(self.db,'all','2025-01-02') if r['series']=='stock_value']
        self.assertEqual([r['quality'] for r in bars],['observed','carry','gap','gap'])
        self.assertEqual(minute_key(at('2025-01-02','13:30:00')),'2025-01-02T13:29:00+08:00')
    def test_K5_no_browser_required_whole_session_and_replay(self):
        e=self.engine(cash='0');start=date(2025,1,2)
        for minute in range(270):
            hour=9+minute//60;mi=minute%60;when='%02d:%02d:01'%(hour,mi);self.quote(e,minute,100+minute%9,when);e.advance(at('2025-01-02','%02d:%02d:59'%(hour,mi)))
        self.quote(e,'closing',105,'13:30:00');e.advance(at('2025-01-02','13:31:00'));e.advance(at('2025-01-02','13:31:00'))
        self.assertEqual(len([r for r in intraday(self.db,'all','2025-01-02') if r['series']=='stock_value']),270)
    def performance_base(self):
        self.calendar('2024-12-31','2025-01-15','2025-01-31','2025-02-28')
        def endpoint(day,value):return dict(record_id='end-'+day,kind='performance_endpoint',effective_at=at(day),value=value,official_close=True,quality='verified')
        self.feed(endpoint('2024-12-31','100'),endpoint('2025-01-31','210'),dict(record_id='flow',kind='flow_valuation',effective_at=at('2025-01-15','10:00:00'),before='110',after='200',flow='90'))
        for day,value in (('2024-12-31','100'),('2025-01-31','112')):self.feed(dict(record_id='index-'+day,kind='benchmark_daily',effective_at=at(day),benchmark='TAIEX_TR',basis='total_return',value=value,source='synthetic-index'))
    def test_M1_twr_cash_flow_and_excess_percentage_points(self):
        self.performance_base();r=monthly(self.db,as_of='2025-02-01')['months'][-1]
        self.assertEqual((D(r['pnl']),D(r['twr']),D(r['excess_pp'])),(D(20),D('.155'),D('3.5')))
    def test_M2_geometric_and_dividend_total_return(self):
        self.assertEqual(geometric(['.1','-.1']),D('-.01'));self.assertEqual((D(98)+D(2))/100-1,0)
        self.assertEqual(max_drawdown(['100','110','99']),D('-.1'))
    def test_M3_partial_missing_flows_and_ties_denominator(self):
        self.performance_base();self.feed(dict(record_id='end-feb',kind='performance_endpoint',effective_at=at('2025-02-28'),value='210',official_close=True,quality='verified'),dict(record_id='index-feb',kind='benchmark_daily',effective_at=at('2025-02-28'),benchmark='TAIEX_TR',basis='total_return',value='112',source='synthetic-index'))
        r=monthly(self.db,as_of='2025-03-01');self.assertEqual((r['win_rate'],r['ties'],r['complete_months']),('0.5',1,2))
        self.feed(dict(record_id='unknown-flow',kind='cash',effective_at=at('2025-01-16','10:00:00'),category='deposit',amount='10'))
        self.assertIsNone(monthly(self.db,as_of='2025-03-01')['months'][0]['twr'])
    def test_M4_recompute_retains_history_and_benchmark(self):
        self.performance_base();monthly(self.db,as_of='2025-02-01',persist=True);self.db.commit()
        self.feed(dict(record_id='corrected-end',supersedes='end-2025-01-31',kind='performance_endpoint',effective_at=at('2025-01-31'),value='212',official_close=True,quality='verified'))
        first=monthly(self.db,as_of='2025-02-01',persist=True);self.db.commit();second=monthly(self.db,as_of='2025-02-01',persist=True);self.db.commit()
        self.assertEqual(first,second);self.assertEqual(self.db.execute('SELECT count(*) FROM performance_monthly').fetchone()[0],2)
        self.assertEqual(first['months'][-1]['benchmarks']['TAIEX_TR']['return'],'0.12')
