"""F11-F14 offline acceptance. Synthetic documents and accounts only."""
import json,os,sqlite3,tempfile,unittest
from pathlib import Path
from decimal import Decimal
from ctbc_fixture import statement
from adapters.finance.ctbc_trust import parse,digest,economic
from treasury.ctbc_import import load,envelope,plan,stage,summaries
from treasury.ctbc_report import source_status
from treasury.fin_core import prepare,approve,facts
from treasury.fin_migrate import migrate
from treasury.fin_report import scoped
from treasury.model import apply_batch
from treasury.paths import Paths
from treasury.storage import initialize,connect
from treasury.sync_core import LedgerError

class ParserTests(unittest.TestCase):
    def parsed(self,text=None):return parse(text if text is not None else statement(),dict(filename='synthetic.csv',source_id='synthetic'))
    def test_F11_three_encodings(self):
        for codec in ('cp950','utf-8','utf-8-sig'):
            p=self.parsed(statement(withdrawal=True).encode(codec));self.assertEqual(p['errors'],[]);self.assertEqual(len(p['candidates']),6)
    def test_F11_strict_bad_encoding_and_nul(self):
        self.assertTrue(self.parsed(b'\xff\xff')['errors']);self.assertTrue(self.parsed(statement()+'\x00')['errors'])
    def test_F11_thousands_precision_and_source_cost(self):
        p=self.parsed(statement(amount='1,003',contribution='1,100'))
        self.assertFalse(p['errors']);r=p['candidates'][1];self.assertEqual(r['amount'],'1003');self.assertEqual(r['price'],'40.1234');self.assertNotEqual(r['price_check_difference'],'0');self.assertEqual(r['start'],'2030-01-05');self.assertEqual(r['end'],'2030-01-08');self.assertEqual(len(r['lines']),2)
    def test_F11_optional_sections_and_zero_no_cash(self):
        p=self.parsed(statement(zero=False));self.assertEqual(len(p['candidates']),3);self.assertFalse(p['errors'])
        z=self.parsed()['candidates'][-1];self.assertTrue(z['all_zero']);self.assertEqual(summaries([z])['balances'][0]['cash_change'],'0')
    def test_F11_headers_totals_orphans_unknown(self):
        cases=[statement().replace('購入單價','未知價格'),statement().replace('合計,SYNTH-TRUST,2006','合計,SYNTH-TRUST,2007'),statement().replace('2030-01-08,公提,,,,,',''),statement()+'未知章節\n']
        for text in cases:
            errors=self.parsed(text)['errors'];self.assertTrue(errors);self.assertTrue(all(e['line'] and e['file']=='synthetic.csv' for e in errors))
    def test_F11_withdrawal_subtotal_continuation(self):
        p=self.parsed(statement(withdrawal=True));self.assertFalse(p['errors']);self.assertEqual(len([r for r in p['candidates'] if r['section']=='withdrawal']),2)
        self.assertTrue(self.parsed(statement(withdrawal=True).replace(',,,0,-4,',',,,0,-5,'))['errors'])
    def test_F13_zero_sale_positive_price_fee_once_accounts_opaque(self):
        p=self.parsed(statement(withdrawal=True));s=summaries(p['candidates']);self.assertEqual(s['totals']['sold'],'0');self.assertEqual(s['totals']['withdrawn'],'14');self.assertEqual(s['totals']['fees'],'4')
        self.assertNotIn('SYNTH-DEST',json.dumps(p));self.assertNotIn('SYNTH-BANK',json.dumps(p));self.assertIsNone(s['balances'][0]['calculated_cash'])
    def test_F14_opening_and_cash_carry(self):
        rows=self.parsed()['candidates']+self.parsed(statement('2030-02'))['candidates'];s=summaries(rows,{'TWD':dict(date='2029-12-31',cash='10',quantity='0',verified=True,history_complete=True)})
        self.assertEqual(s['balances'][0]['calculated_cash'],'398');self.assertEqual(s['balances'][0]['calculated_quantity'],'100');self.assertFalse(s['balances'][0]['balance_verified'])
        s=summaries(rows,{'TWD':dict(date='2030-01-31',cash='10',quantity='50',verified=True,history_complete=True)})
        self.assertEqual(s['balances'][0]['calculated_cash'],'204');self.assertEqual(s['balances'][0]['calculated_quantity'],'100')
    def test_F14_opening_crosses_interval_and_negative_cash(self):
        rows=self.parsed()['candidates'];s=summaries(rows,{'TWD':dict(date='2030-01-06',cash='10',verified=True)})
        self.assertTrue(s['balances'][0]['opening_crosses_interval']);self.assertIsNone(s['balances'][0]['calculated_cash'])
        rows=[r for r in rows if r['section']=='purchase'];s=summaries(rows,{'TWD':dict(date='2029-12-31',cash='0',verified=True)})
        self.assertTrue(s['balances'][0]['negative_cash'])
    def test_currencies_never_summed(self):
        a=self.parsed()['candidates'];b=[dict(r,currency='USD') for r in a];s=summaries(a+b);self.assertIsNone(s['totals']);self.assertEqual(set(s['by_currency']),{'TWD','USD'})

