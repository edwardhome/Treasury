import json,os,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from treasury.paths import Paths,SOURCE_ROOT
from treasury.storage import initialize,open_store
from treasury.model import apply_batch,positions,ownership,correct
from treasury.portfolio import build_report
from treasury.report import publish
from treasury.recovery import backup,restore,attach,migrate_v2
from treasury.sync_core import LedgerError

D='2025-01-01';END='2025-12-31'
def setup_records(qty='800',cost='4000',kind='unlisted_equity',currency='TWD',symbol=None):
    return [dict(entity='party',party_id='alice',name='合成甲'),dict(entity='party',party_id='bob',name='PRIVATE_BOB_SENTINEL'),
            dict(entity='account',account_id='a',alias='自管甲',registrant_id='bob'),dict(entity='account',account_id='b',alias='自管乙'),
            dict(entity='instrument',instrument_id='i',name='合成資產',asset_class=kind,currency=currency,unit='單位',symbol=symbol,share_class='ordinary'),
            dict(entity='lot',lot_id='lot',instrument_id='i',original_quantity=qty,original_cost=cost,acquired_on=D),
            dict(entity='event',event_id='open',account_id='a',instrument_id='i',lot_id='lot',kind='acquire',effective_date=D,quantity=qty,amount=cost)]
def event(eid,kind,qty=None,amount=None,**kw):
    return dict(entity='event',event_id=eid,account_id='a',instrument_id='i',lot_id='lot',kind=kind,effective_date='2025-02-01',quantity=qty,amount=amount,**kw)
def allocation(qty='60',owner='alice',identifier='allocation',effective=D):return dict(entity='allocation',allocation_id=identifier,lot_id='lot',owner_id=owner,quantity=qty,effective_date=effective)
def quote(qid='quote',price='9',verified=False,adopted=False,**kw):
    out=dict(entity='valuation',valuation_id=qid,instrument_id='i',effective_date='2025-02-01',price=price,currency='TWD',method='reference',verification='verified' if verified else 'scenario',comparable=verified,adopted=adopted,share_class='ordinary');out.update(kw);return out

