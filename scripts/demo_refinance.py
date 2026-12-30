#!/usr/bin/env python3
"""FIN revision 1.2 synthetic example, private temporary ledger; no services."""
from demo_finance import main, records as base_records

def records():
    rows=base_records()
    def add(kind,**kwargs):
        row=dict(kind=kind,event_id='renewal-demo-'+str(len(rows)+1),owner_id='demo-owner',date='2030-01-01',currency='TWD');row.update(kwargs);rows.append(row);return row['event_id']
    for suffix in ('pending','actual'):
        gid='demo-'+suffix;old=gid+'-old';new=gid+'-new'
        add('financing_group',relationship_id=gid,label='待補收付證據' if suffix=='pending' else '已核實換約',collateral_id=gid+'-collateral')
        add('debt_contract',relationship_id=gid,debt_id=old,label='合成原貸款',method='unknown',maturity='2030-01-10')
        add('debt_balance',debt_id=old,principal='100000',verified=True)
        add('debt_contract',relationship_id=gid,debt_id=new,label='合成新貸款',method='unknown')
        add('loan_approval',relationship_id=gid,debt_id=new,approval_id=gid+'-approval',approved_principal='105000',source_reference='synthetic-approval',date='2030-01-02')
        intent=add('refinance_intent',relationship_id=gid,refinance_id=gid+'-renewal',debt_id=old,new_debt_id=new,purpose_confirmed=True,date='2030-01-03',next_action_date='2030-02-01')
        add('maintenance_observation',relationship_id=gid,ratio_percent='203.5',observed_at='2030-01-09T13:00:00+08:00',source_reference='synthetic-broker',date='2030-01-09')
        add('collateral_observation',relationship_id=gid,collateral_id=gid+'-collateral',quantity='5000',price='45',price_at='2030-01-11T13:30:00+08:00',source_reference='synthetic-quote',date='2030-01-11')
        if suffix=='actual':
            add('refinance_settlement',relationship_id=gid,intent_id=intent,settlement_id=gid+'-settled',date='2030-01-12',account_id='demo-bank',verified=True,source_reference='synthetic-settlement',cash_evidence='synthetic-net-receipt',old_principal_paid='100000',new_principal='105000',interest='1400',fees='100',accrued_interest='0',net_cash='3500',mode='direct')
    candidate=add('claim_candidate',claim_id='synthetic-lending',counterparty_alias='友人甲（合成）',proposed_amount='18000',impairment='0.2',funding_relationship='demo-actual')
    add('claim_advance',candidate_id=candidate,transaction_id='synthetic-advance',principal='15000',fees='30',account_id='demo-bank',date='2030-01-05',verified=True,source_reference='synthetic-bank')
    add('claim_receipt',candidate_id=candidate,transaction_id='synthetic-return',principal='500',interest='20',fees='0',account_id='demo-bank',date='2030-01-10',verified=True,source_reference='synthetic-bank')
    add('claim_candidate',claim_id='synthetic-pending',counterparty_alias='友人乙（合成）',proposed_amount='25000')
    receipt=add('bank_in',account_id='demo-bank',amount='23000',bank_id='synthetic-extra-salary',date='2030-01-13')
    add('net_salary_confirm',receipt_id=receipt,amount='23000',date='2030-01-13',verified=True,source_reference='synthetic-salary-bank')
    return rows

if __name__=='__main__':main(records)