class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')});initialize(self.paths);self.db=connect(self.paths.db)
        apply_batch(self.db,[dict(entity='party',party_id='owner',name='合成人'),dict(entity='party',party_id='other',name='另一人')],True);migrate(self.db,self.paths.backups/'before.sqlite3')
        self.post([dict(kind='account',event_id='trust-account',owner_id='owner',account_id='trust',date='2029-01-01',currency='TWD',ownership='self',account_type='trust',alias='合成信託')])
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def post(self,records):
        p=prepare(self.db,records);return approve(self.db,p['batch_id'],p['content_hash'])
    def inputs(self,texts=None,**options):
        envs=[]
        for i,t in enumerate(texts or [statement()]):
            p=self.root/('input'+str(i)+'.csv');p.write_bytes(t.encode('cp950'));envs.append(envelope(p,'synthetic-source',**options))
        return load(envs,'trust')
    def stage(self,data,**kw):return stage(self.db,self.paths,data,'owner','trust',**kw)
    def commit(self,data,**kw):
        p=self.stage(data,**kw);self.assertTrue(p['can_prepare'],p.get('pending'));a=p['approval'];approve(self.db,a['batch_id'],a['content_hash']);return p
    def test_separate_market_value_and_resignation_scenario(self):
        from treasury.finance import record
        from treasury.trust_market import mark,requested_symbols
        from treasury.portfolio import build_report
        from treasury.workflows import enrich
        apply_batch(self.db,[dict(entity='instrument',instrument_id='synthetic-trust-stock',name='合成信託股',asset_class='listed_stock',currency='TWD',unit='股',symbol='SYNTH')],True)
        self.commit(self.inputs([statement(withdrawal=True)]))
        with self.db:record(self.db,dict(kind='settings',record_id='mapping',effective_date='2030-01-01',trust_market_symbols={'trust':{'SYNTH-TRUST':'synthetic-trust-stock'}}),True)
        before=build_report(self.db,'2030-02-01',scope='all');report=enrich(self.db,before)
        self.assertEqual(requested_symbols(self.db,'2030-02-01'),{'SYNTH'})
        market=dict(status='ok',quotes={'SYNTH':dict(price='17.5',price_day='2030-02-01',price_at='2030-02-01T10:00:00+08:00')})
        mark(report,market);source=report['analytics']['personal_finance']['owners'][0]['ctbc_trust'][0];p=source['market_positions'][0]
        self.assertEqual(p['company_quantity'],'18');self.assertEqual(p['self_quantity'],'18')
        self.assertEqual(p['total_value'],'630.0');self.assertEqual(p['resignation_scenario'],'315.0')
        self.assertIsNone(p['actual_resignation_loss']);self.assertFalse(p['balance_verified']);self.assertEqual(source['approval_required'],0)
        self.assertEqual(report['totals']['priced_assets'],'0');self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        market['quotes']['SYNTH']['price_day']='2030-02-02';mark(report,market);self.assertIsNone(p['total_value'])
        market['quotes']={};mark(report,market);self.assertIsNone(p['resignation_scenario'])
        self.assertEqual(scoped(self.db,'other','2030-02-01')['owners'][0]['ctbc_trust'],[])

    def test_combined_cost_cash_and_history_do_not_book_positions(self):
        self.commit(self.inputs([statement(withdrawal=True)]))
        before=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        source=source_status(self.db,'owner','2030-02-01')[0]
        p=source['market_positions'][0]
        self.assertEqual(p['quantity'],'36');self.assertEqual(p['purchase_costs'],{'personal':'1003','account':'2006'})
        self.assertEqual(p['transferred_or_sold_quantity'],'14')
        self.assertEqual(source['summary']['balances'][0]['cash_change'],'194')
        self.assertEqual(source['summary']['balances'][0]['unassigned_fees'],'4')
        purchases=[r for r in source['combined_timeline'] if r['type']=='purchase']
        transfers=[r for r in source['combined_timeline'] if r['type']=='transfer']
        self.assertEqual(len(purchases),1);self.assertEqual(purchases[0]['amount'],'2006');self.assertEqual(purchases[0]['quantity'],'50')
        self.assertIsNone(purchases[0]['fee']);self.assertNotIn('fund',purchases[0])
        self.assertEqual(len(transfers),1);self.assertEqual(transfers[0]['quantity'],'14');self.assertEqual(transfers[0]['fee'],'4')
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],before)
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        self.assertEqual(source_status(self.db,'other','2030-02-01'),[])
        self.assertEqual(source_status(self.db,'owner','2030-01-01'),[])

    def test_F12_five_quarters_reordered_renamed_repeated(self):
        periods=['2029-01','2029-04','2029-07','2029-10','2030-01'];data=self.inputs([statement(p) for p in reversed(periods)])
        p=self.commit(data);self.assertEqual(p['new'],20)
        for _ in range(5):
            data=list(reversed(data));p=self.commit(data);self.assertEqual(p['new'],0);self.assertEqual(p['duplicates'],20)
        self.assertEqual(len([r for r in facts(self.db) if r['kind']=='ctbc_observation']),20)
        p=self.root/'renamed.csv';p.write_bytes(data[0]['raw']);self.assertEqual(self.commit(load([envelope(p,'synthetic-source')],'trust'))['new'],0)
    def test_F12_overlap_month_quarter_and_evidence_lines(self):
        self.commit(self.inputs());data=self.inputs([statement(),statement().replace('\r\n','\r\n\r\n')]);p=self.commit(data);self.assertEqual(p['new'],0)
        self.assertGreater(self.db.execute('SELECT count(*) FROM fin_evidence').fetchone()[0],4)
    def test_F12_occurrence_multiplicity_and_conflict(self):
        p=self.commit(self.inputs([statement(repeats=2)]));self.assertEqual(p['new'],6)
        p=self.stage(self.inputs([statement()]));self.assertFalse(p['can_prepare']);self.assertNotIn('approval',p)
    def test_F12_changed_price_and_crossfile_count_block_whole_batch(self):
        before=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        for texts in ([statement(),statement(price='40.5')],[statement(),statement(repeats=2)]):
            p=self.stage(self.inputs(texts));self.assertFalse(p['can_prepare']);self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],before)
    def test_F12_existing_same_key_changed_content_blocks(self):
        self.commit(self.inputs());p=self.stage(self.inputs([statement(price='40.5')]))
        self.assertFalse(p['can_prepare']);self.assertTrue(any(e['reason']=='existing_count_or_content_conflict' for e in p['errors']))
    def test_F14_history_no_stock_or_cash_entries_and_privacy(self):
        self.commit(self.inputs([statement(withdrawal=True)]));self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0);self.assertEqual(self.db.execute('SELECT count(*) FROM fin_entries').fetchone()[0],0)
        v=scoped(self.db,'owner','2030-03-31');self.assertNotIn('SYNTH-DEST',json.dumps(v));self.assertNotIn('ctbc-source:',json.dumps(scoped(self.db,'other','2030-03-31')))
        s=source_status(self.db,'owner','2030-05-01')[0];self.assertEqual(s['status'],'待補檔');self.assertIsNone(s['verified_through']);self.assertEqual(s['last_transaction'],'2030-01-09');self.assertEqual(s['unmatched_transfers'],2)
    def test_F14_verified_coverage_not_inferred_from_filename(self):
        self.commit(self.inputs(query_start='2030-01-01',query_end='2030-03-31'),mapping={'coverage_confirmed':True,'cadence':'quarterly'})
        s=source_status(self.db,'owner','2030-04-02')[0];self.assertEqual(s['verified_through'],'2030-03-31');self.assertEqual(s['suggested']['start'],'2030-04-01');self.assertEqual(s['suggested']['end'],'2030-06-30')
        with self.assertRaises(LedgerError):self.inputs(query_start='2030-01-01',query_end='2030-04-01')
    def test_F14_cutover_overlap_prevents_posting(self):
        p=self.stage(self.inputs(),mode='after_cutover',cutover='2030-01-06');self.assertFalse(p['can_prepare']);self.assertTrue(any(x['reason']=='date_range_crosses_opening_cutover' for x in p['pending']))
    def test_F14_salary_first_trust_later_clears_once(self):
        self.post([dict(kind='account',event_id='bank-account',owner_id='owner',account_id='bank',date='2030-01-01',currency='TWD',ownership='self'),dict(kind='payroll',event_id='pay',owner_id='owner',account_id='bank',date='2030-01-01',currency='TWD',payroll_id='jan',employer='synthetic-company',gross='5100',net='4000',self_contribution='1100',deductions=[])])
        apply_batch(self.db,[dict(entity='instrument',instrument_id='synth',name='合成股票',symbol='SYNTH',asset_class='listed_stock',currency='TWD',unit='股')],True)
        mapping=dict(company_rights='vested',overlap_checked=True,payroll_links={'2030-01':[dict(payroll_id='jan',amount='1100')]},symbols={'SYNTH-TRUST':dict(instrument_id='synth',symbol='SYNTH')},opening={'TWD':dict(date='2029-12-31',cash='0',quantity='0',history_complete=True,verified=True)})
        p=self.commit(self.inputs(),mode='after_cutover',cutover='2029-12-31',mapping=mapping);self.assertEqual(p['position_actions'],2)
        self.commit(self.inputs(),mode='after_cutover',cutover='2029-12-31',mapping=mapping)
        amount=sum((Decimal(r[0]) for r in self.db.execute("SELECT amount FROM fin_entries WHERE category='trust_transit'")),Decimal(0));self.assertEqual(amount,0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],2)
        self.assertTrue(all(x[0] is None for x in self.db.execute('SELECT acquired_on FROM lots')))
    def test_F13_two_legs_one_existing_incoming_no_stock_change(self):
        self.post([dict(kind='account',event_id='broker-account',owner_id='owner',account_id='broker',date='2029-01-01',currency='TWD',ownership='self',account_type='broker')])
        apply_batch(self.db,[dict(entity='instrument',instrument_id='synth',name='合成股票',symbol='SYNTH',asset_class='listed_stock',currency='TWD',unit='股'),dict(entity='lot',lot_id='incoming-lot',instrument_id='synth',acquired_on='2028-02-01',original_quantity='14',original_cost='560'),dict(entity='event',event_id='incoming',kind='acquire',account_id='broker',instrument_id='synth',lot_id='incoming-lot',effective_date='2030-01-10',quantity='14',amount='560',currency='TWD')],True)
        data=self.inputs([statement(withdrawal=True)]);key=next(r['securities_key'] for r in data[0]['parsed']['candidates'] if r['section']=='withdrawal');mapping={'transfer_links':{key:dict(incoming_event_id='incoming',account_id='broker',symbol='SYNTH')}}
        before=[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')];self.commit(data,mapping=mapping);self.commit(data,mapping=mapping)
        self.assertEqual(before,[tuple(r) for r in self.db.execute('SELECT * FROM asset_events')]);self.assertEqual(len([r for r in facts(self.db) if r['kind']=='ctbc_transfer_match']),1)
        s=source_status(self.db,'owner','2030-02-01')[0];self.assertEqual(s['unmatched_transfers'],0);self.assertEqual(s['summary']['totals']['fees'],'4')
    def test_history_pending_and_quarterly_cadence(self):
        self.commit(self.inputs([statement(withdrawal=True)]),mapping={'cadence':'quarterly'})
        r=source_status(self.db,'owner','2030-05-01')[0]
        self.assertTrue(r['history_only']);self.assertEqual(r['cadence'],'quarterly');self.assertEqual(r['observation_count'],6);self.assertEqual(r['file_count'],1)
        self.assertEqual(len(r['pending_reviews']),6);self.assertIsNone(r['verified_through'])
        self.assertEqual(r['summary']['balances'][0]['calculated_quantity'],None)
        self.assertEqual(len(facts(self.db)),8)
    def test_source_alias_change_does_not_duplicate_account_transactions(self):
        data=self.inputs();self.commit(data);e=dict(data[0]['envelope'],source_id='another-downloader')
        p=self.commit(load([e],'trust'));self.assertEqual(p['new'],0)
    def test_query_metadata_can_be_added_without_reposting(self):
        self.commit(self.inputs());data=self.inputs(query_start='2030-01-01',query_end='2030-01-31')
        p=self.commit(data,mapping={'coverage_confirmed':True});self.assertEqual(p['new'],0)
        self.assertEqual(source_status(self.db,'owner','2030-02-01')[0]['verified_through'],'2030-01-31')
    def test_invalid_encoding_batch_reports_error(self):
        p=self.root/'broken.csv';p.write_bytes(b'\xff\xff');data=load([envelope(p,'synthetic-source')],'trust')
        result=self.stage(data);self.assertFalse(result['can_prepare']);self.assertEqual(result['errors'][0]['reason'],'invalid_encoding')
    def test_explicit_external_fee_does_not_reduce_trust_cash(self):
        data=self.inputs([statement(withdrawal=True)]);r=plan(None,data,'owner','trust',mapping={'fee_source':'external','opening':{'TWD':dict(date='2029-12-31',cash='10',verified=True)}})
        self.assertEqual(r['summary']['balances'][0]['calculated_cash'],'204');self.assertEqual(r['summary']['totals']['fees'],'4')
    def test_backup_restore_and_hash_rejection(self):
        p=self.stage(self.inputs())['approval']
        with self.assertRaises(LedgerError):approve(self.db,p['batch_id'],'bad')
        self.assertFalse(any(r['kind']=='ctbc_observation' for r in facts(self.db)))
        approve(self.db,p['batch_id'],p['content_hash']);other=sqlite3.connect(':memory:');other.row_factory=sqlite3.Row;self.db.backup(other)
        self.assertEqual(source_status(self.db,'owner','2030-02-01'),source_status(other,'owner','2030-02-01'));self.assertEqual(other.execute('PRAGMA integrity_check').fetchone()[0],'ok');other.close()
        for p in self.paths.documents.rglob('*.csv'):self.assertEqual(p.stat().st_mode & 0o777,0o600)

if __name__=='__main__':unittest.main()
