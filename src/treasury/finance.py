"""Dated holding restrictions and explicit, conservative asset/liability records."""
import json
from datetime import date,timedelta
from decimal import Decimal
from .model import number,text,ZERO,ident,day,positions,get,immutable
from .sync_core import LedgerError,now
STATES={'AVAILABLE','PLEDGED','LOCKED','TRUST','IN_TRANSIT'}
TABLES={'pledge_contract':'pledge_contracts','collateral':'pledge_collateral','rate':'loan_interest_history','loan_payment':'loan_payments','receivable':'receivables','receivable_payment':'receivable_payments','settings':'finance_settings'}

def exists(db):return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='holding_states'").fetchone())
def entries(db,table,on,scope='all'):
    return [dict(json.loads(r['payload']),effective_date=r['effective_date'],record_id=r['record_id']) for r in db.execute('SELECT * FROM '+table+' WHERE effective_date<=?'+('' if scope=='all' else ' AND scope=?')+' ORDER BY effective_date,created_at,rowid',(on,) if scope=='all' else (on,scope))]
def latest(rows,key):
    out={}
    for r in rows:out[r[key]]=r
    return list(out.values())
def state_at(db,account,lot,on):
    r=db.execute('SELECT payload FROM holding_states WHERE account_id=? AND lot_id=? AND effective_date<=? ORDER BY effective_date DESC,created_at DESC,rowid DESC LIMIT 1',(account,lot,on)).fetchone()
    return json.loads(r[0])['states'] if r else None

