"""Read-only liability navigation over existing approved finance records."""
from .model import number,text,ZERO
CATEGORIES=[('card','信用卡'),('mortgage','房貸'),('personal','信貸'),('pledge','質押'),('other','其他')]

def category(row):
    explicit=row.get('liability_category')
    if explicit in dict(CATEGORIES):return explicit
    if row.get('debt_id','').startswith('card:'):return 'card'
    if row.get('legacy_contract_id') or row.get('debt_id','').startswith('legacy:'):return 'pledge'
    label=row.get('label','')
    for key,words in [('card',('信用卡',)),('mortgage',('房貸','房屋貸款')),('personal',('信貸','信用貸款')),('pledge',('質押',))]:
        if any(word in label for word in words):return key
    return 'other'

def apply(report):
    a=report.setdefault('analytics',{});finance=a.get('finance') or {};owners=(a.get('personal_finance') or {}).get('owners',[]);items=[]
    for index,owner in enumerate(owners):
        for debt in owner.get('debts',[]):
            if debt['debt_id'].startswith('legacy:'):continue  # Detailed legacy contracts are added once below.
            loans=[r for r in finance.get('fin_loans',[]) if r['debt_id']==debt['debt_id'] and (r.get('owner_id')==owner['owner_id'] or ('owner_id' not in r and len(owners)==1))]
            loan=loans[0] if len(loans)==1 else {}
            items.append(dict(debt,category=category(debt),owner_index=index,owner_label=owner['owner_label'],as_of=owner.get('as_of'),rate=debt.get('rate',loan.get('rate')),source='approved_finance',confirmed=debt.get('principal') is not None))
    for c in finance.get('contracts',[]):
        items.append(dict(debt_id='legacy:'+c['contract_id'],label=c['label'],category='pledge',currency=report.get('base_currency','TWD'),principal=c['outstanding'] if c.get('verified') else None,reference_principal=c['outstanding'],status='已核本金' if c.get('verified') else '待核',regular_payment=None,rate=None,maturity=c.get('maturity'),as_of=finance.get('as_of'),owner_label=None,owner_index=None,source='legacy_pledge',confirmed=bool(c.get('verified')),rows=[]))
    totals={}
    categories=[]
    for key,label in CATEGORIES:
        selected=[r for r in items if r['category']==key];by_currency={}
        for r in selected:
            for target in (totals,by_currency):
                t=target.setdefault(r['currency'],dict(known_principal=ZERO,known_count=0,unknown_count=0))
                if r['principal'] is None:t['unknown_count']+=1
                else:t['known_principal']+=number(r['principal']);t['known_count']+=1
        categories.append(dict(id=key,label=label,count=len(selected),totals=by_currency))
    for bucket in [totals]+[c['totals'] for c in categories]:
        for t in bucket.values():t['known_principal']=text(t['known_principal']) if t['known_count'] else None
    preview=a.get('bank_overview') or {}
    observations=[dict(r,currency=r.get('currency','TWD'),included=False) for r in preview.get('card_observations',[])]
    a['liabilities']=dict(items=items,categories=categories,totals=totals,card_observations=observations,as_of=report.get('as_of'))
    return report
