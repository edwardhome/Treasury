#!/usr/bin/env python3
"""Synthetic FIN demonstration in a new temporary private directory only."""
import csv,json,os,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
from treasury.paths import Paths
from treasury.storage import initialize,connect
from treasury.model import apply_batch
from treasury.fin_migrate import migrate
from treasury.fin_core import prepare,approve
from treasury.fin_report import scoped
from treasury.portfolio import build_report
from treasury.workflows import enrich
from treasury.ui import render

def records():
    out=[]
    def add(kind,**kw):
        r=dict(kind=kind,event_id='demo-'+str(len(out)+1),owner_id='demo-owner',date='2030-01-01',currency='TWD');r.update(kw);out.append(r);return r['event_id']
    add('account',account_id='demo-bank',alias='日常薪轉',institution='合成銀行',ownership='self',mode='transactions')
    add('account',account_id='demo-pocket',alias='零用錢',institution='示範銀行',ownership='self',mode='pocket')
    add('account',account_id='demo-trust',account_type='trust',alias='員工信託',institution='合成信託機構',ownership='self',mode='monthly')
    add('deposit_snapshot',account_id='demo-bank',balance='80000',available='76000',verified=True,details_complete=True)
    add('deposit_snapshot',account_id='demo-pocket',balance='3200',available=None,verified=True,details_complete=False)
    add('reserve',account_id='demo-bank',reserve_id='rent',due_date='2030-02-01',amount='12000',availability_deducted=False)
    add('payroll',account_id='demo-bank',employer='demo-company',payroll_id='salary-jan',gross='100000',net='84000',self_contribution='6000',deductions=[dict(category='insurance',amount='4000'),dict(category='withholding',amount='6000')])
    receipt=add('salary_receipt',account_id='demo-bank',date='2030-01-05',amount='84000',bank_id='demo-salary')
    add('salary_match',date='2030-01-05',payroll_id='salary-jan',receipt_id=receipt,employer='demo-company',amount='84000')
    own_funding=add('trust_contribution',account_id='demo-trust',payroll_id='salary-jan',amount='6000')
    company_funding=add('trust_entitlement',account_id='demo-trust',entitlement_id='company-benefit',rights='vested',amount='3000')
    add('trust_buy',account_id='demo-trust',lot_id='demo-trust-lot',funding=[dict(event_id=own_funding,amount='6000'),dict(event_id=company_funding,amount='2010')],instrument_id='demo-instrument',stock_mode='create',symbol='DEMO',quantity='400',amount='8000',fees='10',trade_evidence='synthetic-confirmed',overlap_checked=True,acquired_on='2030-01-01',rights='vested')
    add('trust_unlock',account_id='demo-trust',lot_id='demo-trust-lot',quantity='200')
    add('debt_contract',debt_id='demo-loan',label='示範分期貸款',method='annuity',terms=84,next_installment=55,next_due='2030-01-31',maturity='2032-06-30',regular_payment='2400',basis='monthly')
    add('debt_balance',debt_id='demo-loan',principal='70000',verified=True,next_installment=55)
    add('debt_rate',debt_id='demo-loan',rate='0.03',verified=True,basis_date='observed')
    add('debt_due',debt_id='demo-loan',due_id='demo-55',installment=55,due_date='2030-01-31',principal='2225',interest='175',fees='0',total='2400')
    add('debt_contract',debt_id='demo-open',label='到期未定借款',method='unknown')
    add('debt_balance',debt_id='demo-open',principal='10000',verified=True)
    return out

def main(record_factory=None):
    os.umask(0o077);root=Path(tempfile.mkdtemp(prefix='treasury-fin-demo-'));paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(paths);db=connect(paths.db)
    try:
        apply_batch(db,[dict(entity='party',party_id='demo-owner',name='示範使用者'),dict(entity='instrument',instrument_id='demo-instrument',name='示範員工持股',asset_class='listed_stock',currency='TWD',unit='股',symbol='DEMO',liquidatable=True),dict(entity='valuation',valuation_id='demo-quote',instrument_id='demo-instrument',effective_date='2030-01-15',price='21.5',currency='TWD',method='market',verification='verified',comparable=True,adopted=True)],True);migrate(db,paths.backups/'before-fin.sqlite3')
        p=prepare(db,(record_factory or records)());approve(db,p['batch_id'],p['content_hash'])
        from treasury.ctbc_import import load,envelope,stage
        q=prepare(db,[dict(kind='account',event_id='demo-ctbc-account',owner_id='demo-owner',account_id='demo-ctbc',date='2029-01-01',currency='TWD',ownership='self',account_type='trust',alias='信託歷史核對')]);approve(db,q['batch_id'],q['content_hash'])
        q=stage(db,paths,load([envelope(ROOT/'examples/ctbc-trust.csv','synthetic-source')],'demo-ctbc'),'demo-owner','demo-ctbc')['approval'];approve(db,q['batch_id'],q['content_hash'])
        d=enrich(db,build_report(db,'2030-01-15',scope='all'));d['synthetic']=True;d['live_api']=False
        dest=paths.reports/'index.html';dest.write_text(render(d));dest.chmod(0o600)
        inp=paths.imports/'finance.csv'
        with inp.open('w',newline='') as file:
            w=csv.writer(file);w.writerow(['kind','event_id','payload'])
            for row in (record_factory or records)():w.writerow([row['kind'],row['event_id'],json.dumps({k:v for k,v in row.items() if k not in ('kind','event_id')},ensure_ascii=False)])
        print(json.dumps(dict(synthetic=True,root=str(root),report=str(dest),csv=str(inp))))
    finally:db.close()
if __name__=='__main__':main()