def record(db,r,commit=False):
    r=dict(r);kind=r.pop('kind');rid=ident(r.pop('record_id'));on=day(r.pop('effective_date'));scope=r.get('scope','all')
    if scope!='all':get(db,'parties','party_id',scope)
    if kind=='holding_state':
        account=r['account_id'];lot=r['lot_id'];get(db,'accounts','account_id',account);get(db,'lots','lot_id',lot)
        states=r['states'];capacity=positions(db,on).get((account,lot),{}).get('quantity',ZERO)
        if not states or len({s['status'] for s in states})!=len(states):raise LedgerError('holding_states_invalid')
        for s in states:
            if s['status'] not in STATES:raise LedgerError('holding_state_invalid')
            s['quantity']=text(number(s['quantity']))
        if sum((number(s['quantity']) for s in states),ZERO)!=capacity:raise LedgerError('holding_state_quantity_mismatch')
        item=dict(record_id=rid,account_id=account,lot_id=lot,effective_date=on,payload=json.dumps(r,sort_keys=True),created_at=now());table='holding_states'
    else:
        if kind not in TABLES:raise LedgerError('finance_kind_invalid')
        table=TABLES[kind];r['scope']=scope
        for flag in ('verified','history_complete','assets_complete','liabilities_complete','funding_cost_complete','dca_history_complete'):
            if flag in r and type(r[flag]) is not bool:raise LedgerError('finance_boolean_required')
        if r.get('include_interest') is not None and type(r['include_interest']) is not bool:raise LedgerError('finance_boolean_required')
        if kind in ('loan_payment','receivable_payment') and any(r.get(k) is None for k in ('principal','interest','fees')):raise LedgerError('payment_components_required')
        if kind=='settings':
            if 'holding_source_policy' in r:
                from .source_policy import validate
                validate(db,r['holding_source_policy'],on,scope)
            for aid,mapping in r.get('trust_market_symbols',{}).items():
                get(db,'accounts','account_id',aid)
                for instrument in mapping.values():get(db,'instruments','instrument_id',instrument)
            for d in r.get('dca_dividends',[]):day(d['date']);d['amount']=text(number(d['amount']))
        numeric={'pledge_contract':('principal','call_ratio','collateral_factor'), 'collateral':('quantity',),'rate':('annual_rate',),'loan_payment':('principal','interest','fees'),'receivable':('original_principal','impairment','annual_rate','interest_receivable'),'receivable_payment':('principal','interest','fees')}.get(kind,())
        for key in numeric:
            if r.get(key) is not None:r[key]=text(number(r[key]))
        if kind=='pledge_contract':
            if r.get('currency','TWD')!='TWD':raise LedgerError('loan_currency_not_supported')
            if r.get('verified') and not r.get('start_date'):raise LedgerError('loan_start_date_required')
            if r.get('start_date'):day(r['start_date'])
            if r.get('maturity'):day(r['maturity'])
            if r.get('verified') and (r.get('principal') is None or r.get('interest_basis') not in (360,365)):raise LedgerError('verified_contract_terms_required')
            if r.get('call_ratio') is not None and number(r['call_ratio'])==0:raise LedgerError('call_ratio_invalid')
        if kind=='receivable':
            if r.get('currency','TWD')!='TWD' or r.get('original_principal') is None:raise LedgerError('receivable_principal_currency_required')
            if r.get('impairment') is not None and number(r['impairment'])>1:raise LedgerError('impairment_ratio_invalid')
            day(r['start_date']);day(r['due_date']) if r.get('due_date') else None
            if r.get('linked_lot'):get(db,'lots','lot_id',r['linked_lot'])
        if kind in ('rate','collateral','loan_payment'):
            contracts=latest(entries(db,'pledge_contracts',on,scope),'contract_id')
            if not any(x['contract_id']==r['contract_id'] for x in contracts):raise LedgerError('contract_required')
        if kind=='collateral':
            get(db,'lots','lot_id',r['lot_id']);get(db,'accounts','account_id',r['account_id'])
            states=state_at(db,r['account_id'],r['lot_id'],on) or []
            capacity=sum((number(s['quantity']) for s in states if s['status']=='PLEDGED'),ZERO)
            prior=latest(entries(db,table,on,scope),'collateral_id')
            used=sum((number(x['quantity']) for x in prior if x['lot_id']==r['lot_id'] and x['account_id']==r['account_id'] and x['collateral_id']!=r['collateral_id']),ZERO)
            if used+number(r['quantity'])>capacity:raise LedgerError('collateral_exceeds_pledged_holding')
        if kind=='receivable_payment':
            if r.get('cash_event_id'):
                event=get(db,'asset_events','event_id',r['cash_event_id'])
                if event['kind']!='interest' or event['effective_date']!=on or number(event['amount'])!=number(r['interest']) or (scope!='all' and event['owner_id']!=scope):raise LedgerError('receivable_cash_link_mismatch')
            claims=latest(entries(db,'receivables',on,scope),'claim_id')
            claim=next((x for x in claims if x['claim_id']==r['claim_id']),None)
            if not claim:raise LedgerError('receivable_required')
            paid=sum((number(x.get('principal','0')) for x in entries(db,table,on,scope) if x['claim_id']==r['claim_id'] and x['record_id']!=rid),ZERO)
            if paid+number(r.get('principal','0'))>number(claim['original_principal']):raise LedgerError('repayment_exceeds_principal')
        if kind=='loan_payment':
            contract=next(x for x in contracts if x['contract_id']==r['contract_id'])
            paid=sum((number(x.get('principal','0')) for x in entries(db,table,on,scope) if x['contract_id']==r['contract_id'] and x['record_id']!=rid),ZERO)
            if contract.get('principal') is None or paid+number(r.get('principal','0'))>number(contract['principal']):raise LedgerError('repayment_exceeds_principal')
        item=dict(record_id=rid,effective_date=on,scope=scope,payload=json.dumps(r,sort_keys=True),created_at=now())
        if kind in ('pledge_contract','collateral','rate','loan_payment'):item['contract_id']=ident(r['contract_id'])
        if kind in ('receivable','receivable_payment'):item['claim_id']=ident(r['claim_id'])
    db.execute('SAVEPOINT finance_record')
    try:
        result=immutable(db,table,'record_id',item)
        if not commit:db.execute('ROLLBACK TO finance_record')
        db.execute('RELEASE finance_record')
    except BaseException:db.execute('ROLLBACK TO finance_record');db.execute('RELEASE finance_record');raise
    return dict(status=result,committed=commit)

def apply_holdings(db,report):
    if not exists(db):return report
    for a in report['assets']:
        states=state_at(db,a['account_id'],a['lot_id'],report['as_of'])
        if not states:continue
        # Project only the selected owner fraction; never export unselected quantities.
        full=positions(db,report['as_of']).get((a['account_id'],a['lot_id']),{}).get('quantity',ZERO)
        stated=sum((number(s['quantity']) for s in states),ZERO)
        valid=stated==full
        fraction=number(a['quantity'])/full if full else ZERO
        a['holding_states']=[dict(s,quantity=text(number(s['quantity'])*fraction)) for s in states]
        restricted=sum((number(s['quantity'])*fraction for s in states if s['status']!='AVAILABLE'),ZERO)
        locked=min(number(a['quantity']),max(number(a['locked_quantity']),restricted)) if valid else number(a['quantity'])
        old_free=max(number(a['quantity'])-number(a['locked_quantity']),ZERO);free=max(number(a['quantity'])-locked,ZERO)
        if a['liquidatable_value'] is not None:a['liquidatable_value']=text(number(a['liquidatable_value'])*free/old_free) if old_free else '0'
        a['locked_quantity']=text(locked)
        if not valid:a['warnings'].append('持股狀態與最新庫存不符，待確認');report['warnings'].append({'instrument':a['name'],'reason':'持股狀態與最新庫存不符，待確認'})
    report['totals']['liquidatable_value']=text(sum((number(a['liquidatable_value']) for a in report['assets'] if a['liquidatable_value'] is not None),ZERO))
    return report

