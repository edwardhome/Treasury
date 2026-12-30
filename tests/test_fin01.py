"""Synthetic FIN/CARD contract acceptance. No real accounts, mail or payroll."""
import json,os,sqlite3,tempfile,unittest
from datetime import datetime,timedelta,timezone,date
from decimal import Decimal
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize,connect
from treasury.model import apply_batch
from treasury.fin_migrate import migrate,rollback,signature
from treasury.fin_core import prepare,approve,facts,revision
from treasury.fin_report import report,scoped
from treasury.fin_debt import schedule,current_principal,month,release_summary
from treasury.sync_core import LedgerError
from adapters.finance.registry import parse

class FINTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')});initialize(self.paths);self.db=connect(self.paths.db)
        apply_batch(self.db,[dict(entity='party',party_id='self',name='合成人'),dict(entity='party',party_id='other',name='另一人')],True)
        migrate(self.db,self.paths.backups/'base.sqlite3');self.n=0
        self.post(self.r('account',account_id='bank',alias='合成銀行',ownership='self'),self.r('account',account_id='trust',account_type='trust',alias='合成信託',ownership='self'))
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def r(self,kind,**kw):
        self.n+=1;r=dict(kind=kind,event_id='event-'+str(self.n),owner_id='self',date='2030-01-01',currency='TWD');r.update(kw);return r
    def post(self,*rows):
        p=prepare(self.db,list(rows));return approve(self.db,p['batch_id'],p['content_hash'])
    def view(self,on='2030-01-31'):return report(self.db,'self',on)
    def snap(self,value='10000',**kw):return self.r('deposit_snapshot',account_id='bank',balance=value,verified=True,available=None,**kw)
    def loan(self,**kw):
        c=dict(debt_id='loan',label='合成貸款',method='annuity',terms=84,next_installment=55,next_due='2030-01-31',maturity='2032-06-30',regular_payment='2400',basis='monthly');c.update(kw)
        self.post(self.r('debt_contract',**c),self.r('debt_balance',debt_id='loan',principal='70000',verified=True,next_installment=55),self.r('debt_rate',debt_id='loan',rate='0.03',verified=True,basis_date='observed'))
    def due(self,**kw):
        c=dict(debt_id='loan',due_id='due-55',installment=55,due_date='2030-01-31',principal='2225',interest='175',fees='0',total='2400');c.update(kw);return self.r('debt_due',**c)
    def test_F01_identity_cross_source_and_same_amount_distinct(self):
        first=self.r('bank_in',account_id='bank',amount='50',bank_id='TX1',evidence=[dict(source='synthetic',reference='mail-a',sha256='a'*64)])
        self.post(first)
        second=dict(first,event_id='copy',evidence=[dict(source='synthetic',reference='forward-a',sha256='b'*64)])
        for _ in range(5):self.post(second)
        self.assertEqual(self.db.execute("SELECT count(*) FROM fin_events WHERE kind='bank_in'").fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_event_evidence WHERE event_id=?',(first['event_id'],)).fetchone()[0],2)
        self.post(dict(first,event_id='distinct',bank_id='TX2'))
        self.assertEqual(self.db.execute("SELECT count(*) FROM fin_events WHERE kind='bank_in'").fetchone()[0],2)
        with self.assertRaises(LedgerError):self.post(dict(first,event_id='changed',amount='51'))
    def test_F01_ambiguous_no_id_requires_explicit_resolution(self):
        r=self.r('bank_in',account_id='bank',amount='77');self.post(r)
        another=dict(r,event_id='repeat')
        with self.assertRaisesRegex(LedgerError,'fin_ambiguous'):self.post(another)
        self.post(dict(another,duplicate_of=r['event_id']))
        self.post(dict(another,event_id='real-second',distinct_confirmed=True))
        self.assertEqual(self.db.execute("SELECT count(*) FROM fin_events WHERE kind='bank_in'").fetchone()[0],2)
    def test_F02_transfer_card_debit_settlement_no_holdings_added(self):
        self.post(self.r('account',account_id='bank2',ownership='self'),self.snap(),self.r('deposit_snapshot',account_id='bank2',balance='0',verified=True))
        self.post(self.r('transfer_out',account_id='bank',date='2030-01-31',amount='100',transfer_id='t'))
        self.assertEqual(self.view()['journal_balances']['TWD:transfer:t'],'100')
        self.post(self.r('transfer_in',account_id='bank2',date='2030-02-01',amount='100',transfer_id='t'))
        self.assertEqual(self.view('2030-02-02')['journal_balances']['TWD:transfer:t'],'0')
        self.post(self.r('card_charge',card_id='card',amount='30'),self.r('card_payment',account_id='bank',card_id='card',amount='30'),self.r('expense',account_id='bank',amount='20',category='food'))
        balances=self.view()['journal_balances'];self.assertEqual(balances['TWD:card:card'],'0');self.assertEqual(balances['TWD:expense:purchase'],'30')
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
    def test_F03_anchor_monthly_variance_unknown_available_owner(self):
        self.post(self.snap(),self.r('bank_in',account_id='bank',date='2030-01-03',amount='100',bank_id='a'))
        self.post(self.r('deposit_snapshot',account_id='bank',date='2030-01-31',balance='10200',verified=True))
        v=self.view()['deposits'][0];self.assertEqual(v['balance'],'10200');self.assertEqual(v['reconciliation_difference'],'100');self.assertIsNone(v['available'])
        self.post(self.r('account',account_id='other-bank',ownership='self',owner_id='other'))
        self.assertNotIn('other-bank',json.dumps(scoped(self.db,'self','2030-01-31')))
        self.assertIsNone(scoped(self.db,'unassigned','2030-01-31'))
    def test_F03_reserves_no_double_deduction(self):
        self.post(self.r('deposit_snapshot',account_id='bank',balance='900',available='800',verified=True))
        self.post(self.r('reserve',account_id='bank',reserve_id='one',due_date='2030-02-01',amount='100',availability_deducted=True),self.r('reserve',account_id='bank',reserve_id='two',due_date='2030-02-02',amount='50',availability_deducted=False))
        v=self.view()['deposits'][0];self.assertEqual(v['reserved'],'50');self.assertEqual(v['spendable'],'750')
    def payroll_rows(self):
        p=self.r('payroll',account_id='bank',employer='employer',payroll_id='pay',gross='100000',net='84000',self_contribution='6000',deductions=[dict(category='insurance',amount='4000'),dict(category='withholding',amount='6000')])
        a=self.r('salary_receipt',account_id='bank',amount='50000',bank_id='salary1');b=self.r('salary_receipt',account_id='bank',amount='34000',bank_id='salary2')
        return p,a,b
    def test_F04_salary_arrival_orders_partial_equivalent(self):
        p,a,b=self.payroll_rows();self.post(a,b);self.assertIsNone(self.view()['payroll'][0]['gross']);self.post(p)
        self.post(self.r('salary_match',payroll_id='pay',receipt_id=a['event_id'],employer='employer',amount='50000'),self.r('salary_match',payroll_id='pay',receipt_id=b['event_id'],employer='employer',amount='34000'))
        v=self.view();self.assertEqual(v['journal_balances']['TWD:unidentified_inflow'],'0');self.assertEqual(v['journal_balances']['TWD:salary_receivable:pay'],'0');self.assertEqual(v['journal_balances']['TWD:salary_income'],'-100000');self.assertEqual(v['journal_balances']['TWD:deposit'],'84000')
        with self.assertRaises(LedgerError):self.post(self.r('salary_match',payroll_id='pay',receipt_id=b['event_id'],employer='employer',amount='1'))
    def test_F04_payroll_first_same_final_balances(self):
        p,a,b=self.payroll_rows();self.post(p,a,b)
        self.post(self.r('salary_match',payroll_id='pay',receipt_id=a['event_id'],employer='employer',amount='50000'),self.r('salary_match',payroll_id='pay',receipt_id=b['event_id'],employer='employer',amount='34000'))
        v=self.view();self.assertEqual(v['journal_balances']['TWD:salary_income'],'-100000');self.assertEqual(v['journal_balances']['TWD:deposit'],'84000');self.assertEqual(v['payroll'][0]['status'],'已核對')
    def test_F05_trust_conditional_benefit_once_unlock_no_income(self):
        self.post(self.r('trust_entitlement',account_id='trust',entitlement_id='grant',rights='conditional',amount='500'))
        self.assertNotIn('TWD:employee_benefit',self.view()['journal_balances'])
        self.post(self.r('trust_entitlement',account_id='trust',entitlement_id='grant',rights='vested',amount='500'))
        self.post(self.r('trust_buy',account_id='trust',lot_id='trust-lot',symbol='SYNTH',quantity='40',amount='480',fees='2',trade_evidence='manual-confirmed',overlap_checked=True,acquired_on='2030-01-01',rights='vested'))
        self.post(self.r('trust_unlock',account_id='trust',lot_id='trust-lot',quantity='20'),self.r('trust_transfer_out',account_id='trust',lot_id='trust-lot',quantity='10',transfer_id='trust-x'))
        v=self.view();self.assertEqual(v['trust'][0]['quantity'],'40');self.assertEqual(v['trust'][0]['in_transit'],'10');self.assertEqual(v['journal_balances']['TWD:employee_benefit'],'-500')
        with self.assertRaises(LedgerError):self.post(self.r('trust_entitlement',account_id='trust',entitlement_id='grant',rights='vested',amount='500'))
    def test_F06_due_not_payment_55_partial_allocation(self):
        self.loan();self.post(self.due());self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-01-31'),Decimal('70000'))
        cash=self.r('bank_out',account_id='bank',date='2030-01-31',amount='1200');self.post(cash)
        self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-01-31'),Decimal('70000'))
        self.post(self.r('debt_allocate',debt_id='loan',date='2030-01-31',payment_id=cash['event_id'],amount='1200',allocations=[dict(due_id='due-55',principal='1025',interest='175',fees='0')]))
        self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-01-31'),Decimal('68975'))
        self.assertEqual(self.view()['journal_balances']['TWD:deposit'],'-1200')
        self.assertEqual(self.view()['debts'][0]['rows'][0]['remaining_due'],'1200')
    def test_F06_full55_snapshot_excludes_already_paid(self):
        self.loan();self.post(self.due());self.post(self.r('debt_payment',account_id='bank',debt_id='loan',date='2030-01-31',amount='2400',allocations=[dict(due_id='due-55',principal='2225',interest='175',fees='0')]))
        self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-01-31'),Decimal('67775'))
        self.post(self.r('debt_balance',debt_id='loan',date='2030-01-31',principal='67775',verified=True,next_installment=56))
        self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-02-01'),Decimal('67775'))
    def test_F07_leap_month_rate_and_prepayment_no_writes(self):
        self.assertEqual(month(date(2028,1,31),1),date(2028,2,29));self.assertEqual(month(date(2028,1,31),2),date(2028,3,31))
        self.loan();fs=facts(self.db,'self');before=signature(self.db)
        base=schedule(fs,'loan','2030-01-01');short=schedule(fs,'loan','2030-01-01',dict(prepayment='20000',prepayment_mode='shorten'));reduce=schedule(fs,'loan','2030-01-01',dict(prepayment='20000',prepayment_mode='reduce'));higher=schedule(fs,'loan','2030-01-01',dict(rate_delta='0.01'))
        self.assertLess(short['estimated_end'],base['estimated_end']);self.assertLess(Decimal(reduce['regular_payment']),Decimal(base['regular_payment']));self.assertGreater(Decimal(higher['rows'][0]['interest']),Decimal(base['rows'][0]['interest']))
        for s in [base,short,reduce,higher]:self.assertEqual(s['rows'][-1]['closing'],'0');self.assertTrue(all(Decimal(r['closing'])>=0 for r in s['rows'] if r['closing'] is not None))
        self.assertEqual(before,signature(self.db))
    def test_F07_variable_rate_actual_days_and_holidays(self):
        self.loan(basis='actual365',business_rule='following',holidays=['2030-01-31'])
        self.post(self.r('debt_rate',debt_id='loan',date='2030-01-15',rate='0.06',verified=True,basis_date='effective'))
        s=schedule(facts(self.db,'self'),'loan','2030-01-01');self.assertEqual(s['rows'][0]['date'],'2030-02-01');self.assertGreater(Decimal(s['rows'][0]['interest']),Decimal('200'))
    def test_F08_unknown_pledge_tail_interest_and_release(self):
        self.loan();self.post(self.r('debt_contract',debt_id='pledge',method='unknown'),self.r('debt_balance',debt_id='pledge',principal='500',verified=True))
        v=self.view();self.assertIsNone(v['debt_timeline']['overall_end']);self.assertEqual(v['debt_timeline']['unknown_count'],1)
        self.post(self.r('debt_balance',debt_id='loan',date='2030-01-31',principal='0',verified=True),self.due(principal='0',interest='5',total='5'))
        self.assertEqual(self.view()['debts'][0]['status'],'待結清')
        with self.assertRaises(LedgerError):self.post(self.r('debt_close',date='2030-01-31',debt_id='loan',settlement_evidence='yes',final_charges_verified=True))
        rs=release_summary([dict(debt_id='synthetic',currency='TWD',estimated_end='2032-05-31',actual_end=None,regular_payment='2000')],'2032-01-01')['releases'][0]
        self.assertEqual(rs['from_month'],'2032-06');self.assertEqual(rs['this_year'],'14000')
    def test_F09_stale_hash_atomic_failure_reversal_and_migration(self):
        r=self.r('bank_in',account_id='bank',amount='12',bank_id='x');p=prepare(self.db,[r]);self.post(self.r('bank_in',account_id='bank',amount='5',bank_id='y'))
        with self.assertRaises(LedgerError):approve(self.db,p['batch_id'],p['content_hash'])
        p=prepare(self.db,[r]);old=revision(self.db)
        with self.assertRaises(LedgerError):approve(self.db,p['batch_id'],'bad')
        self.assertEqual(revision(self.db),old);approve(self.db,p['batch_id'],p['content_hash'])
        self.post(self.r('bank_in',account_id='bank',amount='15',bank_id='corrected',replaces=r['event_id']))
        self.assertEqual(self.view()['journal_balances']['TWD:deposit'],'20')
        self.assertEqual(migrate(self.db,self.paths.backups/'unused')['changed'],False)
        restored=self.root/'restored.sqlite3';rollback(self.paths.backups/'base.sqlite3',restored)
        d=sqlite3.connect(str(restored));self.assertEqual(d.execute('PRAGMA user_version').fetchone()[0],5);self.assertEqual(d.execute('PRAGMA integrity_check').fetchone()[0],'ok');d.close()
        count=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        with self.assertRaises(LedgerError):self.post(self.r('bank_in',account_id='bank',amount='1',bank_id='good'),self.r('journal',lines=[dict(category='broken',amount='1')]))
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],count)
    def test_F09_expired_approval_no_write(self):
        clock=datetime.now(timezone.utc)-timedelta(days=2);p=prepare(self.db,[self.r('bank_in',account_id='bank',amount='4')],clock)
        with self.assertRaisesRegex(LedgerError,'fin_approval_stale'):approve(self.db,p['batch_id'],p['content_hash'])
    def test_F10_offline_parser_allowlist_and_pii_excluded(self):
        r=self.r('bank_in',account_id='bank',amount='4',bank_id='DO-NOT-EXPORT',evidence=[dict(source='synthetic',reference='PRIVATE-RAW-NOTIFICATION',sha256='c'*64)])
        parsed=parse(dict(format='json',source='manual'),json.dumps([r]),dict(format='json',patch='manual-v1'));self.post(*parsed['candidates'])
        self.assertNotIn('DO-NOT-EXPORT',json.dumps(self.view()));self.assertNotIn('PRIVATE-RAW',json.dumps(self.view()))
        with self.assertRaises(LedgerError):parse(dict(format='pdf',source='bank'),b'pdf',dict(patch='bank-v1'))
    def test_F02_investment_link_no_second_lot(self):
        apply_batch(self.db,[dict(entity='instrument',instrument_id='asset',name='合成股票',asset_class='listed_stock',currency='TWD',unit='股',symbol='SYNTH'),dict(entity='lot',lot_id='bought',instrument_id='asset',original_quantity='10',original_cost='50',acquired_on='2030-01-01'),dict(entity='event',event_id='trade',account_id='bank',instrument_id='asset',lot_id='bought',kind='acquire',effective_date='2030-01-01',quantity='10',amount='50',owner_id='self')],True)
        before=self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0]
        self.post(self.r('investment_settlement',account_id='bank',trade_event_id='trade',amount='50'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],before)
        with self.assertRaises(LedgerError):self.post(self.r('investment_settlement',account_id='bank',trade_event_id='trade',amount='50'))
    def test_F05_transfer_in_matches_existing_broker_lot_cost_date(self):
        self.post(self.r('trust_buy',account_id='trust',lot_id='trust-lot',symbol='SYNTH',quantity='40',amount='480',fees='0',trade_evidence='verified',overlap_checked=True,acquired_on='2030-01-01',rights='vested'),self.r('trust_unlock',account_id='trust',lot_id='trust-lot',quantity='20'),self.r('trust_transfer_out',account_id='trust',lot_id='trust-lot',quantity='10',transfer_id='x'))
        apply_batch(self.db,[dict(entity='instrument',instrument_id='asset',name='合成股票',asset_class='listed_stock',currency='TWD',unit='股',symbol='SYNTH'),dict(entity='lot',lot_id='received',instrument_id='asset',original_quantity='10',original_cost='120',acquired_on='2030-01-01'),dict(entity='event',event_id='arrival',account_id='bank',instrument_id='asset',lot_id='received',kind='acquire',effective_date='2030-01-01',quantity='10',amount='120',owner_id='self'),dict(entity='allocation',allocation_id='owner',lot_id='received',owner_id='self',quantity='10',effective_date='2030-01-01')],True)
        self.post(self.r('trust_transfer_in',account_id='bank',lot_id='trust-lot',quantity='10',transfer_id='x',existing_lot_id='received',overlap_checked=True))
        t=self.view()['trust'][0];self.assertEqual(t['quantity'],'30');self.assertEqual(t['cost'],'360');self.assertEqual(t['in_transit'],'0')
        self.assertEqual(self.db.execute('SELECT count(*) FROM lots').fetchone()[0],1)
        self.assertNotIn('TWD:salary_income',self.view()['journal_balances'])
    def test_F06_many_allocations_and_no_overpayment_inside_one_event(self):
        self.loan();self.post(self.due())
        a=dict(due_id='due-55',principal='0',interest='100',fees='0')
        with self.assertRaises(LedgerError):self.post(self.r('debt_payment',account_id='bank',debt_id='loan',date='2030-01-31',amount='200',allocations=[a,a]))
    def test_F08_refinance_requires_closure_and_offsets_new_payment(self):
        self.loan();self.post(self.r('debt_contract',debt_id='new',label='轉貸後',method='annuity',terms=24,next_due='2030-02-28',regular_payment='3000',basis='monthly'),self.r('debt_balance',debt_id='new',principal='65000',verified=True),self.r('debt_rate',debt_id='new',rate='0.02',verified=True,basis_date='observed'))
        with self.assertRaises(LedgerError):self.post(self.r('refinance',debt_id='loan',new_debt_id='new'))
        self.post(self.r('debt_balance',debt_id='loan',date='2030-01-30',principal='0',verified=True),self.r('debt_close',debt_id='loan',date='2030-01-30',settlement_evidence='synthetic-close',final_charges_verified=True),self.r('refinance',debt_id='loan',new_debt_id='new',date='2030-01-30'))
        release=self.view()['debt_timeline']['releases'][0];self.assertEqual(release['monthly'],'-600');self.assertEqual(release['status'],'轉貸後差額')
    def test_F09_commit_failure_rolls_back_account_and_first_entry(self):
        from unittest.mock import patch
        from treasury import fin_core
        p=prepare(self.db,[self.r('account',account_id='new-bank',ownership='self'),self.r('bank_in',account_id='new-bank',amount='1')]);before=signature(self.db);calls=[0];original=fin_core.compile_event
        def fail_second(db,r):
            calls[0]+=1
            if calls[0]==2:raise RuntimeError('synthetic interruption')
            return original(db,r)
        with patch.object(fin_core,'compile_event',side_effect=fail_second):
            with self.assertRaises(RuntimeError):approve(self.db,p['batch_id'],p['content_hash'])
        self.assertEqual(signature(self.db),before)
        approve(self.db,p['batch_id'],p['content_hash'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts WHERE account_id='new-bank'").fetchone()[0],1)
    def test_F09_migration_backup_exact_original_tables_and_old_reports(self):
        source=sqlite3.connect(str(self.paths.backups/'base.sqlite3'));old=signature(source);current=signature(self.db)
        for table in old:
            if table not in ('accounts',):self.assertEqual(old[table],current[table],table)
        restored=self.root/'restore-exact.sqlite3';rollback(self.paths.backups/'base.sqlite3',restored);dest=sqlite3.connect(str(restored));self.assertEqual(signature(source),signature(dest));source.close();dest.close()
    def test_F03_family_disabled_and_foreign_currency_excluded(self):
        self.post(self.r('account',account_id='family',ownership='family'),self.r('deposit_snapshot',account_id='family',balance='999',verified=True),self.r('account',account_id='usd',ownership='self',currency='USD'),self.r('deposit_snapshot',account_id='usd',balance='20',currency='USD',verified=True))
        totals=self.view()['deposit_totals'];self.assertEqual(totals['TWD']['book_known'],'0');self.assertEqual(totals['USD']['book_known'],'20')
    def test_F03_account_mode_and_paid_reserve_update(self):
        self.post(self.snap(),self.r('reserve',account_id='bank',reserve_id='reserve',due_date='2030-02-01',amount='20',availability_deducted=False))
        self.post(self.r('reserve',account_id='bank',reserve_id='reserve',date='2030-01-10',due_date='2030-02-01',amount='20',availability_deducted=False,paid=True))
        self.assertEqual(self.view()['deposits'][0]['reserved'],'0')
        self.post(self.r('account_update',account_id='bank',ownership='self',mode='disabled',date='2030-01-20'))
        self.assertNotIn('TWD',self.view()['deposit_totals'])
        self.assertEqual(self.view('2030-01-15')['deposit_totals']['TWD']['book_known'],'10000')
    def test_F08_card_buckets_prevent_false_debt_free(self):
        self.post(self.r('card_charge',card_id='c',card_bucket='regular',amount='100'),self.r('card_charge',card_id='c',card_bucket='revolving',amount='200'))
        v=self.view();self.assertEqual(v['debt_totals']['TWD']['principal_known'],'300');self.assertEqual(v['debt_timeline']['unknown_count'],2);self.assertIsNone(v['debt_timeline']['overall_end'])
    def test_F07_custom_schedule_and_interest_only_tail(self):
        self.loan(method='custom');self.post(self.due(principal='70000',interest='175',total='70175'))
        s=schedule(facts(self.db,'self'),'loan','2030-01-15');self.assertEqual(s['estimated_end'],'2030-01-31');self.assertEqual(s['rows'][-1]['closing'],'0')
        fs=facts(self.db,'self');fs=[dict(r,method='interest_only',regular_payment=None) if r['kind']=='debt_contract' else r for r in fs if r['kind']!='debt_due'];s=schedule(fs,'loan','2030-01-15')
        self.assertEqual(s['regular_payment'],'175');self.assertGreater(Decimal(s['rows'][-1]['payment']),Decimal('70000'))
    def test_F05_integrated_trust_lot_transfer_preserves_cost_and_holdings(self):
        from treasury.model import positions,cost_state
        from treasury.portfolio import build_report
        from treasury.finance import apply_holdings
        apply_batch(self.db,[dict(entity='instrument',instrument_id='instrument',name='示範員工股',asset_class='listed_stock',currency='TWD',unit='股',symbol='DEMO',liquidatable=True)],True)
        self.post(self.r('trust_buy',account_id='trust',lot_id='integrated',instrument_id='instrument',stock_mode='create',symbol='DEMO',quantity='50',amount='600',fees='0',trade_evidence='verified',overlap_checked=True,acquired_on='2030-01-01',rights='vested'))
        self.assertEqual(positions(self.db,'2030-01-31')[('trust','integrated')]['quantity'],Decimal(50))
        self.assertEqual(apply_holdings(self.db,build_report(self.db,'2030-01-31',scope='all'))['assets'][0]['locked_quantity'],'50')
        self.post(self.r('trust_unlock',account_id='trust',lot_id='integrated',quantity='20'),self.r('trust_transfer_out',account_id='trust',lot_id='integrated',quantity='20',transfer_id='paired'))
        self.assertEqual(sum(p['quantity'] for p in positions(self.db,'2030-01-31').values()),Decimal(50))
        self.post(self.r('trust_transfer_in',account_id='bank',date='2030-01-02',lot_id='integrated',quantity='20',transfer_id='paired',overlap_checked=True))
        ps=positions(self.db,'2030-01-31');self.assertEqual(ps[('trust','integrated')]['quantity'],Decimal(30));self.assertEqual(ps[('bank','integrated')]['quantity'],Decimal(20))
        self.assertEqual(cost_state(self.db,'integrated','2030-01-31')['remaining_cost'],Decimal(600))
        self.assertEqual(self.db.execute("SELECT acquired_on FROM lots WHERE lot_id='integrated'").fetchone()[0],'2030-01-01')
        self.assertEqual(self.db.execute("SELECT count(*) FROM asset_events WHERE kind='sell'").fetchone()[0],0)
    def test_F07_announced_future_rate_visible_without_backdating(self):
        self.loan(basis='actual365');baseline=self.view('2030-01-10')['debts'][0]['rows'][0]['interest']
        self.post(self.r('debt_rate',debt_id='loan',date='2030-01-20',known_on='2030-01-05',rate='0.06',verified=True,basis_date='effective'))
        updated=self.view('2030-01-10')['debts'][0]['rows'][0]['interest'];self.assertGreater(Decimal(updated),Decimal(baseline))
    def test_F05_failed_trust_bridge_leaves_no_half_stock_event(self):
        before=signature(self.db)
        with self.assertRaises(LedgerError):self.post(self.r('trust_buy',account_id='trust',lot_id='missing',instrument_id='not-created',stock_mode='create',symbol='DEMO',quantity='20',amount='40',fees='0',trade_evidence='manual',overlap_checked=True,acquired_on='2030-01-01',rights='vested'))
        self.assertEqual(signature(self.db),before)
    def test_F06_late_allocation_covered_by_zero_snapshot(self):
        self.loan();self.post(self.due(principal='70000',interest='175',total='70175'))
        cash=self.r('bank_out',account_id='bank',date='2030-01-20',amount='70175');self.post(cash)
        self.post(self.r('debt_balance',debt_id='loan',date='2030-01-21',principal='0',verified=True))
        self.post(self.r('debt_allocate',debt_id='loan',date='2030-01-25',bank_date='2030-01-20',payment_id=cash['event_id'],amount='70175',allocations=[dict(due_id='due-55',principal='70000',interest='175',fees='0')]))
        self.assertEqual(current_principal(facts(self.db,'self'),'loan','2030-01-31'),Decimal(0))
        self.assertEqual(self.view()['journal_balances']['TWD:deposit'],'-70175')
    def test_F09_standard_backup_restore_schema6_finance_equal(self):
        from treasury.recovery import backup,restore
        self.post(self.snap(),self.r('bank_in',account_id='bank',date='2030-01-02',amount='50'))
        saved=backup(self.db,self.paths,self.paths.backups/'complete')
        other=Paths(str(self.root/'restore6'),{'XDG_CONFIG_HOME':str(self.root/'config2'),'XDG_STATE_HOME':str(self.root/'state2')});other.create()
        result=restore(Path(saved['backup']),other);self.assertEqual(result['schema'],6);self.assertFalse(result['upgrade_required'])
        d=connect(other.db);self.assertEqual(report(d,'self','2030-01-31'),self.view());d.close()
    def test_F10_cli_prepare_approve_history_documents_offline(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from treasury.cli import main
        from treasury.recovery import backup,restore
        file=self.root/'input.json';file.write_text(json.dumps([self.r('bank_in',account_id='bank',amount='55',bank_id='cli-fixture')]))
        def cli(*args):
            out=io.StringIO()
            with patch.dict(os.environ,{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')}),redirect_stdout(out):status=main(['fin',*args,'--data-dir',str(self.paths.data)])
            self.assertEqual(status,0,out.getvalue());return json.loads(out.getvalue())
        p=cli('prepare','--file',str(file));cli('approve','--batch',p['batch_id'],'--content-hash',p['content_hash'])
        self.assertEqual(cli('candidates')[0]['status'],'committed');self.assertTrue(cli('history','--owner','self','--as-of','2030-01-31'))
        doc=self.db.execute('SELECT * FROM documents').fetchone();self.assertTrue((self.paths.documents/doc['relative_path']).exists())
        backup(self.db,self.paths,self.paths.backups/'with-original')
        self.assertTrue((self.paths.backups/'with-original/documents'/doc['relative_path']).exists())
    def test_F05_funding_chain_payroll_to_trust_and_no_overuse(self):
        p,_,_=self.payroll_rows();self.post(p)
        own=self.r('trust_contribution',account_id='trust',payroll_id='pay',amount='6000');company=self.r('trust_entitlement',account_id='trust',entitlement_id='benefit',rights='vested',amount='3000');self.post(own,company)
        buy=self.r('trust_buy',account_id='trust',lot_id='funded',symbol='SYNTH',quantity='100',amount='8000',fees='10',trade_evidence='verified',overlap_checked=True,acquired_on='2030-01-01',rights='vested',funding=[dict(event_id=own['event_id'],amount='6000'),dict(event_id=company['event_id'],amount='2010')]);self.post(buy)
        t=self.view()['trust'][0];self.assertEqual(t['funding'][0]['payroll_id'],'pay')
        with self.assertRaises(LedgerError):self.post(dict(buy,event_id='overuse',lot_id='overuse'))
    def test_F04_prior_manual_net_salary_reclass_no_second_deposit(self):
        old=self.r('journal',account_id='bank',amount='84000',lines=[dict(account_id='bank',category='deposit',amount='84000'),dict(category='salary_income',amount='-84000')]);self.post(old)
        self.post(self.r('net_salary_reclass',related_event_id=old['event_id'],amount='84000'))
        p,_,_=self.payroll_rows();self.post(p,self.r('salary_match',payroll_id='pay',receipt_id=old['event_id'],employer='employer',amount='84000'))
        b=self.view()['journal_balances'];self.assertEqual(b['TWD:deposit'],'84000');self.assertEqual(b['TWD:salary_income'],'-100000');self.assertEqual(b['TWD:unidentified_inflow'],'0')
    def test_F06_advance_partial_payment_not_projected_again(self):
        self.loan();self.post(self.due())
        self.post(self.r('debt_payment',account_id='bank',debt_id='loan',date='2030-01-20',amount='1200',allocations=[dict(due_id='due-55',principal='1025',interest='175',fees='0')]))
        s=self.view('2030-01-25')['debts'][0];first=s['rows'][0]
        self.assertEqual(s['principal'],'68975');self.assertEqual(first['principal'],'1200');self.assertEqual(first['interest'],'0');self.assertEqual(first['payment'],'1200');self.assertEqual(first['remaining_due'],'1200');self.assertEqual(first['paid']['principal'],'1025');self.assertFalse(first['actual'])
    def test_F05_trust_unlock_date_and_source_account_guard(self):
        self.post(self.r('trust_buy',account_id='trust',lot_id='dated',symbol='SYNTH',quantity='40',amount='400',fees='0',trade_evidence='manual',overlap_checked=True,acquired_on='2030-01-01',unlock_on='2030-01-20',rights='vested'))
        with self.assertRaises(LedgerError):self.post(self.r('trust_unlock',account_id='trust',lot_id='dated',quantity='20'))
        self.post(self.r('trust_unlock',account_id='trust',date='2030-01-20',lot_id='dated',quantity='20'))
        with self.assertRaises(LedgerError):self.post(self.r('trust_transfer_out',account_id='bank',date='2030-01-21',lot_id='dated',quantity='20',transfer_id='wrong-account'))
