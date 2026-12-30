"""FIN revision 1.2 acceptance: entirely synthetic, offline, shared ledger."""
import json, unittest
from decimal import Decimal
import test_fin01 as fixture
from treasury.fin_core import facts
from treasury.fin_debt import current_principal
from treasury.sync_core import LedgerError

class FIN02Tests(unittest.TestCase):
    setUp=fixture.FINTests.setUp
    tearDown=fixture.FINTests.tearDown
    r=fixture.FINTests.r
    post=fixture.FINTests.post
    view=fixture.FINTests.view
    snap=fixture.FINTests.snap

    def financing(self):
        self.post(self.snap('0'), self.r('financing_group',relationship_id='secured',label='合成擔保借款',collateral_id='restriction-existing'))
        self.post(self.r('debt_contract',debt_id='old',relationship_id='secured',method='unknown',maturity='2030-01-10',regular_payment='500'),self.r('debt_balance',debt_id='old',principal='100000',verified=True),self.r('debt_contract',debt_id='new',relationship_id='secured',method='unknown'))
        self.approval=self.r('loan_approval',relationship_id='secured',debt_id='new',approval_id='approved-new',approved_principal='105000',date='2030-01-02')
        self.intent=self.r('refinance_intent',relationship_id='secured',refinance_id='renewal-1',debt_id='old',new_debt_id='new',purpose_confirmed=True,date='2030-01-03',next_action_date='2030-02-01')
        self.post(self.approval,self.intent)

    def settlement(self,**kw):
        r=dict(relationship_id='secured',intent_id=self.intent['event_id'],settlement_id='settled-renewal-1',date='2030-01-15',account_id='bank',verified=True,source_reference='synthetic-statement',cash_evidence='synthetic-bank',old_principal_paid='100000',new_principal='105000',interest='1400',fees='100',accrued_interest='0',net_cash='3500',mode='direct')
        r.update(kw);return self.r('refinance_settlement',**r)

    def test_F16_approvals_no_cash_no_double_count_no_expiry_closure(self):
        self.financing()
        for _ in range(5):self.post(self.approval,self.intent)
        self.post(self.r('loan_approval',relationship_id='secured',debt_id='old',approval_id='older-approval',approved_principal='100000'))
        v=self.view();g=v['financing'][0]
        self.assertEqual(v['debt_totals']['TWD']['principal_known'],'100000')
        self.assertEqual(g['estimated_principal'],'105000');self.assertEqual(g['verified_principal'],'100000')
        self.assertEqual(v['deposits'][0]['balance'],'0')
        self.assertIsNone(v['debts'][0]['actual_end']);self.assertIsNone(v['debt_timeline']['overall_end'])
        self.assertNotIn('TWD:deposit',v['journal_balances'])

    def test_F17_direct_net_cash_and_idempotent(self):
        self.financing();r=self.settlement();self.post(r)
        for _ in range(5):self.post(r)
        v=self.view();self.assertEqual(v['deposits'][0]['balance'],'3500')
        self.assertEqual(v['debt_totals']['TWD']['principal_known'],'105000')
        self.assertEqual(v['journal_balances']['TWD:expense:interest'],'1400');self.assertEqual(v['journal_balances']['TWD:expense:fees'],'100')
        self.assertEqual(v['debts'][0]['status'],'待結清');self.assertIsNone(v['debts'][0]['actual_end'])
        self.assertIsNone(v['financing'][0]['estimated_principal'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        with self.assertRaisesRegex(LedgerError,'economic_identity'):self.post(dict(r,event_id='duplicate-economic'))

    def test_F17_separate_bank_flows_same_result_and_no_reuse(self):
        self.financing()
        incoming=self.r('bank_in',account_id='bank',amount='105000',date='2030-01-15',bank_id='draw-bank')
        outgoing=self.r('bank_out',account_id='bank',amount='101500',date='2030-01-15',bank_id='settle-bank')
        self.post(incoming,outgoing)
        self.post(self.settlement(mode='bank_flows',bank_flow_ids=[incoming['event_id'],outgoing['event_id']]))
        v=self.view();self.assertEqual(v['deposits'][0]['balance'],'3500');self.assertEqual(v['journal_balances']['TWD:unidentified_inflow'],'0');self.assertEqual(v['payroll'],[]);self.assertEqual(v['journal_balances']['TWD:unallocated_payment'],'0');self.assertEqual(v['debt_totals']['TWD']['principal_known'],'105000')
        with self.assertRaisesRegex(LedgerError,'already_allocated'):
            self.post(self.r('net_salary_confirm',receipt_id=incoming['event_id'],amount='105000',date='2030-01-15',verified=True,source_reference='synthetic'))
        with self.assertRaisesRegex(LedgerError,'identity_conflict|dependents'):self.post(dict(incoming,event_id='replace-bank',replaces=incoming['event_id'],amount='105001'))

    def test_F17_accrued_interest_clears_first_and_once(self):
        self.financing();self.post(self.r('debt_interest_accrual',relationship_id='secured',debt_id='old',accrual_id='interest-1',amount='900',date='2030-01-10',verified=True,source_reference='synthetic-interest'))
        with self.assertRaisesRegex(LedgerError,'clear_first'):self.post(self.settlement())
        self.post(self.settlement(accrued_interest='900'))
        self.assertEqual(self.view()['journal_balances']['TWD:expense:interest'],'1400');self.assertEqual(self.view()['journal_balances']['TWD:interest_payable:old'],'0')

    def test_F17_unknown_cash_difference_atomic_and_correction(self):
        self.financing();before=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        with self.assertRaisesRegex(LedgerError,'cash_mismatch'):self.post(self.settlement(net_cash='5000'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],before)
        original=self.settlement();self.post(original)
        corrected=dict(original,event_id='correction',replaces=original['event_id'],interest='1300',net_cash='3600');self.post(corrected)
        self.assertEqual(self.view()['deposits'][0]['balance'],'3600');self.assertEqual(self.view()['journal_balances']['TWD:expense:interest'],'1300')

    def test_F17_new_snapshot_anchors_late_history(self):
        self.financing()
        self.post(self.r('debt_balance',debt_id='new',date='2030-01-20',principal='105000',verified=True),self.r('debt_balance',debt_id='old',date='2030-01-20',principal='0',verified=True),self.r('deposit_snapshot',account_id='bank',date='2030-01-20',balance='3500',verified=True))
        self.post(self.settlement())
        self.assertEqual(self.view()['debt_totals']['TWD']['principal_known'],'105000');self.assertEqual(self.view()['deposits'][0]['balance'],'3500')
        self.assertEqual(current_principal(facts(self.db,'self'),'new','2030-01-16'),Decimal('105000'))

    def test_F18_partial_payment_both_loans_and_cancellation_no_reversal(self):
        self.financing();self.post(self.settlement(old_principal_paid='60000',net_cash='43500'))
        self.post(self.r('approval_cancel',relationship_id='secured',approval_event_id=self.approval['event_id'],date='2030-01-20'))
        v=self.view();self.assertEqual(v['debt_totals']['TWD']['principal_known'],'145000');self.assertEqual(v['debts'][0]['principal'],'40000');self.assertEqual(v['deposits'][0]['balance'],'43500')

    def test_F18_cash_top_up_and_missing_evidence_rejected(self):
        self.financing()
        with self.assertRaisesRegex(LedgerError,'actual_evidence'):self.post(self.settlement(verified=False))
        self.post(self.settlement(new_principal='99000',net_cash='-2500'))
        self.assertEqual(self.view()['deposits'][0]['balance'],'-2500');self.assertEqual(self.view()['debt_totals']['TWD']['principal_known'],'99000')

    def test_F19_observed_ratio_is_not_computed_ratio_and_no_holdings_mutation(self):
        self.financing()
        self.post(self.r('maintenance_observation',relationship_id='secured',ratio_percent='203.5',observed_at='2030-01-09T13:00:00+08:00',source_reference='synthetic-broker',date='2030-01-09'),self.r('collateral_observation',relationship_id='secured',collateral_id='restriction-existing',quantity='5000',price='45',price_at='2030-01-11T13:30:00+08:00',source_reference='synthetic-quote',date='2030-01-11'))
        g=self.view()['financing'][0];self.assertEqual(g['observed_ratio'],'203.5');self.assertNotEqual(g['computed_ratio'],g['observed_ratio']);self.assertNotEqual(g['observed_at'],g['price_at']);self.assertIsNone(g['threshold'])
        self.assertIsNone(g['scenarios'][1]['principal_required']);self.assertEqual(self.view()['debt_timeline']['releases'],[])
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM lots').fetchone()[0],0)

    def test_F19_true_closure_separate_from_refinance_no_release(self):
        self.financing();self.post(self.settlement())
        self.post(self.r('debt_close',debt_id='old',date='2030-01-16',settlement_evidence='synthetic-closed',final_charges_verified=True))
        self.assertEqual(self.view()['debts'][0]['actual_end'],'2030-01-16');self.assertEqual(self.view()['debt_timeline']['releases'],[]);self.assertIsNone(self.view()['debt_timeline']['overall_end'])

    def test_F20_candidate_excluded_then_partial_repayment_no_debt_offset(self):
        self.financing()
        candidate=self.r('claim_candidate',claim_id='claim-1',counterparty_alias='friend-a',proposed_amount='12000',funding_relationship='secured',impairment='0.2');self.post(candidate)
        c=self.view()['receivables'][0];self.assertIsNone(c['principal']);self.assertIsNone(c['conservative_value']);self.assertEqual(self.view()['debt_totals']['TWD']['principal_known'],'100000')
        advance=self.r('claim_advance',candidate_id=candidate['event_id'],transaction_id='advance-1',principal='9000',fees='30',account_id='bank',date='2030-01-05',verified=True,source_reference='synthetic-bank');self.post(advance)
        receipt=self.r('claim_receipt',candidate_id=candidate['event_id'],transaction_id='return-1',principal='1000',interest='45',fees='0',account_id='bank',date='2030-01-10',verified=True,source_reference='synthetic-bank');self.post(receipt)
        for _ in range(5):self.post(receipt)
        v=self.view();c=v['receivables'][0];self.assertEqual(c['principal'],'8000');self.assertEqual(Decimal(c['conservative_value']),Decimal('6400'));self.assertEqual(c['interest_received'],'45');self.assertEqual(v['journal_balances']['TWD:interest_income'],'-45');self.assertEqual(v['debt_totals']['TWD']['principal_known'],'100000')
        with self.assertRaisesRegex(LedgerError,'overpayment'):self.post(dict(receipt,event_id='excess',transaction_id='return-excess',principal='8001'))

    def test_F20_unknown_bank_receipt_stays_pending_no_claim_reduction(self):
        c=self.r('claim_candidate',claim_id='claim-2',counterparty_alias='friend-b');self.post(c)
        self.post(self.r('claim_advance',candidate_id=c['event_id'],transaction_id='advance-2',principal='500',account_id='bank',date='2030-01-05',verified=True,source_reference='synthetic'),self.r('bank_in',account_id='bank',amount='100',bank_id='unclassified-return',date='2030-01-06'))
        self.assertEqual(self.view()['receivables'][0]['principal'],'500');self.assertEqual(self.view()['journal_balances']['TWD:unidentified_inflow'],'-100')

    def test_F04_confirm_net_only_then_payslip_no_double_income_or_deposit(self):
        self.post(self.snap('0'))
        a=self.r('bank_in',account_id='bank',amount='1200',bank_id='net1',date='2030-01-02');b=self.r('bank_in',account_id='bank',amount='800',bank_id='net2',date='2030-01-02');self.post(a,b)
        confirmations=[self.r('net_salary_confirm',receipt_id=x['event_id'],amount=x['amount'],date='2030-01-02',verified=True,source_reference='synthetic-salary') for x in (a,b)]
        self.post(*confirmations);self.post(*confirmations)
        v=self.view();self.assertEqual(v['journal_balances']['TWD:salary_income'],'-2000');self.assertEqual(v['deposits'][0]['balance'],'2000');self.assertTrue(all(p['gross'] is None and p['self_contribution'] is None for p in v['payroll']))
        self.post(self.r('payroll',account_id='bank',employer='demo-company',payroll_id='salary',gross='2500',net='2000',self_contribution='200',deductions=[dict(category='insurance',amount='300')]))
        for x in (a,b):self.post(self.r('salary_match',payroll_id='salary',receipt_id=x['event_id'],employer='demo-company',amount=x['amount'],date='2030-01-02'))
        self.assertEqual(self.view()['journal_balances']['TWD:salary_income'],'-2500');self.assertEqual(self.view()['deposits'][0]['balance'],'2000')

    def test_owner_currency_references_are_rejected(self):
        self.financing()
        with self.assertRaisesRegex(LedgerError,'relationship_required'):self.post(self.r('loan_approval',owner_id='other',relationship_id='secured',debt_id='new',approval_id='foreign',approved_principal='1'))
        with self.assertRaisesRegex(LedgerError,'relationship_required'):self.post(self.r('loan_approval',currency='USD',relationship_id='secured',debt_id='new',approval_id='foreign',approved_principal='1'))

    def test_F15_notifications_are_inert_canonical_card_postings_deduplicated(self):
        self.post(self.r('account',account_id='card',account_type='card',ownership='self'))
        notices=[self.r('finance_notice',notice_id='notice-'+k,document_type=k,source_reference='synthetic',url='https://invalid.example/bill',provisional_amount='70') for k in ('link','daily_digest','statement','payment_notice','reminder')]
        self.post(*notices)
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_entries').fetchone()[0],0)
        payment=self.r('card_payment',account_id='bank',card_id='card',bank_id='payment-1',amount='70')
        charge=self.r('card_charge',account_id='card',card_id='card',bank_id='purchase-1',amount='70')
        self.post(payment,charge)
        for _ in range(5):self.post(*notices);self.post(payment,dict(charge,event_id='statement-copy'))
        v=self.view();self.assertEqual(v['journal_balances']['TWD:card:card'],'0');self.assertEqual(v['journal_balances']['TWD:expense:purchase'],'70');self.assertEqual(v['journal_balances']['TWD:deposit'],'-70')

    def test_F17_due_allocation_then_closure_requires_tail_evidence(self):
        self.financing()
        self.post(self.r('debt_due',debt_id='old',due_id='tail',due_date='2030-01-15',principal='100000',interest='1400',fees='100',total='101500'))
        self.post(self.settlement(allocations=[dict(due_id='tail',principal='100000',interest='1400',fees='100')]))
        self.post(self.r('debt_close',debt_id='old',date='2030-01-16',settlement_evidence='synthetic-closure',final_charges_verified=True))
        self.assertEqual(self.view()['debts'][0]['status'],'已結清')

    def test_correction_cannot_invalidate_verified_closure(self):
        self.financing();settlement=self.settlement();self.post(settlement)
        self.post(self.r('debt_close',debt_id='old',date='2030-01-16',settlement_evidence='synthetic-closure',final_charges_verified=True))
        with self.assertRaisesRegex(LedgerError,'closed_debt'):
            self.post(dict(settlement,event_id='invalid-correction',replaces=settlement['event_id'],old_principal_paid='90000',net_cash='13500'))
        self.assertEqual(self.view()['debt_totals']['TWD']['principal_known'],'105000')

    def test_F09_offline_cli_template_replay_and_isolated_restore(self):
        import os,subprocess,sys
        from pathlib import Path
        from treasury.model import apply_batch
        apply_batch(self.db,[dict(entity='party',party_id='demo-owner',name='synthetic')],True)
        root=Path(__file__).resolve().parents[1]
        env=dict(os.environ,XDG_CONFIG_HOME=str(self.root/'config'),XDG_STATE_HOME=str(self.root/'state'))
        def cli(*args):
            result=subprocess.run([sys.executable,str(root/'treasury'),'fin',*args,'--data-dir',str(self.paths.data)],env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            return json.loads(result.stdout)
        for _ in range(2):
            batch=cli('prepare','--file',str(root/'examples/refinance.csv'))
            cli('approve','--batch',batch['batch_id'],'--content-hash',batch['content_hash'])
        view=cli('summary','--owner','demo-owner','--as-of','2030-01-15')
        self.assertEqual(view['debt_totals']['TWD']['principal_known'],'205000')
        self.assertEqual(view['deposits'][0]['balance'],'91990')
        result=subprocess.run([sys.executable,str(root/'scripts/verify_fin02_restore.py'),'--source',str(self.paths.db)],env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(json.loads(result.stdout)['report_equal'])

    def test_confirmed_snapshot_supersedes_approval_estimate(self):
        self.financing()
        self.post(self.r('debt_balance',debt_id='new',principal='105000',verified=True,date='2030-01-20'))
        self.assertIsNone(self.view()['financing'][0]['estimated_principal'])
        self.assertEqual(self.view()['deposits'][0]['balance'],'0')

    def test_fin_debts_replace_mapped_legacy_in_home_without_double_count(self):
        from treasury.finance import record,summary
        from treasury.portfolio import build_report
        from treasury.fin_report import scoped
        record(self.db,dict(kind='pledge_contract',record_id='old-reference',contract_id='legacy-loan',effective_date='2030-01-01',principal='400',scope='all',verified=False),True)
        self.post(self.r('debt_contract',debt_id='current-loan',legacy_contract_id='legacy-loan',method='unknown'),self.r('debt_balance',debt_id='current-loan',principal='350',verified=True))
        data=build_report(self.db,'2030-01-31',scope='all');data['analytics']={'personal_finance':scoped(self.db,'all','2030-01-31')}
        view=summary(self.db,data)
        self.assertEqual(view['confirmed_principal'],'350');self.assertEqual(view['contracts'],[])
        self.assertEqual(data['analytics']['personal_finance']['unassigned_obligations'],0)
        self.assertIsNone(view['total_liabilities']);self.assertIsNone(view['net_assets'])
        other=build_report(self.db,'2030-01-31',owner='other')
        self.assertIsNone(summary(self.db,other)['confirmed_principal'])