def accrued(contract,rates,payments,on):
    if not contract.get('verified') or not contract.get('history_complete'):return None
    start=date.fromisoformat(contract['start_date']);end=date.fromisoformat(on)
    if (end-start).days>36600:raise LedgerError('interest_period_limit')
    value=ZERO
    for offset in range(max(0,(end-start).days)):
        d=(start+timedelta(days=offset)).isoformat()
        rate=next((x for x in reversed(rates) if x['effective_date']<=d and x.get('verified')),None)
        if not rate:return None
        principal=number(contract['principal'])-sum((number(p.get('principal','0')) for p in payments if p['effective_date']<=d),ZERO)
        if principal<0:raise LedgerError('negative_loan_principal')
        value+=principal*number(rate['annual_rate'])/contract['interest_basis']
    return value

def summary(db,report):
    if not exists(db):return None
    on=report['as_of'];scope=report['scope_id'];assets=report['assets'];contracts=latest(entries(db,'pledge_contracts',on,scope),'contract_id')
    from .fin_core import exists as fin_exists,facts
    from .fin_debt import current_principal
    fin_rows=facts(db,None if scope=='all' else scope,on) if fin_exists(db) and scope!='unassigned' else []
    fin_contracts=[r for r in fin_rows if r['kind']=='debt_contract']
    mapped={r.get('legacy_contract_id') for r in fin_contracts}
    contracts=[r for r in contracts if r['contract_id'] not in mapped]
    result=[];known=ZERO;unknown=0;annual=ZERO;principal_known=ZERO;fin_loans=[]
    for c in contracts:
        cid=c['contract_id'];payments=[p for p in entries(db,'loan_payments',on,scope) if p['contract_id']==cid]
        rates=[r for r in entries(db,'loan_interest_history',on,scope) if r['contract_id']==cid]
        principal=number(c.get('principal'),True)
        outstanding=principal-sum((number(p.get('principal','0')) for p in payments),ZERO) if principal is not None else None
        interest=accrued(c,rates,payments,on);paid=sum((number(p.get('interest','0')) for p in payments),ZERO)
        payable=max(interest-paid,ZERO) if interest is not None else None
        annual+=sum((number(p.get('interest','0'))+number(p.get('fees','0')) for p in payments if p['effective_date'][:4]==on[:4]),ZERO)
        collateral=[];value=ZERO;collateral_known=True
        for col in latest([r for r in entries(db,'pledge_collateral',on,scope) if r['contract_id']==cid],'collateral_id'):
            a=next((a for a in assets if a['account_id']==col['account_id'] and a['lot_id']==col['lot_id']),None)
            q=number(col['quantity']);pledged=sum((number(s['quantity']) for s in (a or {}).get('holding_states',[]) if s['status']=='PLEDGED'),ZERO)
            valid=a and a['reference_price'] is not None and a['currency']=='TWD' and q<=pledged
            v=q*number(a['reference_price']) if valid else None
            if v is None:collateral_known=False
            else:value+=v
            collateral.append(dict(symbol=a['symbol'] if a else None,quantity=text(q),value=text(v),price_at=a.get('price_at',a.get('valuation_date')) if a else None,custodian=col.get('custodian')))
        if not collateral:collateral_known=False
        factor=number(c.get('collateral_factor'),True);threshold=number(c.get('call_ratio'),True)
        denominator=outstanding+(payable or ZERO) if outstanding is not None and c.get('include_interest') and payable is not None else outstanding if c.get('include_interest') is False else None
        ratio=value*factor/denominator if collateral_known and factor is not None and denominator and c.get('verified') else None
        trigger=denominator*threshold/(sum((number(x['quantity']) for x in collateral),ZERO)*factor) if ratio is not None and threshold and factor and len({x['symbol'] for x in collateral})==1 else None
        verified=c.get('verified') and outstanding is not None and payable is not None
        if c.get('verified') and outstanding is not None:principal_known+=outstanding
        if verified:known+=outstanding+payable
        else:unknown+=1
        result.append(dict(contract_id=cid,label=c.get('label','質押借款'),verified=bool(c.get('verified')),outstanding=text(outstanding),interest_accrued=text(interest),interest_paid=text(paid) if c.get('history_complete') else None,interest_payable=text(payable),collateral_value=text(value) if collateral_known else None,maintenance_ratio=text(ratio),trigger_price=text(trigger),collateral=collateral,rates=rates,maturity=c.get('maturity'),days_to_maturity=(date.fromisoformat(c['maturity'])-date.fromisoformat(on)).days if c.get('maturity') else None,scenarios=[dict(drop=str(p),collateral_value=text(value*(1-Decimal(p))),maintenance_ratio=text(ratio*(1-Decimal(p))) if ratio is not None else None) for p in ('0.1','0.2','0.3')] if collateral_known else []))
    for c in fin_contracts:
        own_rows=[r for r in fin_rows if r['owner_id']==c['owner_id']]
        from .liability_editor import profile
        c=profile(own_rows,c,on)
        principal=current_principal(own_rows,c['debt_id'],on)
        rates=[r for r in own_rows if r['kind']=='debt_rate' and r['debt_id']==c['debt_id'] and r.get('verified')]
        if c['currency']==report['base_currency'] and principal is not None:
            principal_known+=principal;known+=principal
        # A confirmed principal snapshot does not imply zero accrued charges.
        closed=any(r['kind']=='debt_close' and r['debt_id']==c['debt_id'] for r in own_rows)
        if not closed:unknown+=1
        fin_loans.append(dict(owner_id=c['owner_id'],debt_id=c['debt_id'],label=c.get('label','貸款'),currency=c['currency'],principal=text(principal),rate=rates[-1]['rate'] if rates else None,rate_date=rates[-1]['date'] if rates else None,maturity=c.get('maturity')))
    observed=[g for owner in (report.get('analytics',{}).get('personal_finance') or {}).get('owners',[]) for g in owner.get('financing',[]) if g.get('observed_ratio') is not None]
    observed_ratio=observed[0]['observed_ratio'] if len(observed)==1 else None
    observed_at=observed[0]['observed_at'] if len(observed)==1 else None
    claims=[];claim_value=ZERO;claim_missing=0;received=ZERO
    for c in latest(entries(db,'receivables',on,scope),'claim_id'):
        payments=[p for p in entries(db,'receivable_payments',on,scope) if p['claim_id']==c['claim_id']]
        outstanding=number(c['original_principal'])-sum((number(p.get('principal','0')) for p in payments),ZERO)
        impairment=number(c.get('impairment'),True)
        value=outstanding*(1-impairment) if c.get('verified') and impairment is not None else None
        if c.get('linked_lot'):value=None # Explicit reconciliation needed; don't count the same asset twice.
        elif value is not None:claim_value+=value
        else:claim_missing+=1
        paid=sum((number(p.get('interest','0')) for p in payments),ZERO)
        received+=sum((number(p.get('interest','0')) for p in payments if p['effective_date'][:4]==on[:4] and not p.get('cash_event_id')),ZERO)
        claims.append(dict(claim_id=c['claim_id'],borrower=c['borrower'],original_principal=c['original_principal'],outstanding=text(outstanding),conservative_value=text(value),impairment=c.get('impairment'),interest_receivable=c.get('interest_receivable'),interest_received=text(paid) if c.get('history_complete') else None,overdue=bool(c.get('due_date') and c['due_date']<on and outstanding>0),funding_source=c.get('funding_source'),annual_rate=c.get('annual_rate'),fees=text(sum((number(p.get('fees','0')) for p in payments),ZERO)),linked_lot=c.get('linked_lot')))
    settings=entries(db,'finance_settings',on,scope);settings=settings[-1] if settings else {}
    liabilities=text(known) if settings.get('liabilities_complete') and not unknown else None
    u=report.get('analytics',{}).get('unified',{});base=number(u.get('total_value'),True)
    if base is None and settings.get('assets_complete') and not report['totals']['excluded_asset_count']:base=number(report['totals']['priced_assets'])
    total=base+claim_value if base is not None and not claim_missing else None
    return dict(fin_loans=fin_loans,confirmed_principal=text(principal_known) if fin_contracts else None,observed_maintenance_ratio=observed_ratio,observed_maintenance_at=observed_at,as_of=on,total_assets=text(total),priced_assets=text(number(report['totals']['priced_assets'])+claim_value),total_liabilities=liabilities,confirmed_liabilities=text(known),unverified_contracts=unknown,net_assets=text(total-number(liabilities)) if total is not None and liabilities is not None else None,liquidatable_assets=None if u.get('missing_symbols') else report['totals']['liquidatable_value'],annual_funding_cost=text(annual) if settings.get('funding_cost_complete') else None,receivable_annual_received=text(received),contracts=result,receivables=claims,liabilities_complete=bool(settings.get('liabilities_complete')))
