"""Shared finance posting boundary. One writer lock is held by CLI callers.
Evidence, observations and approved balanced facts live in the existing ledger.
"""
import hashlib,json,sqlite3,uuid
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from .model import number,text,day,ident,today
from .sync_core import LedgerError,now,ensure_account
ZERO=Decimal(0)
KINDS={'ctbc_observation','ctbc_source','ctbc_transfer_match','account','account_update','deposit_snapshot','bank_in','bank_out','transfer_out','transfer_in','expense','card_charge','card_payment','investment_settlement','borrow','lend','principal_received','payroll','salary_receipt','salary_match','net_salary_reclass','debt_contract','debt_profile','card_balance','debt_balance','debt_rate','debt_due','debt_payment','debt_allocate','debt_draw','debt_close','refinance','trust_statement','trust_contribution','trust_entitlement','trust_buy','trust_dividend','trust_unlock','trust_transfer_out','trust_transfer_in','reserve','journal'}

def encode(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def digest(x):return hashlib.sha256(encode(x).encode()).hexdigest()
def money(v):
    if isinstance(v,float) or isinstance(v,bool):raise LedgerError('fin_exact_decimal_required')
    return number(v)
def signed(v):
    if isinstance(v,float) or isinstance(v,bool):raise LedgerError('fin_exact_decimal_required')
    return number(v,signed=True)
def exists(db):return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='fin_meta'").fetchone())
def revision(db):return db.execute('SELECT revision FROM fin_meta WHERE id=1').fetchone()[0]
def facts(db,owner=None,on=None):
    sql='SELECT e.* FROM fin_events e WHERE e.reversal_of IS NULL AND NOT EXISTS(SELECT 1 FROM fin_events r WHERE r.reversal_of=e.event_id)'
    args=[]
    if owner:sql+=' AND e.owner_id=?';args.append(owner)
    if on:sql+=' AND e.event_date<=?';args.append(on)
    return [json.loads(r['payload']) for r in db.execute(sql+' ORDER BY e.event_date,e.rowid',args)]
def lookup(db,owner,kind,key,value,on=None):
    rows=[r for r in facts(db,owner,on) if r['kind']==kind and r.get(key)==value]
    return rows[-1] if rows else None

def account(db,aid,owner,currency):
    r=db.execute('SELECT * FROM fin_accounts WHERE account_id=?',(aid,)).fetchone()
    if not r or r['owner_id']!=owner or r['currency']!=currency:raise LedgerError('fin_account_owner_currency')
    return json.loads(r['payload'])
def semantic(r):
    if r.get('kind')=='ctbc_observation':return dict(kind=r['kind'],owner_id=r['owner_id'],account_id=r['account_id'],currency=r['currency'],identity=r['data']['identity'],occurrence=r['data']['occurrence'],content_hash=r['data']['content_hash'])
    return {k:v for k,v in r.items() if k not in ('event_id','evidence','duplicate_of','distinct_confirmed','replaces')}
def normalized(r):
    r=dict(r);r['event_id']=ident(r['event_id']);r['owner_id']=ident(r['owner_id'])
    from .fin_refinance import KINDS as REFINANCE_KINDS
    from .bank import KINDS as BANK_KINDS
    if r['kind'] not in KINDS | REFINANCE_KINDS | BANK_KINDS:raise LedgerError('fin_kind_invalid')
    r['date']=day(r['date']);r['bank_date']=day(r.get('bank_date',r['date']));r['period']=r.get('period',r['date'][:7]);day(r['period']+'-01')
    r['currency']=r.get('currency','TWD')
    if len(r['currency'])!=3 or not r['currency'].isalpha() or not r['currency'].isupper():raise LedgerError('fin_currency_invalid')
    # Explicit identity, never amount-only deduplication.
    if r.get('bank_id') and not r.get('account_id'):raise LedgerError('fin_bank_identity_account_required')
    return r

def compile_event(db,r):
    """Validate a fact and produce signed debit-positive, credit-negative lines."""
    owner=r['owner_id'];currency=r['currency'];kind=r['kind'];aid=r.get('account_id');on=r['date'];out=[]
    if not db.execute('SELECT 1 FROM parties WHERE party_id=?',(owner,)).fetchone():raise LedgerError('fin_owner_required')
    def line(category,value,bank=None):
        value=signed(str(value))
        if value:out.append(dict(category=category,amount=text(value),account_id=bank,currency=currency))
    def cash(value,bank=aid):
        account(db,bank,owner,currency);line('deposit',value,bank)
    def amt(key='amount'):return money(r[key])
    from .fin_refinance import KINDS as REFINANCE_KINDS, compile_record
    if kind in REFINANCE_KINDS:
        return compile_record(db,r)
    from .bank import KINDS as BANK_KINDS,validate as validate_bank
    if kind in BANK_KINDS:return validate_bank(db,r)
    if kind.startswith('ctbc_'):
        from .ctbc_import import validate_record
        return validate_record(db,r)
    if kind in ('account','account_update'):
        if r.get('mode','transactions') not in ('transactions','monthly','pocket','disabled'):raise LedgerError('fin_account_mode')
        if r.get('ownership') not in ('self','family','custody','unknown'):raise LedgerError('fin_ownership_required')
        if r.get('account_type','bank') not in ('bank','broker','trust','card','receivable'):raise LedgerError('fin_account_type')
        if kind=='account_update':account(db,aid,owner,currency)
        elif db.execute('SELECT 1 FROM fin_accounts WHERE account_id=?',(aid,)).fetchone():raise LedgerError('fin_account_exists')
        return out
    if aid:account(db,aid,owner,currency)
    if kind=='card_balance':
        ident(r['card_id']);amt('principal')
        for old in facts(db,owner):
            if old['kind']=='card_balance' and old['currency']==currency and old['card_id']!=r['card_id'] and (old['card_id'].startswith(r['card_id']+':') or r['card_id'].startswith(old['card_id']+':')):raise LedgerError('liability_card_snapshot_overlap')
        if r.get('verified') is not True or not isinstance(r.get('label'),str) or not r['label'].strip():raise LedgerError('fin_confirmation_required')
        if type(r.get('closed')) is not bool or r['closed'] and amt('principal')!=0:raise LedgerError('liability_closed_requires_zero')
    elif kind in ('deposit_snapshot','debt_balance'):
        amt('balance' if kind=='deposit_snapshot' else 'principal')
        if kind=='debt_balance' and not lookup(db,owner,'debt_contract','debt_id',r['debt_id']):raise LedgerError('fin_debt_required')
        if r.get('available') is not None:amt('available')
        if type(r.get('verified')) is not bool:raise LedgerError('fin_confirmation_required')
    elif kind in ('bank_in','salary_receipt'):
        cash(amt());line('unidentified_inflow',-amt())
    elif kind=='bank_out':cash(-amt());line('unallocated_payment',amt())
    elif kind=='net_salary_reclass':
        # Only a previously posted net-income recognition can be corrected this way.
        old=db.execute('SELECT payload FROM fin_events WHERE event_id=?',(r['related_event_id'],)).fetchone()
        if not old or json.loads(old[0])['owner_id']!=owner:raise LedgerError('fin_related_event_required')
        recognized=sum((-signed(x[0]) for x in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='salary_income'",(r['related_event_id'],))),ZERO)
        original=json.loads(old[0]);deposit=sum((signed(x[0]) for x in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='deposit'",(r['related_event_id'],))),ZERO)
        if amt()!=recognized or recognized<=0 or deposit!=recognized or original.get('amount')!=r['amount'] or not original.get('account_id'):raise LedgerError('fin_net_salary_recognition_mismatch')
        if lookup(db,owner,kind,'related_event_id',r['related_event_id']):raise LedgerError('fin_already_reclassified')
        line('salary_income',amt());line('unidentified_inflow',-amt())
    elif kind in ('transfer_out','transfer_in'):
        transfer=ident(r['transfer_id']);line('transfer:'+transfer,amt() if kind=='transfer_out' else -amt());cash(-amt() if kind=='transfer_out' else amt())
        peers=[p for p in facts(db,owner) if p['kind'] in ('transfer_out','transfer_in') and p['transfer_id']==transfer]
        if any(p['kind']==kind or money(p['amount'])!=amt() or p['currency']!=currency or p['account_id']==aid for p in peers):raise LedgerError('fin_transfer_mismatch')
        fee=money(r.get('fee','0'))
        if fee:cash(-fee);line('expense:fees',fee)
    elif kind=='expense':cash(-amt());line('expense:'+ident(r.get('category','unclassified')),amt())
    elif kind=='card_charge':line('expense:'+ident(r.get('category','purchase')),amt());line('card:'+ident(r['card_id'])+(':'+ident(r['card_bucket']) if r.get('card_bucket') else ''),-amt())
    elif kind=='card_payment':cash(-amt());line('card:'+ident(r['card_id'])+(':'+ident(r['card_bucket']) if r.get('card_bucket') else ''),amt())
    elif kind=='investment_settlement':
        old=db.execute('SELECT * FROM asset_events WHERE event_id=?',(r['trade_event_id'],)).fetchone()
        if not old or old['owner_id']!=owner or old['currency']!=currency:raise LedgerError('fin_trade_link_required')
        if lookup(db,owner,kind,'trade_event_id',r['trade_event_id']):raise LedgerError('fin_trade_already_settled')
        cash(-amt());line('investment_settlement:'+r['trade_event_id'],amt())
    elif kind in ('borrow','lend','principal_received'):
        if kind=='borrow':
            contract=lookup(db,owner,'debt_contract','debt_id',r['debt_id'])
            if not contract or contract['currency']!=currency:raise LedgerError('fin_debt_required')
            cash(amt());line('debt:'+ident(r['debt_id']),-amt())
        elif kind=='lend':cash(-amt());line('receivable:'+ident(r['claim_id']),amt())
        else:
            cash(amt()+money(r.get('interest','0')));line('receivable:'+ident(r['claim_id']),-amt());line('interest_income',-money(r.get('interest','0')))
    elif kind=='payroll':
        gross=amt('gross');net=amt('net');contrib=money(r.get('self_contribution','0'));deductions=r.get('deductions',[])
        total=sum((money(x['amount']) for x in deductions),ZERO)
        if gross!=net+contrib+total:raise LedgerError('fin_payroll_unbalanced')
        ident(r['employer']);ident(r['payroll_id'])
        if lookup(db,owner,kind,'payroll_id',r['payroll_id']):raise LedgerError('fin_payroll_exists')
        line('salary_receivable:'+r['payroll_id'],net);line('trust_transit',contrib)
        for d in deductions:line('deduction:'+ident(d['category']),money(d['amount']))
        line('salary_income',-gross)
    elif kind=='salary_match':
        payroll=lookup(db,owner,'payroll','payroll_id',r['payroll_id'])
        receipt=next((p for p in facts(db,owner) if p['event_id']==r['receipt_id'] and (p['kind'] in ('salary_receipt','bank_in') or (p['kind']=='journal' and lookup(db,owner,'net_salary_reclass','related_event_id',p['event_id'])))),None)
        if not payroll or not receipt or payroll.get('account_id')!=receipt.get('account_id') or payroll['currency']!=currency or receipt['currency']!=currency:raise LedgerError('fin_salary_pair_required')
        if payroll['employer']!=r['employer']:raise LedgerError('fin_salary_employer_mismatch')
        if abs((__import__('datetime').date.fromisoformat(payroll['bank_date'])-__import__('datetime').date.fromisoformat(receipt['bank_date'])).days)>int(r.get('date_window',45)):raise LedgerError('fin_salary_date_window')
        if any(r['receipt_id'] in p.get('bank_flow_ids',[]) or p.get('bank_flow_id')==r['receipt_id'] for p in facts(db,owner)):raise LedgerError('fin_bank_flow_already_allocated')
        matches=[p for p in facts(db,owner) if p['kind']=='salary_match']
        used=sum((money(p['amount']) for p in matches if p['payroll_id']==r['payroll_id']),ZERO)
        received=sum((money(p['amount']) for p in matches if p['receipt_id']==r['receipt_id']),ZERO)
        if used+amt()>money(payroll['net']) or received+amt()>money(receipt['amount']):raise LedgerError('fin_salary_overmatched')
        confirmed=lookup(db,owner,'net_salary_confirm','receipt_id',r['receipt_id'])
        line('salary_income' if confirmed else 'unidentified_inflow',amt());line('salary_receivable:'+r['payroll_id'],-amt())
    elif kind.startswith('debt_') or kind=='refinance':
        did=ident(r['debt_id']);contract=lookup(db,owner,'debt_contract','debt_id',did)
        if kind=='debt_contract':
            if contract:raise LedgerError('fin_debt_exists')
            if r.get('relationship_id'):
                group=lookup(db,owner,'financing_group','relationship_id',r['relationship_id'],on)
                if not group or group['currency']!=currency:raise LedgerError('fin_financing_relationship_required')
            if r.get('method') not in ('annuity','equal_principal','interest_only','custom','unknown'):raise LedgerError('fin_repayment_method')
            for k in ('start','maturity','next_due'):
                if r.get(k):day(r[k])
            if r.get('terms') is not None and not 1<=int(r['terms'])<=1200:raise LedgerError('fin_terms_invalid')
            if r.get('regular_payment') is not None:amt('regular_payment')
            if r.get('basis') not in (None,'monthly','actual365','actual360'):raise LedgerError('fin_interest_basis')
            if r.get('rounding','half_up') not in ('half_up','down','half_even'):raise LedgerError('fin_rounding')
            if r.get('quantum','1') not in ('1','0.01'):raise LedgerError('fin_money_precision')
        else:
            if not contract or contract['currency']!=currency:raise LedgerError('fin_debt_required')
            if kind=='debt_profile':
                from .liabilities import CATEGORIES
                if r.get('liability_category') not in dict(CATEGORIES) or not r.get('label'):raise LedgerError('liability_label_category_required')
                if r.get('maturity'):day(r['maturity'])
                if r.get('regular_payment') is not None:amt('regular_payment')
            elif kind=='debt_rate':
                if r.get('known_on'):day(r['known_on'])
                if type(r.get('verified')) is not bool:raise LedgerError('fin_confirmation_required')
                if amt('rate')>1 or r.get('basis_date') not in ('effective','observed'):raise LedgerError('fin_rate_invalid')
            elif kind=='debt_due':
                day(r['due_date']);ident(r['due_id'])
                if lookup(db,owner,kind,'due_id',r['due_id']):raise LedgerError('fin_due_exists')
                if amt('total')!=amt('principal')+amt('interest')+amt('fees'):raise LedgerError('fin_due_components')
            elif kind in ('debt_payment','debt_allocate'):
                from .fin_debt import current_principal
                total=ZERO;principal=ZERO;within={}
                for allocation in r['allocations']:
                    due=lookup(db,owner,'debt_due','due_id',allocation['due_id'])
                    if not due or due['debt_id']!=did:raise LedgerError('fin_due_required')
                    prior=[a for p in facts(db,owner) if p['kind'] in ('debt_payment','debt_allocate','refinance_settlement') for a in p.get('allocations',[]) if a['due_id']==allocation['due_id']]
                    for key in ('principal','interest','fees'):
                        val=money(allocation[key]);pair=(allocation['due_id'],key);used=sum((money(a[key]) for a in prior),ZERO)+within.get(pair,ZERO);within[pair]=within.get(pair,ZERO)+val
                        if used+val>money(due[key]):raise LedgerError('fin_allocation_exceeds_due')
                        line('debt:'+did if key=='principal' else 'expense:'+key,val);total+=val
                        if key=='principal':principal+=val
                balance=current_principal(facts(db,owner),did,on)
                anchors=[p for p in facts(db,owner,on) if p['kind']=='debt_balance' and p['debt_id']==did and p.get('verified')]
                covered=bool(anchors and r['bank_date']<=max(p['date'] for p in anchors))
                if balance is None or (not covered and principal>balance):raise LedgerError('fin_principal_unconfirmed_or_exceeded')
                if total!=amt():raise LedgerError('fin_payment_components')
                if kind=='debt_payment':cash(-total)
                else:
                    if any(r['payment_id'] in p.get('bank_flow_ids',[]) or p.get('bank_flow_id')==r['payment_id'] for p in facts(db,owner)):raise LedgerError('fin_bank_flow_already_allocated')
                    payment=next((p for p in facts(db,owner) if p['event_id']==r['payment_id'] and p['kind']=='bank_out'),None)
                    used=sum((money(p['amount']) for p in facts(db,owner) if p['kind']=='debt_allocate' and p['payment_id']==r['payment_id']),ZERO)
                    if not payment or payment['currency']!=currency or used+total>money(payment['amount']):raise LedgerError('fin_payment_link')
                    if payment['bank_date']>on or payment['bank_date']!=r['bank_date']:raise LedgerError('fin_original_payment_date_required')
                    line('unallocated_payment',-total)
            elif kind=='debt_draw':cash(amt());line('debt:'+did,-amt())
            elif kind=='debt_close':
                from .fin_debt import current_principal,outstanding_dues
                fs=facts(db,owner)
                if current_principal(fs,did,on)!=0 or outstanding_dues(fs,did,on)!=0 or not r.get('settlement_evidence') or r.get('final_charges_verified') is not True:raise LedgerError('fin_settlement_evidence_required')
            elif kind=='refinance':
                if not lookup(db,owner,'debt_close','debt_id',did) or not lookup(db,owner,'debt_contract','debt_id',r['new_debt_id']):raise LedgerError('fin_refinance_closure_required')
    elif kind.startswith('trust_'):
        if not aid:raise LedgerError('fin_trust_account_required')
        if kind=='trust_statement':
            # Cash/unit reconciliation is independent from ownership recognition.
            for key in ('opening_cash','contributions','dividends','purchase_amount','fees','cash_out','closing_cash','opening_quantity','bought','bonus','sold','transferred','closing_quantity'):amt(key)
            cash_expected=amt('opening_cash')+amt('contributions')+amt('dividends')-amt('purchase_amount')-amt('fees')-amt('cash_out')
            quantity=amt('opening_quantity')+amt('bought')+amt('bonus')-amt('sold')-amt('transferred')
            if cash_expected!=amt('closing_cash') or quantity!=amt('closing_quantity'):raise LedgerError('fin_trust_statement_difference')
        elif kind=='trust_contribution':
            payroll=lookup(db,owner,'payroll','payroll_id',r['payroll_id'])
            used=sum((money(p['amount']) for p in facts(db,owner) if p['kind']==kind and p['payroll_id']==r['payroll_id']),ZERO)
            if not payroll or payroll['currency']!=currency or used+amt()>money(payroll.get('self_contribution','0')):raise LedgerError('fin_trust_contribution_payroll')
            line('trust_cash:'+aid,amt());line('trust_transit',-amt())
        elif kind=='trust_entitlement':
            ident(r['entitlement_id'])
            if r.get('rights') not in ('unknown','conditional','vested'):raise LedgerError('fin_trust_rights')
            prior=lookup(db,owner,kind,'entitlement_id',r['entitlement_id'])
            if prior and prior.get('rights')=='vested':raise LedgerError('fin_benefit_already_recognized')
            if r['rights']=='vested':line('trust_cash:'+aid,amt());line('employee_benefit',-amt())
        elif kind=='trust_buy':
            if not r.get('trade_evidence') or not r.get('overlap_checked'):raise LedgerError('fin_trust_trade_evidence_required')
            ident(r['lot_id']);ident(r['symbol']);amt('quantity')
            if r.get('acquired_on') is not None:day(r['acquired_on'])
            elif not (r.get('date_basis')=='source_interval_end' and day(r['acquisition_start'])<=day(r['acquisition_end'])==on):raise LedgerError('fin_acquisition_interval_required')
            if amt('quantity')<=0 or r.get('rights') not in ('vested','conditional','unknown'):raise LedgerError('fin_trust_rights_quantity')
            if lookup(db,owner,kind,'lot_id',r['lot_id']) or db.execute('SELECT 1 FROM lots WHERE lot_id=?',(r['lot_id'],)).fetchone():raise LedgerError('fin_trust_lot_overlap')
            if r.get('funding'):
                used={};total=ZERO
                for item in r['funding']:
                    source=next((p for p in facts(db,owner) if p['event_id']==item['event_id']),None)
                    value=money(item['amount'])
                    if not source or source['account_id']!=aid or source['currency']!=currency or source['kind'] not in ('trust_contribution','trust_entitlement','trust_dividend') or (source['kind']=='trust_entitlement' and source.get('rights')!='vested'):raise LedgerError('fin_trust_funding_source')
                    prior=sum((money(a['amount']) for p in facts(db,owner) if p['kind']=='trust_buy' for a in p.get('funding',[]) if a['event_id']==item['event_id']),ZERO)
                    used[item['event_id']]=used.get(item['event_id'],ZERO)+value
                    if prior+used[item['event_id']]>money(source['amount']):raise LedgerError('fin_trust_funding_exceeded')
                    total+=value
                if total!=amt()+amt('fees'):raise LedgerError('fin_trust_funding_total')
            if r['rights']=='vested':line('trust_investment:'+r['lot_id'],amt()+amt('fees'));line('trust_cash:'+aid,-amt()-amt('fees'))
        elif kind=='trust_dividend':line('trust_cash:'+aid,amt());line('dividend_income',-amt())
        elif kind=='trust_unlock':
            lot=lookup(db,owner,'trust_buy','lot_id',r['lot_id']);q=amt('quantity')
            unlocked=sum((money(p['quantity']) for p in facts(db,owner) if p['kind']=='trust_unlock' and p['lot_id']==r['lot_id']),ZERO)
            if not lot or lot.get('rights')!='vested' or unlocked+q>money(lot['quantity']):raise LedgerError('fin_unlock_exceeds_quantity')
            if aid!=lot['account_id'] or (lot.get('unlock_on') and on<day(lot['unlock_on'])):raise LedgerError('fin_unlock_account_or_date')
        else:
            lot=lookup(db,owner,'trust_buy','lot_id',r['lot_id']);q=amt('quantity');tid=ident(r['transfer_id'])
            if not lot:raise LedgerError('fin_trust_lot_required')
            if kind=='trust_transfer_out':
                if aid!=lot['account_id']:raise LedgerError('fin_trust_transfer_source_account')
                sent=sum((money(p['quantity']) for p in facts(db,owner) if p['kind']==kind and p['lot_id']==r['lot_id']),ZERO)
                unlocked=sum((money(p['quantity']) for p in facts(db,owner) if p['kind']=='trust_unlock' and p['lot_id']==r['lot_id']),ZERO)
                if sent+q>unlocked or lookup(db,owner,kind,'transfer_id',tid):raise LedgerError('fin_transfer_exceeds_unlocked')
                cost=(money(lot['amount'])+money(lot['fees']))*q/money(lot['quantity']);line('trust_transfer:'+tid,cost);line('trust_investment:'+r['lot_id'],-cost)
            else:
                sent=lookup(db,owner,'trust_transfer_out','transfer_id',tid)
                if not sent or sent['lot_id']!=r['lot_id'] or money(sent['quantity'])!=q or lookup(db,owner,kind,'transfer_id',tid):raise LedgerError('fin_trust_transfer_mismatch')
                cost=(money(lot['amount'])+money(lot['fees']))*q/money(lot['quantity'])
                if lot.get('stock_mode')=='create':
                    if aid==lot['account_id'] or not r.get('overlap_checked'):raise LedgerError('fin_transfer_account_overlap')
                    target_lot=r['lot_id']
                else:
                    existing=db.execute('SELECT * FROM lots WHERE lot_id=?',(r['existing_lot_id'],)).fetchone()
                    if not existing or not r.get('overlap_checked') or existing['acquired_on']!=lot['acquired_on']:raise LedgerError('fin_broker_lot_mapping_required')
                    from .model import positions,cost_state,ownership
                    held=positions(db,on).get((aid,r['existing_lot_id']),{})
                    cost=(money(lot['amount'])+money(lot['fees']))*q/money(lot['quantity'])
                    basis=cost_state(db,r['existing_lot_id'],on)
                    instrument=db.execute('SELECT symbol,currency FROM instruments WHERE instrument_id=?',(existing['instrument_id'],)).fetchone()
                    allocated=ownership(db,r['existing_lot_id'],on).get(owner,{}).get('quantity',ZERO)
                    if held.get('quantity',ZERO)<q or allocated<q or basis['remaining_cost'] is None or basis['quantity']<=0 or basis['remaining_cost']*q/basis['quantity']!=cost or instrument['symbol']!=lot['symbol'] or instrument['currency']!=currency:raise LedgerError('fin_broker_lot_quantity_cost')
                    target_lot=r['existing_lot_id']
                line('investment_link:'+target_lot,cost);line('trust_transfer:'+tid,-cost)
    elif kind=='reserve':
        day(r['due_date']);amt();ident(r['reserve_id'])
        if r.get('availability_deducted') not in (True,False,None):raise LedgerError('fin_reserve_state')
    elif kind=='journal':
        for x in r['lines']:
            if x.get('account_id'):account(db,x['account_id'],owner,currency)
            line(ident(x['category']),signed(x['amount']),x.get('account_id'))
    if sum((signed(x['amount']) for x in out),ZERO)!=0:raise LedgerError('fin_unbalanced_journal')
    return out

def _apply(db,records,batch):
    results=[]
    for raw in records:
        r=normalized(raw);eid=r['event_id'];existing=db.execute('SELECT * FROM fin_events WHERE event_id=?',(eid,)).fetchone()
        identity=digest([r['account_id'],r['bank_id']]) if r.get('bank_id') else None
        same=db.execute('SELECT * FROM fin_events WHERE identity_key=?',(identity,)).fetchone() if identity else None
        target=existing or same
        if r.get('duplicate_of'):
            target=db.execute('SELECT * FROM fin_events WHERE event_id=?',(r['duplicate_of'],)).fetchone()
            if not target or target['owner_id']!=r['owner_id']:raise LedgerError('fin_duplicate_target')
            old=json.loads(target['payload'])
            if any(old.get(k)!=r.get(k) for k in ('account_id','currency','kind','amount')):raise LedgerError('fin_duplicate_mismatch')
        if target:
            if not r.get('duplicate_of') and semantic(json.loads(target['payload']))!=semantic(r):raise LedgerError('fin_identity_conflict')
            actual=target['event_id'];lines=[];status='duplicate'
        else:
            if not identity and r.get('amount') is not None and r['kind'] in ('bank_in','bank_out','salary_receipt','expense') and not r.get('distinct_confirmed'):
                peers=[p for p in facts(db,r['owner_id']) if p['kind']==r['kind'] and p.get('account_id')==r.get('account_id') and p.get('amount')==r['amount'] and abs((__import__('datetime').date.fromisoformat(p['bank_date'])-__import__('datetime').date.fromisoformat(r['bank_date'])).days)<=3]
                if peers:raise LedgerError('fin_ambiguous_match_requires_resolution')
            if r.get('replaces'):
                old=db.execute('SELECT * FROM fin_events WHERE event_id=?',(r['replaces'],)).fetchone()
                if not old or old['owner_id']!=r['owner_id'] or old['reversal_of'] or db.execute('SELECT 1 FROM fin_events WHERE reversal_of=?',(r['replaces'],)).fetchone():raise LedgerError('fin_correction_target')
                if old['kind'] in ('account','account_update'):raise LedgerError('fin_account_correction_not_supported')
                if old['kind'].startswith(('trust_','ctbc_')):raise LedgerError('fin_trust_correction_requires_linked_review')
                if old['currency']!=r['currency']:raise LedgerError('fin_correction_currency')
                old_payload=json.loads(old['payload'])
                dependent_keys=['related_event_id','receipt_id','payment_id','intent_id','candidate_id','approval_event_id','bank_flow_id','canonical_event_id','source_event_id']
                if any(r['replaces'] in p.get('bank_flow_ids',[]) + p.get('canonical_event_ids',[]) for p in facts(db,r['owner_id'])):raise LedgerError('fin_correction_has_dependents')
                if any(p.get(k)==r['replaces'] for p in facts(db,r['owner_id']) for k in dependent_keys):raise LedgerError('fin_correction_has_dependents')
                for key in ('payroll_id','lot_id','debt_id','relationship_id'):
                    if old['kind'] in ('payroll','trust_buy','debt_contract','financing_group') and old_payload.get(key) and any(p['event_id']!=old['event_id'] and p.get(key)==old_payload[key] for p in facts(db,r['owner_id'])):raise LedgerError('fin_correction_has_dependents')
                rev=eid+'-reversal';payload=dict(r,kind='reversal')
                db.execute('INSERT INTO fin_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(rev,'reversal',r['owner_id'],old['event_date'],old['bank_date'],old['period'],old['currency'],None,encode(payload),batch,r['replaces'],now()))
                for line in db.execute('SELECT * FROM fin_entries WHERE event_id=?',(r['replaces'],)).fetchall():
                    db.execute('INSERT INTO fin_entries VALUES(?,?,?,?,?,?)',(rev,line['line_no'],line['account_id'],line['category'],text(-signed(line['amount'])),line['currency']))
            lines=compile_event(db,r)
            if r['kind']=='account':
                if not db.execute('SELECT 1 FROM accounts WHERE account_id=?',(r['account_id'],)).fetchone():
                    db.execute('INSERT INTO accounts(account_id,broker,alias,created_at) VALUES(?,?,?,?)',(ident(r['account_id']),'offline',r.get('alias','財務帳戶'),now()))
                db.execute('INSERT INTO fin_accounts VALUES(?,?,?,?)',(r['account_id'],r['owner_id'],r['currency'],encode(r)))
            elif r['kind']=='account_update':
                db.execute('UPDATE fin_accounts SET payload=? WHERE account_id=?',(encode(r),r['account_id']))
            from .fin_trust import sync as sync_trust
            sync_trust(db,r)
            db.execute('INSERT INTO fin_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(eid,r['kind'],r['owner_id'],r['date'],r['bank_date'],r['period'],r['currency'],identity,encode(r),batch,None,now()))
            for i,x in enumerate(lines):db.execute('INSERT INTO fin_entries VALUES(?,?,?,?,?,?)',(eid,i,x['account_id'],x['category'],x['amount'],x['currency']))
            actual=eid;status='new'
        for e in r.get('evidence',[]):
            evid=digest([e.get('mailbox'),e.get('message_id'),e.get('attachment'),e.get('source'),e.get('reference')]) if any(e.get(k) for k in ('message_id','reference')) else e['sha256']
            old=db.execute('SELECT sha256 FROM fin_evidence WHERE evidence_id=?',(evid,)).fetchone()
            if old and old[0]!=e['sha256']:raise LedgerError('fin_evidence_changed')
            db.execute('INSERT OR IGNORE INTO fin_evidence VALUES(?,?,?,?)',(evid,e['sha256'],e['source'],encode(e)))
            db.execute('INSERT OR IGNORE INTO fin_event_evidence VALUES(?,?)',(actual,evid))
        results.append(dict(event_id=actual,status=status,lines=lines))
    from .fin_refinance import validate_state
    validate_state(db)
    return results

def prepare(db,records,clock=None):
    if not exists(db):raise LedgerError('fin_explicit_upgrade_required')
    normalized_records=[normalized(r) for r in records]
    if not 0<len(normalized_records)<=1000:raise LedgerError('fin_batch_limit')
    clock=clock or datetime.now(timezone.utc);bid=uuid.uuid4().hex;base=revision(db);checksum=digest(normalized_records);expiry=(clock+timedelta(hours=24)).isoformat()
    clone=sqlite3.connect(':memory:');clone.row_factory=sqlite3.Row;db.backup(clone);clone.execute('PRAGMA foreign_keys=ON')
    values=(bid,checksum,base,expiry,encode(normalized_records),'prepared',clock.isoformat())
    try:
        clone.execute('INSERT INTO fin_batches VALUES(?,?,?,?,?,?,?)',values)
        result=_apply(clone,normalized_records,bid)
    finally:clone.close()
    with db:db.execute('INSERT INTO fin_batches VALUES(?,?,?,?,?,?,?)',values)
    return dict(batch_id=bid,content_hash=checksum,base_revision=base,expires_at=expiry,preview=result,posted=False)

def approve(db,batch,checksum,clock=None):
    clock=clock or datetime.now(timezone.utc)
    try:
        db.execute('BEGIN IMMEDIATE')
        b=db.execute('SELECT * FROM fin_batches WHERE batch_id=?',(batch,)).fetchone()
        if not b or b['content_hash']!=checksum or digest(json.loads(b['payload']))!=checksum:raise LedgerError('fin_approval_hash')
        if b['status']=='committed':db.rollback();return dict(status='already_committed',revision=revision(db))
        if b['base_revision']!=revision(db) or datetime.fromisoformat(b['expires_at'])<=clock:raise LedgerError('fin_approval_stale')
        records=json.loads(b['payload']);result=_apply(db,records,batch);rev=revision(db)+1
        db.execute('UPDATE fin_meta SET revision=? WHERE id=1',(rev,));db.execute("UPDATE fin_batches SET status='committed' WHERE batch_id=?",(batch,));db.execute('INSERT INTO fin_approvals VALUES(?,?,?,?)',(batch,checksum,clock.isoformat(),rev))
        from .fin_report import report
        affected=[r['date'] for r in records]
        for r in records:
            if r.get('replaces'):affected.append(db.execute('SELECT event_date FROM fin_events WHERE event_id=?',(r['replaces'],)).fetchone()[0])
            if r['kind']=='debt_allocate':affected.append(r['bank_date'])
        earliest=min(affected)
        for owner in {r['owner_id'] for r in records}:
            dates={today()}|{r[0] for r in db.execute('SELECT DISTINCT day FROM fin_snapshots WHERE owner_id=? AND day>=?',(owner,earliest))}
            for on in sorted(dates):
                old=db.execute('SELECT payload FROM fin_snapshots WHERE owner_id=? AND day=? ORDER BY revision DESC LIMIT 1',(owner,on)).fetchone()
                db.execute('INSERT INTO fin_snapshots VALUES(?,?,?,?,?)',(owner,on,rev,encode(report(db,owner,on)),old[0] if old else None))
        db.commit();return dict(status='committed',revision=rev,events=result)
    except BaseException:db.rollback();raise
