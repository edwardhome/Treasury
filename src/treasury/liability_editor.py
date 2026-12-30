"""Authenticated liability balance maintenance over the existing FIN event log."""
import hashlib,sqlite3
from decimal import Decimal
from .fin_core import facts,exists,prepare,approve,money,lookup
from .fin_debt import current_principal,latest
from .model import day,ident,today,text
from .sync_core import LedgerError
from .liabilities import CATEGORIES

SCHEMA=('負債餘額與資料',[('owner_id','歸屬人','party'),('debt_id','負債代號','id'),('label','名稱','text'),('liability_category','分類','liability_category'),('currency','幣別','text'),('principal','目前餘額（本金／卡費）','number'),('rate','年利率（0.03＝3%，空白不更新）','number'),('regular_payment','每月還款','number'),('maturity','到期日','date'),('closed','確認已結清，含所有費息','bool')])

def identity(owner,did):return 'liability-'+hashlib.sha256((owner+'\0'+did).encode()).hexdigest()[:24]

def profile(rows,c,on):
    update=latest(rows,'debt_profile',c['debt_id'],on)
    return dict(c,**{k:update[k] for k in ('label','liability_category','maturity','regular_payment') if update and k in update})

def cards(rows,entries,on):
    # A confirmed end-of-day card balance replaces, rather than adds to, older
    # card entries. Later dated charges/payments continue from this anchor.
    anchors={};keys=set()
    for r in rows:
        if r['kind']=='card_balance' and r['date']<=on:anchors[(r['currency'],'card:'+r['card_id'])]=r
    keys.update(anchors)
    for e in entries:
        if e['category'].startswith('card:'):
            covered=next((key for currency,key in anchors if currency==e['currency'] and (e['category']==key or e['category'].startswith(key+':'))),None)
            keys.add((e['currency'],covered or e['category']))
    result=[]
    for currency,key in sorted(keys):
        anchor=anchors.get((currency,key));amount=money(anchor['principal']) if anchor else money('0')
        for e in entries:
            if e['currency']==currency and (e['category']==key or e['category'].startswith(key+':')) and (not anchor or e['bank_date']>anchor['date']):amount-=Decimal(e['amount'])
        if not anchor and amount<=0:continue
        result.append(dict(debt_id=key,label=anchor['label'] if anchor else '信用卡應付 · '+key[5:],currency=currency,principal=text(max(amount,money('0'))),credit_balance=text(max(-amount,money('0'))),as_of=anchor['date'] if anchor else on,liability_category='card',closed=bool(anchor and anchor.get('closed') and amount<=0)))
    return result

def records(db,on=None):
    if not exists(db):return []
    on=on or today();allrows=facts(db,on=on);out=[]
    for owner in sorted({r['owner_id'] for r in allrows}):
        fs=[r for r in allrows if r['owner_id']==owner]
        for c in (r for r in fs if r['kind']=='debt_contract'):
            c=profile(fs,c,on);did=c['debt_id'];rate=latest(fs,'debt_rate',did,on);balance=latest(fs,'debt_balance',did,on)
            from .liabilities import category
            out.append(dict(kind='liability',record_id=identity(owner,did),effective_date=balance['date'] if balance else c['date'],owner_id=owner,debt_id=did,label=c.get('label','負債'),liability_category=category(c),currency=c['currency'],principal=text(current_principal(fs,did,on)),rate=rate['rate'] if rate else None,regular_payment=c.get('regular_payment'),maturity=c.get('maturity'),closed=bool(latest(fs,'debt_close',did,on))))
        from .fin_report import report
        for c in report(db,owner,on)['debts']:
            if not c['debt_id'].startswith('card:'):continue
            out.append(dict(c,kind='liability',record_id=identity(owner,c['debt_id']),effective_date=c.get('as_of',on),owner_id=owner,liability_category='card',rate=None,regular_payment=None,closed=c.get('status')=='已結清'))
    return out

def events(db,body):
    v=dict(body['values']);on=day(body['effective_date']);day_today=today()
    if on>day_today:raise LedgerError('liability_future_balance')
    old=next((r for r in records(db) if r['record_id']==body['base_id']),None)
    if body['base_id'] and not old:raise LedgerError('liability_source_missing')
    for key in ('owner_id','debt_id','currency'):
        if old and v[key]!=old[key]:raise LedgerError('liability_identity_immutable')
    owner=ident(v['owner_id']);did=ident(v['debt_id']);currency=v['currency'];cat=v['liability_category'];label=v['label']
    if cat not in dict(CATEGORIES) or not isinstance(label,str) or not label.strip():raise LedgerError('liability_label_category_required')
    if old and (old['liability_category']=='card')!=(cat=='card'):raise LedgerError('liability_identity_immutable')
    if not old and cat=='card':did='card:'+(did[5:] if did.startswith('card:') else did)
    if old and on<old['effective_date']:raise LedgerError('liability_before_current_balance')
    if not old and any(r['owner_id']==owner and r['debt_id']==did for r in records(db)):raise LedgerError('liability_identity_exists')
    if cat!='card' and did.startswith('card:'):raise LedgerError('liability_identity_immutable')
    principal=text(money(v['principal']))
    if type(v['closed']) is not bool or v['closed'] and principal!='0':raise LedgerError('liability_closed_requires_zero')
    if old and old['closed'] and not v['closed']:raise LedgerError('liability_closed_cannot_reopen')
    if v.get('maturity'):day(v['maturity'])
    if v.get('rate') is not None and money(v['rate'])>1:raise LedgerError('fin_rate_invalid')
    if v.get('regular_payment') is not None:money(v['regular_payment'])
    common=dict(owner_id=owner,currency=currency,date=on,bank_date=on,maintenance_note=body['note'],source_reference='web-liability:'+body['request_id'])
    result=[]
    def add(kind,**values):result.append(dict(common,kind=kind,event_id='web-'+body['request_id']+'-'+str(len(result)),**values))
    if cat=='card':
        add('card_balance',card_id=did[5:],label=label,principal=principal,verified=True,closed=v['closed']);return result
    if old:
        add('debt_profile',debt_id=did,label=label,liability_category=cat,regular_payment=v['regular_payment'],maturity=v['maturity'])
    else:add('debt_contract',debt_id=did,label=label,liability_category=cat,method='unknown',regular_payment=v['regular_payment'],maturity=v['maturity'])
    previous=lookup(db,owner,'debt_balance','debt_id',did)
    extra={'next_installment':previous['next_installment']} if previous and 'next_installment' in previous else {}
    add('debt_balance',debt_id=did,principal=principal,verified=True,**extra)
    if v.get('rate') is not None:add('debt_rate',debt_id=did,rate=text(money(v['rate'])),verified=True,basis_date='observed')
    if v['closed'] and not (old and old['closed']):add('debt_close',debt_id=did,settlement_evidence=body['note'],final_charges_verified=True)
    return result

def post(db,items):
    batch=prepare(db,items);return approve(db,batch['batch_id'],batch['content_hash'])

def trial(db,items):
    clone=sqlite3.connect(':memory:');clone.row_factory=sqlite3.Row;db.backup(clone)
    try:
        post(clone,items)
        return records(clone)
    finally:clone.close()