class V03Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.old_umask=os.umask(0o077)
        self.env={'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')}
        self.paths=Paths(str(self.root/'a'),self.env);initialize(self.paths);self.db=open_store(self.paths)
    def tearDown(self):self.db.close();self.temp.cleanup();os.umask(self.old_umask)
    def add(self,records):return apply_batch(self.db,records,True)
    def report(self,**kw):return build_report(self.db,END,**({'scope':'all'} if not kw else kw))
    def test_external_key_retry_and_conflict(self):
        records=setup_records();records[-1]['external_id']='stable-external';self.add(records)
        retry=dict(records[-1],event_id='new-local-id');self.assertEqual(self.add([retry])['duplicate'],1)
        with self.assertRaises(LedgerError):self.add([dict(retry,amount='4001')])
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM event_conflicts').fetchone()[0],1)
    def test_cash_kinds_cannot_create_non_cash_units(self):
        self.add(setup_records())
        with self.assertRaises(LedgerError):self.add([event('invalid-deposit','cash_deposit','1','1')])
    def test_cash_zero_opening_and_credit(self):
        records=setup_records('0','0',kind='cash');records[-1]['kind']='opening';self.add(records)
        self.add([event('deposit','cash_deposit','100','100')])
        self.assertEqual(self.report()['assets'][0]['reference_value'],'100')
        self.assertEqual(self.report()['assets'][0]['cost'],'100')
    def test_adjustment_preserves_remaining_cost(self):
        self.add(setup_records('100','500'))
        self.add([event('sale','sell','20','150',net_confirmed=True)])
        self.add([dict(event('split','adjustment','80'),effective_date='2025-03-01')])
        asset=self.report()['assets'][0]
        self.assertEqual((asset['quantity'],asset['cost'],asset['realized_pnl']),('160','400','50'))
    def test_second_acquisition_cannot_exceed_declared_lot(self):
        self.add(setup_records())
        with self.assertRaises(LedgerError):self.add([event('duplicate-buy','acquire','800','4000')])
    def test_history_complete_still_requires_fees(self):
        records=setup_records();records[-2]['history_complete']=True;self.add(records);self.add([allocation('800')])
        self.assertIsNone(self.report()['totals']['cumulative_pnl'])
    def test_full_sale_closes_quantity_cost_and_unrealized(self):
        self.add(setup_records('5000','100000'))
        self.add([event('close-sale','sell','5000','97500',net_confirmed=True)])
        asset=self.report()['assets'][0]
        self.assertEqual((asset['quantity'],asset['cost'],asset['unrealized_change'],asset['realized_pnl']),('0','0','0','-2500'))
    def test_user_reference_quote_keeps_source_and_new_versions(self):
        self.add(setup_records('100','500',kind='listed_stock'))
        manual=quote('manual-reference','7',verified=True,adopted=True,method='market',verification='user_supplied')
        self.add([manual]);r=self.report();a=r['assets'][0]
        self.assertEqual((a['reference_price'],a['average_cost'],a['reference_value']),('7','5','700'))
        self.assertEqual(a['valuation_method'],'手動參考價（待核對）');self.assertEqual(a['liquidatable_value'],'0')
        self.add([quote('later-price','8',verified=True,adopted=True,method='market',effective_date='2025-03-01')])
        self.assertEqual(self.report()['assets'][0]['reference_price'],'8')
        self.assertEqual(self.db.execute('SELECT price FROM valuations WHERE valuation_id=?',('manual-reference',)).fetchone()[0],'7')
    def test_manual_quote_cannot_adopt_unverified_unlisted_price(self):
        self.add(setup_records())
        with self.assertRaises(LedgerError):self.add([quote(verified=True,adopted=True,method='market',verification='user_supplied')])
    def test_P01_independent_init_no_overwrite(self):
        second=Paths(str(self.root/'b'),self.env);initialize(second);other=open_store(second)
        try:
            self.add(setup_records());self.assertEqual(other.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
            with self.assertRaises(LedgerError):initialize(self.paths)
            self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],1)
        finally:other.close()
    def test_P01_missing_db_never_created(self):
        p=Paths(str(self.root/'missing'),self.env)
        with self.assertRaises(LedgerError):open_store(p)
        self.assertFalse(p.data.exists())
    def test_P01_relative_and_source_symlink_rejected(self):
        with self.assertRaises(LedgerError):Paths('relative',self.env)
        with self.assertRaises(LedgerError):Paths(str(SOURCE_ROOT/'private'),self.env)
        link=self.root/'link';link.symlink_to(SOURCE_ROOT,target_is_directory=True)
        with self.assertRaises(LedgerError):Paths(str(link/'private'),self.env)
    def test_P01_wrong_permissions_fail(self):
        self.paths.db.chmod(0o644)
        with self.assertRaises(LedgerError):self.paths.check()
        self.paths.db.chmod(0o600)
    def test_P02_preview_duplicate_conflict(self):
        before=self.db.total_changes
        r=apply_batch(self.db,setup_records(),False);self.assertFalse(r['committed']);self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        self.add(setup_records());r=self.add(setup_records());self.assertEqual(r['new'],0)
        conflict=dict(setup_records()[-1],amount='4001')
        with self.assertRaises(LedgerError):self.add([conflict])
        self.assertEqual(self.db.execute('SELECT amount FROM asset_events').fetchone()[0],'4000')
        self.assertEqual(self.db.execute('SELECT count(*) FROM event_conflicts').fetchone()[0],1)
    def test_P03_unlisted_scenario_then_adopt(self):
        self.add(setup_records());self.add([quote()]);r=self.report()['assets'][0]
        self.assertEqual((r['cost'],r['reference_value'],r['valuation_method']),('4000','4000','成本暫列'))
        self.add([quote('approved',verified=True,adopted=True)]);r=self.report()['assets'][0]
        self.assertEqual((r['reference_value'],r['unrealized_change'],r['realized_pnl'],r['liquidatable_value']),('7200','3200','0','0'))
    def test_valuation_wrong_rights_and_future_not_applied(self):
        self.add(setup_records())
        with self.assertRaises(LedgerError):self.add([quote(verified=True,adopted=True,share_class='preferred')])
        self.add([quote('future',verified=True,adopted=True,effective_date='2030-01-01')])
        self.assertEqual(self.report()['assets'][0]['reference_value'],'4000')
    def test_P04_ownership_never_inferred(self):
        self.add(setup_records('100','500'))
        self.assertEqual(self.report(owner='bob')['assets'],[])
        self.add([allocation()]);a=self.report(owner='alice');u=self.report(scope='unassigned')
        self.assertEqual(a['assets'][0]['quantity'],'60.0');self.assertEqual(u['assets'][0]['quantity'],'40.0')
        with self.assertRaises(LedgerError):self.add([allocation('41','bob','bob-over')])
    def test_P04_full_transfer_preserves_lot_cost_date(self):
        self.add(setup_records('100','500'));self.add([allocation()])
        out=event('out','transfer_out','100',transfer_id='transfer-one');incoming=dict(event('in','transfer_in','100',transfer_id='transfer-one'),account_id='b')
        self.add([out]);self.assertEqual(self.report()['in_transit'][0]['status'],'在途待核')
        self.assertEqual(sum(float(i['quantity']) for i in self.report()['assets']),100)
        self.add([incoming]);r=self.report();self.assertEqual(sum(float(i['quantity']) for i in r['assets']),100)
        self.assertEqual(sum(float(i['cost']) for i in r['assets']),500)
        self.assertTrue(all(i['acquired_on']==D for i in r['assets']))
        self.assertTrue(all(i['realized_pnl']=='0' for i in r['assets']))
        self.assertEqual(sum(float(i['quantity']) for i in self.report(owner='alice')['assets']),60)
    def test_partial_balanced_transfer(self):
        self.add(setup_records('100','500'))
        self.add([event('o','transfer_out','25',transfer_id='t'),dict(event('i','transfer_in','25',transfer_id='t'),account_id='b')])
        self.assertEqual([p['quantity'] for p in positions(self.db,END).values()],[75,25])
    def test_P1_fund_fractional_nav_missing_fx(self):
        self.add(setup_records('12.5','90','fund','USD'))
        self.add([quote('nav','8',True,True,currency='USD',method='nav')]);r=self.report()
        self.assertEqual(r['assets'][0]['reference_value'],'100.0');self.assertIsNone(r['assets'][0]['converted_value']);self.assertEqual(r['totals']['priced_assets'],'0')
        self.assertEqual(r['totals']['excluded_asset_count'],1)
        self.add([dict(entity='fx',rate_id='usd-twd',base_currency='USD',quote_currency='TWD',rate='31.12345',effective_date='2025-01-01',verification='verified'),dict(entity='fx',rate_id='future-fx',base_currency='USD',quote_currency='TWD',rate='90',effective_date='2030-01-01',verification='verified')])
        self.assertEqual(self.report()['assets'][0]['converted_value'],'3112.345000')
    def test_scope_export_excludes_other_owner_and_assets(self):
        self.add(setup_records('100','500'));self.add([allocation(),allocation('40','bob','bob')])
        records=[dict(entity='instrument',instrument_id='secret',name='OTHER_ASSET_SENTINEL',asset_class='other',currency='TWD',unit='份'),dict(entity='lot',lot_id='secret-lot',instrument_id='secret',original_quantity='7',original_cost='77'),dict(entity='event',event_id='SECRET_EVENT_SENTINEL',account_id='b',instrument_id='secret',lot_id='secret-lot',kind='opening',effective_date=D,quantity='7',amount='77'),dict(entity='allocation',allocation_id='secret-owner',owner_id='bob',lot_id='secret-lot',quantity='7',effective_date=D)]
        self.add(records);path=publish(self.db,self.paths,END,owner='alice')
        for p in path.parent.iterdir():
            raw=p.read_text(encoding='utf-8-sig');self.assertNotIn('PRIVATE_BOB_SENTINEL',raw);self.assertNotIn('OTHER_ASSET_SENTINEL',raw);self.assertNotIn('SECRET_EVENT_SENTINEL',raw)
        data=json.loads(path.with_name('report.json').read_text());self.assertEqual(data['assets'][0]['quantity'],'60.0');self.assertEqual(data['assets'][0]['cost'],'300.0')
    def test_backup_restore_attachments_and_report_equal(self):
        self.add(setup_records());f=self.root/'attachment';f.write_text('SYNTHETIC_ATTACHMENT');f.chmod(0o600)
        attach(self.db,self.paths,'open',f,'doc',True)
        dest=self.paths.backups/'test';backup(self.db,self.paths,dest)
        restored=Paths(str(self.root/'restored'),self.env);restore(dest,restored);other=open_store(restored)
        try:self.assertEqual(build_report(self.db,END,scope='all'),build_report(other,END,scope='all'));self.assertEqual(other.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        finally:other.close()
        self.assertEqual(next(restored.documents.iterdir()).read_text(),'SYNTHETIC_ATTACHMENT')
    def test_attachment_traversal_rejected(self):
        with self.assertRaises(LedgerError):self.paths.document('../escape')
        link=self.paths.documents/'link';link.symlink_to(SOURCE_ROOT)
        with self.assertRaises(LedgerError):self.paths.document('link/README.md')
        link.unlink()
    def test_backup_tamper_blocks_restore(self):
        self.add(setup_records());dest=self.paths.backups/'test';backup(self.db,self.paths,dest)
        with (dest/'ledger.sqlite3').open('ab') as f:f.write(b'corrupt')
        target=Paths(str(self.root/'restore-fail'),self.env)
        with self.assertRaises(LedgerError):restore(dest,target)
        self.assertFalse(target.db.exists())
    def cash_setup(self):
        self.add([dict(entity='account',account_id='cash-account',alias='合成現金'),dict(entity='instrument',instrument_id='cash',name='合成台幣現金',asset_class='cash',currency='TWD',unit='TWD',liquidatable=True),dict(entity='lot',lot_id='cash-lot',instrument_id='cash',original_quantity='10000',original_cost='10000',acquired_on=D),dict(entity='event',event_id='cash-open',account_id='cash-account',instrument_id='cash',lot_id='cash-lot',kind='opening',effective_date=D,quantity='10000',amount='10000')])
    def test_linked_purchase_does_not_double_count_cash(self):
        self.cash_setup();records=setup_records();records[-1]['cash_account_id']='cash-account';self.add(records)
        r=self.report();self.assertEqual(r['totals']['priced_assets'],'10000');self.assertEqual(r['totals']['available_cash'],'6000')
    def test_planned_payment_settlement_count_once(self):
        self.cash_setup();records=setup_records();records[-1]['kind']='planned';records[-1]['amount']=None;self.add(records)
        self.assertEqual(self.report()['totals']['priced_assets'],'10000')
        self.add([event('paid','payment','800','4000',cash_account_id='cash-account')]);r=self.report();self.assertEqual(r['totals']['priced_assets'],'10000')
        pending=next(i for i in r['assets'] if i['lot_id']=='lot');self.assertEqual(pending['status'],'已付款待交割');self.assertEqual(pending['quantity'],'0')
        self.add([event('settle','acquire','800',None)]);r=self.report();self.assertEqual(r['totals']['priced_assets'],'10000');self.assertEqual(next(i for i in r['assets'] if i['lot_id']=='lot')['pending_quantity'],'0')
    def test_realized_unknown_fees_not_zero(self):
        self.add(setup_records('100','500'));self.add([event('sell','sell','20','150')]);r=self.report()['assets'][0]
        self.assertIsNone(r['realized_pnl']);self.assertIsNone(self.report()['totals']['cumulative_pnl']);self.assertEqual(r['quantity'],'80')
    def test_actual_income_principal_and_forecast_separate(self):
        self.add(setup_records('100','500'))
        self.add([event('dividend','dividend',None,'12.345'),event('interest','interest',None,'2.1'),event('forecast','estimated_income',None,'90'),event('principal','principal_return','10','50')])
        r=self.report();self.assertEqual(r['totals']['annual_income'],'14.445');self.assertEqual(r['totals']['principal_return'],'50');self.assertEqual(r['cashflow'][0]['estimated_income'],'90');self.assertEqual(r['assets'][0]['quantity'],'90')
    def test_correction_keeps_reversal_and_replacement(self):
        self.add(setup_records('100','500'));self.add([event('sale','sell','10','60',net_confirmed=True)])
        correct(self.db,'sale',event('sale-fixed','sell','20','120',net_confirmed=True),True)
        self.assertEqual(self.report()['assets'][0]['quantity'],'80');self.assertEqual(self.report()['assets'][0]['realized_pnl'],'20')
        self.assertEqual(self.db.execute("SELECT count(*) FROM asset_events WHERE kind='reversal'").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM asset_events WHERE event_id='sale'").fetchone()[0],1)
    def test_stale_and_locked_not_liquid(self):
        records=setup_records('100','500','fund');records[4]['liquidatable']=True;records[5]['locked_quantity']='20';self.add(records)
        self.add([quote('nav','8',True,True,method='nav',effective_date='2025-12-30')]);r=self.report()['assets'][0]
        self.assertEqual(r['liquidatable_value'],'640');self.assertEqual(r['locked_quantity'],'20')
        r=build_report(self.db,'2026-03-01',scope='all')['assets'][0];self.assertEqual(r['liquidatable_value'],'0');self.assertTrue(r['warnings'])
    def test_migration_keeps_legacy_and_quarantines_owner(self):
        from treasury.sync_core import open_db,ensure_account
        oldpath=self.root/'v2.sqlite';old=open_db(oldpath);ensure_account(old,'old','offline','合成舊帳')
        with old:old.execute("INSERT INTO ledger_events(event_id,account_id,day,symbol,kind,shares,total_cost,source,cutoff) VALUES('o','old','2025-01-01','0123','opening',30,'150','manual','end_of_day')")
        old.close();target=Paths(str(self.root/'migration'),self.env);result=migrate_v2(oldpath,target);self.assertTrue(result['quantity_cost_identical'])
        new=open_store(target)
        try:
            r=build_report(new,scope='all');self.assertEqual(r['assets'][0]['quantity'],'30');self.assertEqual(r['assets'][0]['cost'],'150');self.assertIsNone(r['assets'][0]['acquired_on']);self.assertEqual(new.execute('SELECT count(*) FROM allocations').fetchone()[0],0)
        finally:new.close()
    def test_atomic_report_failure_keeps_previous(self):
        self.add(setup_records());first=publish(self.db,self.paths,END,scope='all');old=first.resolve()
        with patch('treasury.report.os.replace',side_effect=OSError('synthetic')):
            with self.assertRaises(OSError):publish(self.db,self.paths,END,scope='all')
        self.assertEqual(first.resolve(),old)

if __name__=='__main__':unittest.main()
