"""Owner-filtered FIN read model. No credentials, raw documents or bank identifiers."""
import json
from datetime import date,timedelta
from .fin_core import facts,exists,money,signed,ZERO
from .model import text
from .fin_debt import schedule,current_principal,due_remaining,release_summary

def report(db,owner,on,scenario=None):
    if not exists(db):return None
    fs=facts(db,owner,on)
    fs += [r for r in facts(db,owner) if r['kind']=='debt_rate' and r['date']>on and r.get('known_on') and r['known_on']<=on]
    end=(date.fromisoformat(on)+timedelta(days=30)).isoformat()
    account_versions={}
    for r in fs:
        if r['kind'] in ('account','account_update'):account_versions[r['account_id']]=r
    accounts=list(account_versions.values())
    reserves_by_id={}
    for r in fs:
        if r['kind']=='reserve':reserves_by_id[r['reserve_id']]=r
    own={a['account_id'] for a in accounts if a['ownership']=='self'}
    byid={r['event_id']:r for r in fs}
    # Reversal lines remain in the journal; active facts determine domain state.
    entries=[dict(r) for r in db.execute('SELECT l.*,e.bank_date,e.event_date,e.owner_id FROM fin_entries l JOIN fin_events e USING(event_id) WHERE e.owner_id=? AND e.bank_date<=?',(owner,on))]
    deposits=[];totals={}
    for a in accounts:
        if a.get('account_type','bank')!='bank':continue
        aid=a['account_id'];snaps=sorted([r for r in fs if r['kind']=='deposit_snapshot' and r['account_id']==aid and r.get('verified')],key=lambda r:r['date']);anchor=snaps[-1] if snaps else None
        flows=[e for e in entries if e['account_id']==aid and e['category']=='deposit']
        balance=money(anchor['balance'])+sum((signed(e['amount']) for e in flows if e['bank_date']>anchor['date']),ZERO) if anchor else None
        available=money(anchor['available']) if anchor and anchor.get('available') is not None else None
        reserves=[r for r in reserves_by_id.values() if r['account_id']==aid and on<=r['due_date']<=end and not r.get('paid')]
        pending=sum(r.get('availability_deducted') is None for r in reserves)
        reserved=sum((money(r['amount']) for r in reserves if r.get('availability_deducted') is False),ZERO)
        variance=None
        if len(snaps)>1:
            prev=snaps[-2];expected=money(prev['balance'])+sum((signed(e['amount']) for e in flows if prev['date']<e['bank_date']<=anchor['date']),ZERO)
            variance=money(anchor['balance'])-expected
        deposits.append(dict(account_id=aid,label=a.get('alias','存款'),institution=a.get('institution'),currency=a['currency'],ownership=a['ownership'],mode=a.get('mode','transactions'),balance=text(balance),available=text(available),available_as_of=anchor['date'] if anchor else None,as_of=anchor['date'] if anchor else None,reserved=text(reserved),reserve_unknown=pending,spendable=text(max(available-reserved,ZERO)) if available is not None and not pending else None,reconciliation_difference=text(variance),complete=bool(anchor and anchor.get('details_complete')),stale=bool(not anchor or anchor['date']<on[:7]+'-01')))
        if aid in own and a.get('mode')!='disabled':
            t=totals.setdefault(a['currency'],dict(book_known=ZERO,available_known=ZERO,reserved=ZERO,missing_balances=0,missing_available=0))
            if balance is None:t['missing_balances']+=1
            else:t['book_known']+=balance
            if available is None:t['missing_available']+=1
            else:t['available_known']+=available
            t['reserved']+=reserved
    for t in totals.values():
        for k,v in list(t.items()):
            if hasattr(v,'as_tuple'):t[k]=text(v)
    payroll=[]
    for r in fs:
        if r['kind']=='payroll':
            matched=sum((money(p['amount']) for p in fs if p['kind']=='salary_match' and p['payroll_id']==r['payroll_id']),ZERO)
            payroll.append(dict(period=r['period'],pay_date=r['bank_date'],gross=r['gross'],net=r['net'],self_contribution=r.get('self_contribution','0'),deductions=r.get('deductions',[]),received=text(matched),unmatched=text(money(r['net'])-matched),status='已核對' if matched==money(r['net']) else '待薪轉配對',currency=r['currency']))
        elif r['kind'] in ('salary_receipt','bank_in'):
            if any(r['event_id'] in p.get('bank_flow_ids',[]) or p.get('bank_flow_id')==r['event_id'] for p in fs):continue
            matched=sum((money(p['amount']) for p in fs if p['kind']=='salary_match' and p['receipt_id']==r['event_id']),ZERO)
            if money(r['amount'])>matched:payroll.append(dict(period=r['period'],pay_date=r['bank_date'],gross=None,net=text(money(r['amount'])-matched),received=text(money(r['amount'])-matched),self_contribution=None,deductions=[],unmatched=None,status='已核淨薪、應發待補' if any(p['kind']=='net_salary_confirm' and p['receipt_id']==r['event_id'] for p in fs) else '實領已知、應發待補' if r['kind']=='salary_receipt' else '入款待分類',currency=r['currency']))
    contracts=[r for r in fs if r['kind']=='debt_contract'];schedules=[]
    for c in contracts:
        case=dict(scenario or {})
        if 'prepayment_fraction' in case:
            balance=current_principal(fs,c['debt_id'],on)
            case['prepayment']=text(balance*money(case.pop('prepayment_fraction'))) if balance is not None else '0'
        schedules.append(schedule(fs,c['debt_id'],on,case))
    debt_totals={}
    for c,s in zip(contracts,schedules):
        t=debt_totals.setdefault(c['currency'],dict(principal_known=ZERO,principal_missing=0,due_30=ZERO))
        if s['principal'] is None:t['principal_missing']+=1
        else:t['principal_known']+=money(s['principal'])
        for d in fs:
            if d['kind']=='debt_due' and d['debt_id']==c['debt_id'] and on<=d['due_date']<=end:t['due_30']+=sum(due_remaining(fs,d,on).values(),ZERO)
    for t in debt_totals.values():
        for k,v in list(t.items()):
            if hasattr(v,'as_tuple'):t[k]=text(v)
    # Existing pledge records and CARD balances participate in completeness.
    from .finance import entries as legacy_entries,latest as legacy_latest,exists as legacy_exists
    if legacy_exists(db):
        mapped={c.get('legacy_contract_id') for c in contracts}
        legacy=legacy_latest(legacy_entries(db,'pledge_contracts',on,'all'),'contract_id')
        for c in legacy:
            if c['contract_id'] in mapped or c.get('scope')!=owner:continue
            # Legacy 'all' is unassigned, never silently attributed to this owner.
            schedules.append(dict(debt_id='legacy:'+c['contract_id'],label='既有質押借款（待歸屬／排程核對）',currency='TWD',principal=None,maturity=c.get('maturity'),estimated_end=None,actual_end=None,status='未定',rows=[],assumptions=['須指定既有合約對應並核准本金，避免與新增負債重複'],regular_payment=None,remaining_interest=None))
    card_balances={}
    for e in entries:
        if e['category'].startswith('card:'):card_balances[(e['currency'],e['category'])]=card_balances.get((e['currency'],e['category']),ZERO)+signed(e['amount'])
    for (currency,category),value in card_balances.items():
        if value>=0:continue
        schedules.append(dict(debt_id=category,label='信用卡應付 · '+category.split(':')[-1],currency=currency,principal=text(-value),maturity=None,estimated_end=None,actual_end=None,status='未定',rows=[],assumptions=['使用共用分錄餘額；尚無還款排程'],regular_payment=None,remaining_interest=None))
        t=debt_totals.setdefault(currency,dict(principal_known='0',principal_missing=0,due_30='0'));t['principal_known']=text(money(t['principal_known'])-value)
    releases=release_summary(schedules,on)
    # Refinance has a new monthly payment; show net budget difference, never income.
    for r in fs:
        if r['kind']=='refinance':
            new=next((s for s in schedules if s['debt_id']==r['new_debt_id']),None)
            old=next((x for x in releases['releases'] if x['debt_id']==r['debt_id']),None)
            if old:
                if not new or new['regular_payment'] is None:old.update(monthly=None,this_year=None,next_12_months=None,status='轉貸月付待確認')
                else:
                    prior=money(old['monthly']);net=prior-money(new['regular_payment'])
                    old.update(monthly=text(net),this_year=text(money(old['this_year'])/prior*net) if prior else '0',next_12_months=text(money(old['next_12_months'])/prior*net) if prior else '0',status='轉貸後差額')
    # Secured-loan renewal is not a recurring-payment release.
    renewed={r['debt_id'] for r in fs if r['kind']=='refinance_intent'}
    releases['releases']=[r for r in releases['releases'] if r['debt_id'] not in renewed]
    trusts=[]
    for r in fs:
        if r['kind']!='trust_buy':continue
        sent=sum((money(p['quantity']) for p in fs if p['kind']=='trust_transfer_out' and p['lot_id']==r['lot_id']),ZERO)
        received=sum((money(p['quantity']) for p in fs if p['kind']=='trust_transfer_in' and p['lot_id']==r['lot_id']),ZERO)
        unlocked=sum((money(p['quantity']) for p in fs if p['kind']=='trust_unlock' and p['lot_id']==r['lot_id']),ZERO)
        quantity=money(r['quantity']);remain=quantity-received;unit_cost=(money(r['amount'])+money(r['fees']))/quantity if quantity else ZERO
        funding=[dict(amount=x['amount'],date=byid[x['event_id']]['date'],kind=byid[x['event_id']]['kind'],payroll_id=byid[x['event_id']].get('payroll_id')) for x in r.get('funding',[]) if x['event_id'] in byid]
        trusts.append(dict(funding=funding,linked_to_investment=r.get('stock_mode')=='create',label=r['symbol'],acquired_on=r['acquired_on'],quantity=text(remain),in_transit=text(sent-received),unlocked=text(max(unlocked-sent,ZERO)),cost=text(unit_cost*remain) if r.get('rights')=='vested' else None,rights=r.get('rights','unknown'),currency=r['currency'],account_id=r['account_id'],event_id=r['event_id'],transfers=[dict(date=p['date'],kind=p['kind'],quantity=p['quantity'],transfer_id=p['transfer_id']) for p in fs if p['kind'] in ('trust_transfer_out','trust_transfer_in') and p['lot_id']==r['lot_id']]))
    balances={}
    for e in entries:balances[e['currency']+':'+e['category']]=balances.get(e['currency']+':'+e['category'],ZERO)+signed(e['amount'])
    from .ctbc_report import source_status
    ctbc=source_status(db,owner,on)
    from .fin_refinance import relationships,claims
    return dict(financing=relationships(fs,on),receivables=claims(fs),ctbc_trust=ctbc,owner_id=owner,owner_label=db.execute('SELECT name FROM parties WHERE party_id=?',(owner,)).fetchone()[0],as_of=on,deposits=deposits,deposit_totals=totals,payroll=payroll,debts=schedules,debt_totals=debt_totals,debt_timeline=releases,trust=trusts,journal_balances={k:text(v) for k,v in balances.items()},source_status=[dict(source='manual-v1',status='可離線匯入',last_import=db.execute('SELECT max(created_at) FROM fin_events WHERE owner_id=?',(owner,)).fetchone()[0]),dict(source='銀行通知',status='可預覽與核准；實際欄位與缺件見銀行覆蓋頁'),dict(source='薪資及其他信託格式',status='待去識別樣本，尚未啟用')],note='新建信託批次已透過既有投資帳本計價；本頁信託成本僅供核對，不可再加一次。缺來源時不宣稱全資產完整。')

def scoped(db,scope,on):
    if not exists(db):return None
    if scope=='unassigned':return None
    owners=[r[0] for r in db.execute('SELECT DISTINCT owner_id FROM fin_events')] if scope=='all' else [scope]
    results=[]
    for owner in owners:
        base=report(db,owner,on)
        base['scenarios']={key:report(db,owner,on,case) for key,case in [('rate_up',{'rate_delta':'0.01'}),('rate_down',{'rate_delta':'-0.01'}),('prepay_shorten',{'prepayment_fraction':'0.1','prepayment_mode':'shorten'}),('prepay_reduce',{'prepayment_fraction':'0.1','prepayment_mode':'reduce'})]}
        results.append(base)
    mapped={r.get('legacy_contract_id') for r in facts(db,on=on) if r['kind']=='debt_contract'}
    unassigned=sum(r[0] not in mapped for r in db.execute("SELECT DISTINCT contract_id FROM pledge_contracts WHERE scope='all' AND effective_date<=?",(on,))) if scope=='all' else 0
    return dict(as_of=on,owners=results,unassigned_obligations=unassigned,source='approved_local_finance',version=1)
